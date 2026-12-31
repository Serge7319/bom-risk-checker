"""Supplier admin authorization, quota parsing, and shared Postgres counters."""
import os
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

from apps.api import supplier_admin
from integrations import supplier_health as health
from integrations import supplier_request_manager as manager
from integrations.supplier_capacity import daily_budget, interactive_limit


def test_approved_daily_budgets(monkeypatch):
    for provider in ("MOUSER", "DIGIKEY", "NEWARK"):
        monkeypatch.delenv(f"CADIVOR_{provider}_DAILY_REQUEST_BUDGET", raising=False)
    assert daily_budget("mouser") == 20000
    assert interactive_limit(daily_budget("mouser")) == 18000
    assert daily_budget("digikey") == daily_budget("newark") == 1000
    assert daily_budget("mouser", 1000) == 1000
    assert daily_budget("mouser", 20000) == 20000


def test_header_parsing_requires_valid_pair_and_preserves_reset():
    assert health.parse_headers({"X-RateLimit-Limit": "100", "x-ratelimit-remaining": "42",
                                 "X-RateLimit-ResetTime": "Thu, 31 Dec 2099 12:00:00 GMT"}) == (
        100, 42, datetime(2099, 12, 31, 12, tzinfo=timezone.utc))
    for headers in ({}, {"X-RateLimit-Limit": "10"},
                    {"X-RateLimit-Limit": "10", "X-RateLimit-Remaining": "11"},
                    {"X-RateLimit-Limit": "bad", "X-RateLimit-Remaining": "0"}):
        assert health.parse_headers(headers) is None


def test_local_backoff_and_provider_wait_both_apply():
    state = manager.LocalState()
    state.defer_local("digikey", 5)
    state.defer("digikey", 30)
    assert state.reserve("digikey", 0.5) > 20
    state.local_until.clear()
    assert state.reserve("digikey", 0.5) > 20


def test_transport_timeout_uses_local_backoff(monkeypatch):
    state = manager.LocalState()
    monkeypatch.setattr(manager, "shared_state", lambda: state)
    def timeout():
        raise TimeoutError()
    with pytest.raises(TimeoutError):
        manager.supplier_http_request("Mouser", timeout)
    assert state.local_until["mouser"] > 0
    # The regular paced slot can be later than the transport backoff for
    # slower providers. Remove that slot to test the local backoff alone.
    state.next_at.pop("mouser", None)
    assert state.cooldown("mouser") > 0
    with pytest.raises(RuntimeError, match="rate limited"):
        # A short budget cannot wait out the local backoff.
        with manager.supplier_time_budget(0.01):
            manager.supplier_http_request("Mouser", lambda: pytest.fail("unexpected request"))


def test_admin_routes_fail_closed_and_validate_mutations(monkeypatch):
    context = {"user_id": "user-1", "platform_role": "admin"}
    async def auth(request, **kwargs):
        return dict(context), None
    async def read(request):
        return await request.json(), None
    monkeypatch.setattr(supplier_admin.supabase_auth, "require_admin_assurance", lambda _: None)
    monkeypatch.setattr(supplier_admin, "_is_super_admin", lambda _: False)
    app = Starlette(routes=supplier_admin.supplier_admin_routes(auth, lambda: True, read))
    client = TestClient(app)
    assert client.get("/admin/supplier-health").status_code == 403
    assert client.put("/admin/supplier-health/digikey/cap", json={"daily_cap": 100}).status_code == 403
    monkeypatch.setattr(supplier_admin, "_is_super_admin", lambda _: True)
    monkeypatch.setattr(supplier_admin, "shared_state", lambda: object())
    assert client.put("/admin/supplier-health/digikey/cap", json={}).status_code == 400
    assert client.put("/admin/supplier-health/digikey/cap", json={"daily_cap": -1}).status_code == 400
    assert client.post("/admin/supplier-health/digikey/clear-local-cooldown", json={}).status_code == 400
    context["platform_role"] = "user"
    assert client.get("/admin/supplier-health").status_code == 403


def test_postgres_supplier_health(monkeypatch):
    dsn = os.getenv("CADIVOR_TEST_SUPPLIER_POSTGRES_URL")
    if not dsn:
        pytest.skip("Disposable Postgres URL not configured")
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    schema = "health_test_" + uuid.uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as root:
        root.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            test_dsn = make_conninfo(dsn, options=f"-c search_path={schema}")
            state = manager.PostgresState(test_dsn)
            state.ensure()
            for event in ("http_requests", "http_requests", "cache_hit", "cache_miss", "cache_bypass",
                          "rate_limited", "locally_deferred"):
                health.record_event(state, "DigiKey", event)
            health.record_headers(state, "DigiKey", {"X-RateLimit-Limit": "100", "X-RateLimit-Remaining": "98",
                                                     "X-RateLimit-Reset": "3600"})
            health.update_cap(state, "digikey", 1000, "admin-1")
            state.defer("digikey", 60)
            state.defer_local("digikey", 120)
            assert state.reserve("digikey", 0.5) > 100
            item = health.snapshot(state)["providers"][0]
            assert (item["requests_today"], item["requests_24h"], item["cache_hits"],
                    item["cache_misses"], item["http_429s"], item["deferred_calls"]) == (2, 2, 1, 2, 1, 1)
            assert item["daily_cap"] == 1000 and item["quota"]["remaining"] == 98
            assert health.clear_local_cooldown(state, "digikey", "admin-1")
            assert state.reserve("digikey", 0.5) > 50
            assert health.snapshot(state)["providers"][0]["protected_until"]
            assert not health.clear_local_cooldown(state, "digikey", "admin-1")
            with state.query_connection() as conn:
                assert conn.execute("SELECT count(*) FROM cadivor_supplier_admin_audit").fetchone()[0] == 3
        finally:
            root.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


@pytest.mark.parametrize("cap", [True, 0, -1, 1.5, "100", 10**20])
def test_invalid_caps_rejected(cap):
    with pytest.raises(ValueError):
        health.update_cap(SimpleNamespace(), "digikey", cap, "admin")
