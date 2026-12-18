"""Run with a disposable PostgreSQL URL in CADIVOR_TEST_PORTFOLIO_POSTGRES_URL."""
import json
import os
import uuid

import pytest

from apps.api.portfolio_summary import _SQL


def test_indexed_portfolio_projection_is_tenant_scoped_and_deduplicated():
    dsn = os.getenv("CADIVOR_TEST_PORTFOLIO_POSTGRES_URL")
    if not dsn:
        pytest.skip("Disposable PostgreSQL URL not supplied")
    import psycopg
    from psycopg.rows import dict_row
    from pathlib import Path
    schema = Path("apps/api/schema/sandbox_workspace.sql").read_text()
    wid = "test-portfolio-" + uuid.uuid4().hex
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        try:
            conn.execute(schema)
            for project in ("p1", "p2", "other"):
                w = wid if project != "other" else wid + "-other"
                conn.execute("INSERT INTO migration_projects(id,workspace_id,name) VALUES (%s,%s,%s)", (wid+project,w,project))
                conn.execute("INSERT INTO migration_boms(id,project_id,workspace_id,name) VALUES (%s,%s,%s,%s)", (wid+project+"b",wid+project,w,"BOM"))
                conn.execute("INSERT INTO migration_revisions(id,bom_id,workspace_id,revision) VALUES (%s,%s,%s,%s)", (wid+project+"r",wid+project+"b",w,"A"))
            for aid, project, date, fixture, mpn in [
                ("old","p1","2020-01-01",False,"OLD"),
                ("new","p1","2021-01-01",False,"ABC"),
                ("second","p2","2022-01-01",False,"ABC"),
                ("hidden","p2","2023-01-01",True,"HIDDEN"),
                ("other","other","2024-01-01",False,"SECRET"),
            ]:
                w = wid if project != "other" else wid + "-other"
                conn.execute("""INSERT INTO migration_analyses(id,workspace_id,project_id,bom_id,revision_id,created_at)
                    VALUES (%s,%s,%s,%s,%s,%s)""", (wid+aid,w,wid+project,wid+project+"b",wid+project+"r",date))
                payload = {"internal_test_fixture":fixture,"parts":[{"MPN":mpn,"quantity":2,
                    "unit_price":1.25,"unit_price_currency":"USD","risk_score":85,
                    "lifecycle_status":"Obsolete","stock":0,"supplier_count":1,"lead_time_weeks":12}]}
                conn.execute("INSERT INTO migration_reports(id,workspace_id,payload) VALUES (%s,%s,%s::jsonb)",
                             (wid+aid,w,json.dumps(payload)))
            summary = conn.execute(_SQL, {"workspace":wid}).fetchone()["summary"]
            assert len(summary["projects"]) == 2
            assert len(summary["history"]) == 3
            assert summary["metrics"]["unique_parts"] == 1
            assert summary["shared"][0]["mpn"] == "ABC"
            assert summary["shared"][0]["projects"] == 2
            assert summary["spend"]["total"] == 5
            assert summary["decisions"]["open"] == 2
            conn.execute("UPDATE migration_reports SET payload=%s::jsonb WHERE id=%s",
                         (json.dumps({"parts":[{"MPN":"DEF","quantity":1}]}),wid+"new"))
            refreshed = conn.execute(_SQL, {"workspace":wid}).fetchone()["summary"]
            assert refreshed["metrics"]["unique_parts"] == 2
            assert refreshed["shared"] == []
        finally:
            conn.rollback()
