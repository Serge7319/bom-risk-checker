import json
import os
import uuid
from pathlib import Path

import pytest


def test_rename_snapshot_validates_title_and_scopes_workspace():
    from apps.api.report_directory import rename_snapshot
    class Store:
        def rename_report_display(self, aid, *, workspace_id, name):
            return {"id": aid, "workspace": workspace_id, "name": name}
    store = Store()
    assert rename_snapshot(store=store, workspace_id="w", analysis_id="a", name="  Rev review  ") == {
        "id": "a", "workspace": "w", "name": "Rev review"}
    with pytest.raises(ValueError):
        rename_snapshot(store=store, workspace_id="w", analysis_id="a", name=" ")


def test_directory_postgres_cost_refresh_and_isolation():
    dsn = os.getenv("CADIVOR_TEST_DIRECTORY_POSTGRES_URL")
    if not dsn:
        pytest.skip("Disposable PostgreSQL URL not supplied")
    import psycopg
    from psycopg.rows import dict_row
    from apps.api.report_directory import SQL
    w = "dir-" + uuid.uuid4().hex
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        try:
            conn.execute(Path("apps/api/schema/sandbox_workspace.sql").read_text())
            for suffix in ("one", "other"):
                wid = w + suffix
                conn.execute("INSERT INTO migration_projects(id,workspace_id,name) VALUES (%s,%s,%s)", (wid, wid, suffix))
                conn.execute("INSERT INTO migration_boms(id,project_id,workspace_id,name) VALUES (%s,%s,%s,'BOM')", (wid+"b",wid,wid))
                conn.execute("INSERT INTO migration_revisions(id,bom_id,workspace_id,revision) VALUES (%s,%s,%s,'A')", (wid+"r",wid+"b",wid))
                conn.execute("""INSERT INTO migration_analyses(id,workspace_id,project_id,bom_id,revision_id,revision,total_parts)
                  VALUES (%s,%s,%s,%s,%s,'A',1)""", (wid+"a",wid,wid,wid+"b",wid+"r"))
                payload = {"parts":[{"MPN":"ABC-123","Manufacturer":"Maker","quantity":4,
                    "unit_price":2,"unit_price_currency":"USD"}]}
                conn.execute("INSERT INTO migration_reports(id,workspace_id,payload) VALUES (%s,%s,%s::jsonb)",
                             (wid+"a",wid,json.dumps(payload)))
            wid = w+"one"
            rows = conn.execute(SQL, {"workspace":wid}).fetchall()
            assert len(rows) == 1 and rows[0]["total_cost"] == 8 and rows[0]["priced_lines"] == 1
            assert rows[0]["mpns"] == ["ABC-123"]
            assert rows[0]["exportable"] is True
            conn.execute("UPDATE migration_analyses SET display_name='Review A' WHERE id=%s", (wid+"a",))
            conn.execute("""UPDATE migration_reports SET payload=jsonb_set(payload, '{supply_risk_live_evidence}', %s::jsonb)
                WHERE id=%s""", (json.dumps({"abc123::maker":{"supplier_data_verified":True,"currency":"USD","unit_price":3}}),wid+"a"))
            row = conn.execute(SQL, {"workspace":wid}).fetchone()
            assert row["total_cost"] == 12 and row["display_name"] == "Review A"
            from contextlib import nullcontext
            from apps.api.postgres_store import PostgresWorkspaceStore
            store = PostgresWorkspaceStore.__new__(PostgresWorkspaceStore)
            store._connect = lambda: nullcontext(conn)
            month = conn.execute("SELECT to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM') AS month").fetchone()["month"]
            assert store.workspace_usage_counts(workspace_id=wid, month=month, production=True) == {
                "saved_boms": 1, "analyses_this_month": 1}
            quote = {"identity_status":"exact_part","currency":"USD","minimum_order_quantity":1,
                     "price_breaks":[{"quantity":1,"unit_price":4},{"quantity":4,"unit_price":2.5}]}
            conn.execute("""INSERT INTO migration_procurement_quotes(id,workspace_id,analysis_id,requested_mpn,requested_manufacturer,payload)
              VALUES (%s,%s,%s,'ABC-123','Maker',%s::jsonb)""", (wid+"q",wid,wid+"a",json.dumps(quote)))
            assert conn.execute(SQL, {"workspace":wid}).fetchone()["total_cost"] == 10
            from apps.api.portfolio_summary import _SQL
            summary = conn.execute(_SQL, {"workspace":wid}).fetchone()["summary"]
            assert summary["spend"]["total"] == 10
            conn.execute("""UPDATE migration_reports SET payload=jsonb_set(payload,
              '{supply_risk_live_evidence_updated_at}', to_jsonb('2099-01-01T00:00:00+00:00'::text))
              WHERE id=%s""", (wid+"a",))
            assert conn.execute(SQL, {"workspace":wid}).fetchone()["total_cost"] == 12
            assert conn.execute(_SQL, {"workspace":wid}).fetchone()["summary"]["spend"]["total"] == 12
        finally:
            conn.rollback()


def test_file_store_rename_preserves_other_revisions_and_workspaces(tmp_path):
    from apps.api.workspace_store import WorkspaceStore
    from apps.api.report_directory import directory, rename_snapshot
    store = WorkspaceStore(tmp_path / "workspace.json")
    for aid, rev in (("a", "A"), ("b", "B")):
        store.upsert_analysis_report({"id": aid, "filename": "board.csv", "parts": [
            {"MPN": "ABC", "quantity": 2, "unit_price": 1.25, "unit_price_currency": "USD"}]},
            workspace_id="one", project_name="Project", bom_name="Board", revision=rev)
    assert rename_snapshot(store=store, workspace_id="two", analysis_id="a", name="Hidden") is None
    rename_snapshot(store=store, workspace_id="one", analysis_id="a", name="Review A")
    assert store.get_report("a", workspace_id="one")["display_name"] == "Review A"
    assert "display_name" not in store.get_report("b", workspace_id="one")
    rows = directory(store=store, workspace_id="one", production=False)
    assert len(rows) == 2 and all(row["total_cost"] == 2.5 and row["exportable"] for row in rows)
    assert directory(store=store, workspace_id="two", production=False) == []


def test_project_hierarchy_bulk_load_matches_individual_summaries():
    dsn = os.getenv("CADIVOR_TEST_DIRECTORY_POSTGRES_URL")
    if not dsn:
        pytest.skip("Disposable PostgreSQL URL not supplied")
    import psycopg
    from psycopg.rows import dict_row
    from contextlib import nullcontext
    from apps.api.postgres_store import PostgresWorkspaceStore

    wid = "bulk-" + uuid.uuid4().hex
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        try:
            conn.execute(Path("apps/api/schema/sandbox_workspace.sql").read_text())
            for suffix in ("one", "other"):
                workspace = wid + suffix
                conn.execute("INSERT INTO migration_projects(id,workspace_id,name) VALUES (%s,%s,'Project')",
                             (workspace, workspace))
                for n in range(3):
                    bom = workspace + "b" + str(n)
                    conn.execute("INSERT INTO migration_boms(id,project_id,workspace_id,name) VALUES (%s,%s,%s,%s)",
                                 (bom, workspace, workspace, "BOM " + str(n)))
                    if n < 2:
                        conn.execute("INSERT INTO migration_revisions(id,bom_id,workspace_id,revision) VALUES (%s,%s,%s,'A')",
                                     (bom+"r", bom, workspace))
                        conn.execute("""INSERT INTO migration_analyses(id,workspace_id,project_id,bom_id,revision_id,
                            revision,health_score,high_risk_count) VALUES (%s,%s,%s,%s,%s,'A',80,2)""",
                                     (bom+"a", workspace, workspace, bom, bom+"r"))
                        conn.execute("UPDATE migration_boms SET latest_analysis_id=%s WHERE id=%s", (bom+"a", bom))
            store = PostgresWorkspaceStore.__new__(PostgresWorkspaceStore)
            store._connect = lambda: nullcontext(conn)
            workspace = wid + "one"
            actual = store.list_projects(workspace_id=workspace)
            assert len(actual) == 1 and actual[0]["bom_count"] == 3
            raw = conn.execute("SELECT * FROM migration_boms WHERE workspace_id=%s ORDER BY updated_at DESC",
                               (workspace,)).fetchall()
            assert actual[0]["boms"] == [store._bom_summary(conn, row) for row in raw]
            assert all(b["workspace_id"] == workspace for b in actual[0]["boms"])
        finally:
            conn.rollback()


def test_postgres_dashboard_read_session_reuses_connection():
    dsn = os.getenv("CADIVOR_TEST_DIRECTORY_POSTGRES_URL")
    if not dsn:
        pytest.skip("Disposable PostgreSQL URL not supplied")
    from apps.api.postgres_store import PostgresWorkspaceStore

    store = PostgresWorkspaceStore.__new__(PostgresWorkspaceStore)
    store.database_url = dsn
    with store.read_session():
        with store._connect() as first:
            pid = first.execute("SELECT pg_backend_pid() AS pid").fetchone()["pid"]
        with store.read_session(), store._connect() as second:
            assert second.execute("SELECT pg_backend_pid() AS pid").fetchone()["pid"] == pid
        with store._connect() as third:
            assert third.execute("SELECT 1 AS value").fetchone()["value"] == 1
    # The connection is returned to the pool with its original transaction mode.
    with store._connect() as fresh:
        assert fresh.autocommit is False
        assert fresh.execute("SELECT 1 AS value").fetchone()["value"] == 1


def test_directory_cache_invalidates_on_evidence_and_quote_changes():
    dsn = os.getenv("CADIVOR_TEST_DIRECTORY_POSTGRES_URL")
    if not dsn:
        pytest.skip("Disposable PostgreSQL URL not supplied")
    from apps.api.postgres_store import PostgresWorkspaceStore, close_workspace_pools
    from apps.api.report_directory import directory
    store = PostgresWorkspaceStore(dsn)
    w = "cache-" + uuid.uuid4().hex
    try:
        with store._connect() as conn:
            conn.execute("INSERT INTO migration_projects(id,workspace_id,name) VALUES (%s,%s,'Project')", (w,w))
            conn.execute("INSERT INTO migration_boms(id,project_id,workspace_id,name) VALUES (%s,%s,%s,'BOM')", (w+'b',w,w))
            conn.execute("INSERT INTO migration_revisions(id,bom_id,workspace_id,revision) VALUES (%s,%s,%s,'A')", (w+'r',w+'b',w))
            conn.execute("""INSERT INTO migration_analyses(id,workspace_id,project_id,bom_id,revision_id,revision,total_parts)
                VALUES (%s,%s,%s,%s,%s,'A',1)""", (w+'a',w,w,w+'b',w+'r'))
            conn.execute("INSERT INTO migration_reports(id,workspace_id,payload) VALUES (%s,%s,%s::jsonb)",
                (w+'a',w,json.dumps({"parts":[{"MPN":"ABC","Manufacturer":"Maker","quantity":4,"unit_price":2,"unit_price_currency":"USD"}]})))
        def read():
            return directory(store=store, workspace_id=w, production=True)
        assert read()[0]["total_cost"] == 8
        assert read()[0]["total_cost"] == 8
        generation = store.dashboard_preview_generation(workspace_id=w)
        store.save_dashboard_preview(w+'a', workspace_id=w, generation=generation, preview={"id": w+'a'})
        assert store.get_dashboard_preview(w+'a', workspace_id=w, generation=generation)["id"] == w+'a'
        assert store.get_dashboard_preview(w+'a', workspace_id="another-workspace", generation=generation) is None
        with store._connect() as conn:
            conn.execute("""INSERT INTO migration_procurement_quotes(id,workspace_id,analysis_id,requested_mpn,requested_manufacturer,payload)
                VALUES (%s,%s,%s,'ABC','Maker',%s::jsonb)""",
                (w+'q',w,w+'a',json.dumps({"identity_status":"exact_part","currency":"USD",
                   "price_breaks":[{"quantity":1,"unit_price":3}]})))
        assert read()[0]["total_cost"] == 12
        assert read()[0]["total_cost"] == 12
        assert store.dashboard_preview_generation(workspace_id=w) > generation
        with store._connect() as conn:
            conn.execute("UPDATE migration_reports SET payload=jsonb_set(payload,'{parts,0,quantity}','5') WHERE id=%s", (w+'a',))
        assert read()[0]["total_cost"] == 15
    finally:
        with store._connect() as conn:
            conn.execute("DELETE FROM migration_procurement_quotes WHERE workspace_id=%s", (w,))
            conn.execute("DELETE FROM migration_projects WHERE workspace_id=%s", (w,))
            conn.execute("DELETE FROM migration_reports WHERE workspace_id=%s", (w,))
            conn.execute("DELETE FROM migration_report_dashboard_previews WHERE workspace_id=%s", (w,))
            conn.execute("DELETE FROM migration_report_directory_metrics WHERE workspace_id=%s", (w,))
            conn.execute("DELETE FROM migration_report_directory_versions WHERE workspace_id=%s", (w,))
        close_workspace_pools()
