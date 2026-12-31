import asyncio
import json
import os
import uuid
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from starlette.responses import JSONResponse

from apps.api.request_timing import RequestTimingMiddleware, add, count_query


@pytest.mark.parametrize("workspace_read_only", [False, True])
def test_workspace_reads_skip_billing_without_changing_other_auth(monkeypatch, workspace_read_only):
    from apps.api import main
    from types import SimpleNamespace

    resolve = Mock(return_value=SimpleNamespace(as_dict=lambda: {"workspace_id": "w"}))
    monkeypatch.setattr(main, "_use_supabase_auth", lambda: True)
    monkeypatch.setattr(main.supabase_auth, "resolve_bearer", resolve)
    request = SimpleNamespace(headers={"authorization": "Bearer token"},
                              query_params={}, url=SimpleNamespace(path="/reports"))
    context, denied = main._auth_context_impl(
        request, skip_entitlements=True, workspace_read_only=workspace_read_only
    )
    assert context["workspace_id"] == "w" and denied is None
    assert resolve.call_args.kwargs.get("home_read_only", False) is workspace_read_only


def test_timing_counts_sizes_and_durations():
    sent = []

    async def app(scope, receive, send):
        count_query()
        count_query()
        add("db_sql", 0.025)
        add("auth", 0.1)
        add("compute", 0.005)
        await JSONResponse({"ok": True})(scope, receive, send)

    async def send(message):
        sent.append(message)

    asyncio.run(RequestTimingMiddleware(app)({"type": "http", "method": "GET"}, None, send))
    header = dict(sent[0]["headers"])[b"server-timing"].decode()
    for item in ('db_queries;desc="2"', 'db_query_ms;dur=25.0',
                 'auth_ms;dur=100.0', 'compute_ms;dur=5.0', 'payload_kb;desc='):
        assert item in header


def test_quote_listing_does_not_fetch_full_report():
    from apps.api import main
    store = Mock()
    store.list_procurement_quotes.return_value = []
    request = Mock(query_params={"analysis_id": "a"})
    with patch.object(main, "_auth_context", return_value=({"workspace_id": "w"}, None)), \
         patch.object(main, "_get_visible_report_reference", return_value={"id": "a"}) as reference, \
         patch.object(main, "_get_visible_report") as full, patch.object(main, "get_store", return_value=store):
        response = main.procurement_quotes_get.__wrapped__(request)
    assert response.status_code == 200
    reference.assert_called_once_with("a", workspace_id="w")
    full.assert_not_called()


def test_decisions_without_links_do_not_fetch_full_report():
    from apps.api import main
    store = Mock()
    store.list_decision_records.return_value = []
    request = Mock(query_params={"analysis_id": "a", "include_avl_backups": "true"})
    with patch.object(main, "_auth_context", return_value=({"workspace_id": "w"}, None)), \
         patch.object(main, "_get_visible_report_reference", return_value={"id": "a"}), \
         patch.object(main, "_get_visible_report") as full, patch.object(main, "get_store", return_value=store):
        response = main.decision_records_get.__wrapped__(request)
    assert response.status_code == 200
    full.assert_not_called()


def test_postgres_selector_and_reference_are_scoped():
    dsn = os.getenv("CADIVOR_TEST_DIRECTORY_POSTGRES_URL")
    if not dsn:
        pytest.skip("Disposable PostgreSQL URL not supplied")
    import psycopg
    from psycopg.rows import dict_row
    from apps.api.postgres_store import PostgresWorkspaceStore

    w = "perf-" + uuid.uuid4().hex
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        try:
            conn.execute(Path("apps/api/schema/sandbox_workspace.sql").read_text())
            for wid in (w, w + "-other"):
                conn.execute("INSERT INTO migration_projects(id,workspace_id,name) VALUES (%s,%s,'Project')", (wid,wid))
                conn.execute("INSERT INTO migration_boms(id,project_id,workspace_id,name) VALUES (%s,%s,%s,'BOM')",
                             (wid+"b",wid,wid))
                conn.execute("INSERT INTO migration_revisions(id,bom_id,workspace_id,revision) VALUES (%s,%s,%s,'A')",
                             (wid+"r",wid+"b",wid))
                conn.execute("""INSERT INTO migration_analyses(id,workspace_id,project_id,bom_id,revision_id,revision)
                                VALUES (%s,%s,%s,%s,%s,'A')""", (wid+"a",wid,wid,wid+"b",wid+"r"))
                payload = {"bom_id": wid+"b", "revision": "A", "parts": [{"evidence": "x"*10000}]}
                conn.execute("INSERT INTO migration_reports(id,workspace_id,payload) VALUES (%s,%s,%s::jsonb)",
                             (wid+"a",wid,json.dumps(payload)))
            store = PostgresWorkspaceStore.__new__(PostgresWorkspaceStore)
            store._connect = lambda: nullcontext(conn)
            rows = store.list_procurement_analyses(workspace_id=w, production=True)
            assert rows == [{"id":w+"a", "project_name":"Project", "bom_name":"BOM", "revision":"A"}]
            reference = store.get_report_reference(w+"a", workspace_id=w)
            assert reference["bom_id"] == w+"b" and "parts" not in reference
            assert store.get_report_reference(w+"-othera", workspace_id=w) is None
            conn.execute("""UPDATE migration_reports SET payload=jsonb_set(payload,
                '{derived_from_analysis_id}', to_jsonb(%s::text)) WHERE id=%s""", (w+"a",w+"a"))
            assert store.report_ancestor_ids(workspace_id=w, bom_id=w+"b", parent_id=w+"a",
                                             production=True) == [w+"a"]
            assert store.report_ancestor_ids(workspace_id=w, bom_id=w+"b", parent_id=w+"-othera",
                                             production=True) == []
            assert store.list_decision_records_for_analyses(workspace_id=w, analysis_ids=set()) == []
        finally:
            conn.rollback()
