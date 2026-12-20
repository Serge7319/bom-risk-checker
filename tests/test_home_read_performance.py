import os

import pytest

from src import risk_engine
from apps.api.postgres_store import PostgresWorkspaceStore


def test_risk_scoring_reuses_classified_evidence(monkeypatch):
    calls = []

    def classify(part):
        calls.append(part)
        return {"fields": {"stock": {
            "evidence_class": "live-authorized-supplier", "observed_total": 2,
        }}}

    monkeypatch.setattr(risk_engine, "_field_evidence", classify)
    result = risk_engine.calculate_risk({"mpn": "A", "quantity": 10, "stock_data_complete": True})
    assert len(calls) == 1
    assert result["factor_points"]["Stock"] == 35


@pytest.mark.skipif(not os.environ.get("CADIVOR_TEST_POSTGRES_URL"), reason="PostgreSQL test service required")
def test_home_reads_reuse_a_connection():
    pytest.importorskip("psycopg_pool")
    store = object.__new__(PostgresWorkspaceStore)
    store.database_url = os.environ["CADIVOR_TEST_POSTGRES_URL"]
    store._home_pool = None
    try:
        first = store._home_snapshot_rows("SELECT pg_backend_pid() AS pid", ())[0]["pid"]
        second = store._home_snapshot_rows("SELECT pg_backend_pid() AS pid", ())[0]["pid"]
        assert first == second
    finally:
        if store._home_pool is not None:
            store._home_pool.close()
