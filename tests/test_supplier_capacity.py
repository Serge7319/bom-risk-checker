import os
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from integrations import supplier_capacity as capacity
from integrations import supplier_request_manager as manager


def test_workspace_cache_isolation_and_explicit_sharing(monkeypatch):
    monkeypatch.delenv("CADIVOR_DIGIKEY_CROSS_WORKSPACE_CACHE_APPROVED", raising=False)
    assert capacity.evidence_scope("DigiKey") is None
    with capacity.workspace_scope("tenant-a"):
        a = capacity.evidence_scope("DigiKey")
        with capacity.workspace_scope("tenant-b", "monitoring"):
            assert capacity.evidence_scope("DigiKey") != a
            assert capacity.current_scope()[1] == "monitoring"
        assert capacity.evidence_scope("DigiKey") == a
    assert capacity.current_scope() is None
    monkeypatch.setenv("CADIVOR_DIGIKEY_CROSS_WORKSPACE_CACHE_APPROVED", "1")
    for tenant in ("tenant-a", "tenant-b"):
        with capacity.workspace_scope(tenant):
            assert capacity.evidence_scope("DigiKey") == "approved-shared"
    assert capacity.evidence_scope("DigiKey") is None


def test_internal_budgets_cannot_be_raised_by_admin(monkeypatch):
    monkeypatch.setenv("CADIVOR_DIGIKEY_DAILY_REQUEST_BUDGET", "100")
    assert capacity.daily_budget("digikey", 200) == 100
    assert capacity.daily_budget("digikey", 30) == 30
    assert capacity.interactive_limit(100) == 90
    assert capacity.interactive_limit(1) == 0
    monkeypatch.setenv("CADIVOR_DIGIKEY_DAILY_REQUEST_BUDGET", "0")
    with pytest.raises(ValueError):
        capacity.daily_budget("digikey")


@pytest.fixture
def pg_state():
    dsn = os.getenv("CADIVOR_TEST_SUPPLIER_POSTGRES_URL")
    if not dsn:
        pytest.skip("Disposable Postgres URL not configured")
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
    schema = "capacity_test_" + uuid.uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as root:
        root.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            state = manager.PostgresState(make_conninfo(dsn, options=f"-c search_path={schema}"))
            state.ensure()
            yield state
        finally:
            root.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def test_shared_budget_reserve_and_cross_replica_admission(pg_state, monkeypatch):
    monkeypatch.setenv("CADIVOR_DIGIKEY_DAILY_REQUEST_BUDGET", "10")

    def request(i):
        # Separate state objects represent separate API replicas.
        state = manager.PostgresState(pg_state.dsn)
        with capacity.workspace_scope("tenant-" + str(i % 3)):
            return capacity.admit(state, "digikey", 0.005, 10)

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(request, range(15)))
    assert results.count("admitted") == 9
    assert results.count("daily_budget") == 6
    with capacity.workspace_scope("monitor", "monitoring"):
        assert capacity.admit(pg_state, "digikey", 0.005, 2) == "admitted"
        assert capacity.admit(pg_state, "digikey", 0.005, 2) == "daily_budget"
    with pg_state.query_connection() as conn:
        assert conn.execute("SELECT admitted FROM cadivor_supplier_capacity WHERE provider='digikey'").fetchone()[0] == 10
        assert conn.execute("SELECT count(*) FROM cadivor_supplier_admissions").fetchone()[0] == 0


def test_provider_header_ceiling_and_midday_seed(pg_state, monkeypatch):
    from integrations import supplier_health as health
    monkeypatch.setenv("CADIVOR_DIGIKEY_DAILY_REQUEST_BUDGET", "100")
    health.record_event(pg_state, "digikey", "http_requests")
    health.record_headers(pg_state, "digikey", {
        "X-RateLimit-Limit": "100", "X-RateLimit-Remaining": "2",
        "X-RateLimit-Reset": "3600",
    })
    with capacity.workspace_scope("tenant"):
        assert capacity.admit(pg_state, "digikey", 0, 2) == "admitted"
        assert capacity.admit(pg_state, "digikey", 0, 2) == "admitted"
        assert capacity.admit(pg_state, "digikey", 0, 2) == "provider_quota"
        # A late response must not replenish the observed window.
        health.record_headers(pg_state, "digikey", {"X-RateLimit-Limit": "100", "X-RateLimit-Remaining": "20",
                                                   "X-RateLimit-Reset": "3600"})
        assert capacity.admit(pg_state, "digikey", 0, 2) == "provider_quota"
    with pg_state.query_connection() as conn:
        assert conn.execute("SELECT admitted FROM cadivor_supplier_capacity WHERE provider='digikey'").fetchone()[0] == 3


def test_waiting_workspaces_take_turns(pg_state, monkeypatch):
    monkeypatch.setenv("CADIVOR_DIGIKEY_DAILY_REQUEST_BUDGET", "100")
    attempt = capacity._admission_attempt
    # Register three waiting tickets while pacing prevents admission.
    with pg_state.query_connection() as conn:
        conn.execute("""INSERT INTO cadivor_supplier_capacity(provider,day,admitted,next_at)
            VALUES ('digikey',(clock_timestamp() AT TIME ZONE 'UTC')::date,0,clock_timestamp() + interval '1 minute')""")
    assert attempt(pg_state, "digikey", "a1", "a", "interactive", 0, True)[0] == "wait"
    assert attempt(pg_state, "digikey", "a2", "a", "interactive", 0, True)[0] == "wait"
    assert attempt(pg_state, "digikey", "b1", "b", "interactive", 0, True)[0] == "wait"
    with pg_state.query_connection() as conn:
        conn.execute("UPDATE cadivor_supplier_capacity SET next_at=clock_timestamp() WHERE provider='digikey'")
    assert attempt(pg_state, "digikey", "a1", "a", "interactive", 0, False)[0] == "admitted"
    assert attempt(pg_state, "digikey", "a2", "a", "interactive", 0, False)[0] == "wait"
    assert attempt(pg_state, "digikey", "b1", "b", "interactive", 0, False)[0] == "admitted"
    assert attempt(pg_state, "digikey", "a2", "a", "interactive", 0, False)[0] == "admitted"
