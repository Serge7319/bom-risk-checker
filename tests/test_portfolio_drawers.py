"""Portfolio metric drawers and candidate evidence regression tests."""
import json
import os
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest

from apps.api.portfolio_candidates import suggested_candidates


def test_candidates_require_identity_stock_lifecycle_and_rohs():
    good = {"mpn": "ALT", "manufacturer": "Maker", "source_identity_verified": True,
            "stock_verified": True, "stock": 200, "lifecycle_status": "Active",
            "rohs_status": "RoHS compliant", "rohs_evidence_class": "live-authorized-supplier",
            "simulation_fit_verified": True, "unit_price": 2, "currency": "USD"}
    bad = [{**good, "mpn": "BAD", "stock_verified": False},
           {**good, "mpn": "EOL", "lifecycle_status": "Obsolete"},
           {**good, "mpn": "NO", "rohs_status": "Non-compliant"},
           {**good, "mpn": "KIT", "description": "evaluation board"},
           {**good, "mpn": "OTHER", "simulation_fit_verified": False}]
    rows = suggested_candidates([*bad, good, good], "ORIGINAL",
                                {"supplier_data_verified": True, "unit_price": 3, "currency": "USD"})
    assert len(rows) == 1
    assert rows[0]["mpn"] == "ALT" and rows[0]["price_delta"] == -1
    assert suggested_candidates([good], "ORIGINAL", {
        "supplier_data_verified": True, "unit_price": 3, "currency": "EUR"})[0]["price_delta"] is None


def test_drawer_filters_and_live_lifecycle_projection():
    dsn = os.getenv("CADIVOR_TEST_PORTFOLIO_POSTGRES_URL")
    if not dsn:
        pytest.skip("Disposable PostgreSQL URL not supplied")
    import psycopg
    from psycopg.rows import dict_row
    from apps.api.portfolio_summary import portfolio_details, portfolio_summary
    wid = "drawers-" + uuid.uuid4().hex
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        try:
            conn.execute(Path("apps/api/schema/sandbox_workspace.sql").read_text())
            class Store:
                backend = "postgres"
                def _require_workspace(self, workspace):
                    assert workspace == wid
                    return workspace
                @contextmanager
                def _connect(self):
                    yield conn
            for n in range(2):
                p = wid + str(n)
                conn.execute("INSERT INTO migration_projects(id,workspace_id,name) VALUES (%s,%s,%s)", (p,wid,p))
                conn.execute("INSERT INTO migration_boms(id,project_id,workspace_id,name) VALUES (%s,%s,%s,'BOM')", (p+"b",p,wid))
                conn.execute("INSERT INTO migration_revisions(id,bom_id,workspace_id,revision) VALUES (%s,%s,%s,'A')", (p+"r",p+"b",wid))
                conn.execute("INSERT INTO migration_analyses(id,workspace_id,project_id,bom_id,revision_id) VALUES (%s,%s,%s,%s,%s)",
                             (p+"a",wid,p,p+"b",p+"r"))
                parts = [
                    {"MPN":"LOW","manufacturer":"M","quantity":10,"risk_score":10,"lifecycle_status":"Active","stock":20,"supplier_count":3,"lead_time_weeks":4},
                    {"MPN":"MED","manufacturer":"M","quantity":20,"risk_score":45,"lifecycle_status":"NRND","stock":0,"supplier_count":1,"lead_time_weeks":14},
                    {"MPN":"HIGH","manufacturer":"M","quantity":5,"risk_score":85,"lifecycle_status":"Obsolete","stock":0,"supplier_count":1,"lead_time_weeks":42,"datasheet_url":"https://example.com/data.pdf"},
                ]
                payload = {"parts":parts}
                if n == 0:
                    payload["supply_risk_live_evidence"] = {"low::m": {"stock_verified":True,"lifecycle_status":"NRND"}}
                conn.execute("INSERT INTO migration_reports(id,workspace_id,payload) VALUES (%s,%s,%s::jsonb)", (p+"a",wid,json.dumps(payload)))
            store = Store()
            def rows(kind):
                return portfolio_details(workspace_id=wid, store=store, kind=kind)["rows"]
            assert [r["mpn"] for r in rows("risk")] == ["HIGH", "MED"]
            assert [r["mpn"] for r in rows("sourcing")] == ["HIGH", "MED"]
            assert [r["mpn"] for r in rows("lifecycle")] == ["HIGH", "MED", "LOW"]
            assert rows("lifecycle")[0]["datasheet_urls"] == ["https://example.com/data.pdf"]
            assert [r["mpn"] for r in rows("shared")] == ["MED", "LOW", "HIGH"]
            for n in range(2):
                conn.execute("""INSERT INTO migration_procurement_quotes
                    (id,workspace_id,analysis_id,requested_mpn,requested_manufacturer,payload)
                    VALUES (%s,%s,%s,'MED','M',%s::jsonb)""",
                    (wid+"q"+str(n),wid,wid+str(n)+"a",json.dumps({
                        "identity_status":"exact_part","currency":"USD","supplier":"DigiKey",
                        "price_breaks":[{"quantity":1,"unit_price":2},{"quantity":40,"unit_price":1}]})))
            assert rows("shared")[0]["pooling_opportunity"]["savings"] == 40
            metrics = portfolio_summary(workspace_id=wid, store=store)["metrics"]
            assert metrics["active"] == 0 and metrics["nrnd"] == 2 and metrics["obsolete"] == 1
        finally:
            conn.rollback()
