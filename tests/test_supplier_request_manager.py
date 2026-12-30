"""Supplier coordination tests. Set CADIVOR_TEST_SUPPLIER_POSTGRES_URL for DB tests."""
import os
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from integrations import supplier_request_manager as manager


def test_query_connections_are_reused_and_discarded_after_errors(monkeypatch):
    class Connection:
        closed = False
        broken = False

        def close(self):
            self.closed = True

    connections = []
    state = manager.PostgresState("test-pool-" + str(time.time_ns()))

    def connect():
        conn = Connection()
        connections.append(conn)
        return conn

    monkeypatch.setattr(state, "connect", connect)
    with state.query_connection() as first:
        pass
    with pytest.raises(ValueError):
        with state.query_connection() as second:
            assert second is first
            raise ValueError("query failed")
    assert first.closed
    with state.query_connection() as third:
        assert third is not first
    assert len(connections) == 2
    third.close()


@pytest.fixture(autouse=True)
def local_state(monkeypatch):
    monkeypatch.delenv("CADIVOR_MIGRATION_DATABASE_URL", raising=False)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT", raising=False)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_ID", raising=False)
    manager.clear_local_cache()
    yield
    manager.clear_local_cache()


def valid(result):
    return isinstance(result, dict) and not result.get("error") and result.get("stock") is not None


def test_single_flight_and_expiry():
    calls = []
    def operation():
        calls.append(1)
        time.sleep(0.02)
        return {"stock": 12}
    def lookup(_):
        return manager.cached_supplier_lookup("DigiKey", "ABC", "Maker", operation, valid)
    with ThreadPoolExecutor(max_workers=12) as pool:
        assert list(pool.map(lookup, range(24))) == [{"stock": 12}] * 24
    assert len(calls) == 1
    state = manager.shared_state()
    for key in state.values:
        state.values[key] = (0, state.values[key][1])
    lookup(0)
    assert len(calls) == 2


@pytest.mark.parametrize("failure", [
    {"error": "HTTP 429"}, {"error": "HTTP 503"}, {"stock": None},
    TimeoutError("supplier timeout"),
])
def test_failures_are_never_cached(failure):
    calls = []
    def operation():
        calls.append(1)
        if len(calls) == 1:
            if isinstance(failure, Exception):
                raise failure
            return failure
        return {"stock": 0}
    try:
        manager.cached_supplier_lookup("Newark", "ABC", "", operation, valid)
    except TimeoutError:
        pass
    assert manager.cached_supplier_lookup("Newark", "ABC", "", operation, valid) == {"stock": 0}
    assert manager.cached_supplier_lookup("Newark", "ABC", "", operation, valid) == {"stock": 0}
    assert len(calls) == 2


def test_pacing_and_retry_after_are_shared():
    state = manager.shared_state()
    assert state.reserve("digikey", 0.2) == 0
    assert state.reserve("digikey", 0.2) > 0
    assert state.reserve("mouser", 0.2) == 0
    state.defer("digikey", 3)
    assert state.reserve("digikey", 0.2) > 2
    assert manager.retry_after_seconds({"Retry-After": "12"}) == 12


@pytest.mark.parametrize("status", [429, 503])
def test_http_response_defers_provider(status, monkeypatch):
    monkeypatch.setenv("CADIVOR_DIGIKEY_REQUESTS_PER_SECOND", "100")
    response = SimpleNamespace(status_code=status, headers={"Retry-After": "4"})
    assert manager.supplier_http_request("DigiKey", lambda: response) is response
    assert manager.shared_state().reserve("digikey", 0.01) > 3


@pytest.mark.parametrize("size", [36, 50, 100], ids=["SPY-1-shaped", "50-part", "100-part"])
def test_basket_cold_warm_and_partial_failure(size):
    # Synthetic basket with representative SPY-1 identifiers, not a live BOM.
    mpns = ["STM32F405RGT6", "TLV75533PDBVR", "MCP9808-E/MS",
            "W25Q64JVSSIQ", "GRM188R71H104KA93D"]
    mpns += [f"TEST-PART-{i}" for i in range(size - len(mpns))]
    calls = []
    def fetch(mpn):
        def operation():
            calls.append(mpn)
            return {"error": "HTTP 503"} if mpn == mpns[0] else {"stock": 100}
        return manager.cached_supplier_lookup("DigiKey", mpn, "", operation, valid)
    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(fetch, mpns))
        assert len(calls) == size
        list(pool.map(fetch, mpns))
    assert len(calls) == size + 1
    print(f"synthetic {size} parts, cold+warm {time.perf_counter()-start:.3f}s, {len(calls)} lookups")


def test_shared_postgres_single_flight_and_pacing(monkeypatch):
    dsn = os.getenv("CADIVOR_TEST_SUPPLIER_POSTGRES_URL")
    if not dsn:
        pytest.skip("Disposable Postgres URL not configured")
    monkeypatch.setenv("CADIVOR_MIGRATION_DATABASE_URL", dsn)
    unique = f"test-{time.time_ns()}"
    calls = []
    def operation():
        calls.append(1)
        time.sleep(0.05)
        return {"stock": 42}
    from integrations.supplier_capacity import workspace_scope
    def lookup(_):
        with workspace_scope("postgres-test-workspace"):
            return manager.cached_supplier_lookup("DigiKey", unique, "", operation, valid)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lookup, range(16)))
    assert results == [{"stock": 42}] * 16
    assert len(calls) == 1
    first, second = manager.PostgresState(dsn), manager.PostgresState(dsn)
    assert first.reserve(unique, 2) == 0
    assert second.reserve(unique, 2) > 0
    assert second.quota_status(unique)["cooldown_until"] is None
    first.defer(unique, 5)
    assert second.reserve(unique, 2) > 4
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    reset = {"reset_at": (now + timedelta(seconds=5)).isoformat(),
             "observed_at": now.isoformat(), "window": "daily", "source": "reset_time_header"}
    first.record_quota_reset(unique, reset)
    status = second.quota_status(unique)
    assert status["retry_at"] and status["cooldown_until"] and status["reset_at"] == reset["reset_at"]
    assert status["window"] == "daily" and status["source"] == "reset_time_header"


def _process_lookup(dsn, key, calls, output):
    os.environ["CADIVOR_MIGRATION_DATABASE_URL"] = dsn
    def operation():
        with calls.get_lock():
            calls.value += 1
        time.sleep(0.1)
        return {"stock": 17}
    from integrations.supplier_capacity import workspace_scope
    with workspace_scope("postgres-test-workspace"):
        output.put(manager.cached_supplier_lookup("DigiKey", key, "", operation, valid))


def test_postgres_deduplicates_across_processes():
    import multiprocessing
    dsn = os.getenv("CADIVOR_TEST_SUPPLIER_POSTGRES_URL")
    if not dsn:
        pytest.skip("Disposable Postgres URL not configured")
    if "fork" not in multiprocessing.get_all_start_methods():
        pytest.skip("Requires fork")
    ctx = multiprocessing.get_context("fork")
    calls, output = ctx.Value("i", 0), ctx.Queue()
    key = f"process-test-{time.time_ns()}"
    workers = [ctx.Process(target=_process_lookup, args=(dsn, key, calls, output)) for _ in range(4)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=20)
        assert worker.exitcode == 0
    assert [output.get(timeout=2) for _ in workers] == [{"stock": 17}] * 4
    assert calls.value == 1


def test_discovery_cache_scopes_query_arguments_and_skips_errors():
    calls = []
    def fetch():
        calls.append(1)
        return [{"candidate": "ALT"}]
    for arguments in (["ABC", False], ["ABC", False], ["ABC", True]):
        assert manager.cached_supplier_operation("Newark", "catalog", arguments, fetch, bool)
    assert len(calls) == 2
    def failure():
        calls.append(1)
        raise TimeoutError("provider timeout")
    for _ in range(2):
        with pytest.raises(TimeoutError):
            manager.cached_supplier_operation("Newark", "catalog", ["FAIL"], failure, bool)
    assert len(calls) == 4


def test_digikey_quota_headers_pause_future_requests():
    response = SimpleNamespace(status_code=200, headers={
        "X-BurstLimit-Remaining": "0", "X-BurstLimit-Reset": "40",
        "X-RateLimit-Remaining": "1000",
    })
    manager.supplier_http_request("DigiKey", lambda: response)
    with pytest.raises(RuntimeError, match="rate limited"):
        manager.supplier_http_request("DigiKey", lambda: response)


def test_quota_reset_is_persisted_and_reported_without_counting_http_429():
    from integrations import supplier_telemetry as telemetry

    response = SimpleNamespace(status_code=200, headers={
        "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "3600",
        "X-RateLimit-ResetTime": "Thu, 31 Dec 2099 12:00:00 GMT",
    })
    collector = telemetry.SupplierTelemetry()
    with telemetry.collect(collector), telemetry.stage("primary"):
        manager.supplier_http_request("DigiKey", lambda: response)
        with pytest.raises(RuntimeError, match="rate limited"):
            manager.supplier_http_request("DigiKey", lambda: pytest.fail("quota exhausted"))
    snapshot = collector.snapshot()
    reset = snapshot["provider_quota_resets"]["DigiKey"]
    assert reset["reset_at"] == "2099-12-31T12:00:00+00:00"
    assert reset["source"] == "reset_time_header" and reset["window"] == "daily"
    assert snapshot["deferred_requests"] == 1
    assert snapshot["providers"]["DigiKey"]["primary"].get("rate_limited", 0) == 0
    assert manager.shared_state().quota_status("digikey")["reset_at"] == reset["reset_at"]


def test_non_mapping_response_headers_do_not_break_lookup():
    from unittest.mock import Mock
    response = Mock(status_code=200)
    assert manager.supplier_http_request("DigiKey", lambda: response) is response


def test_digikey_ceiling_and_shared_backoff(monkeypatch):
    monkeypatch.setenv("CADIVOR_DIGIKEY_REQUESTS_PER_SECOND", "90")
    assert manager.provider_interval("DigiKey") == pytest.approx(1 / 1.8)
    state = manager.shared_state()
    monkeypatch.setattr(state, "reserve", lambda *args: 0)
    response = SimpleNamespace(status_code=429, headers={})
    manager.supplier_http_request("DigiKey", lambda: response)
    first = state.next_at["digikey"] - time.monotonic()
    state.next_at["digikey"] = time.monotonic()  # simulate the cooldown elapsing
    manager.supplier_http_request("DigiKey", lambda: response)
    second = state.next_at["digikey"] - time.monotonic()
    assert 1 < first <= 2 and 3 < second <= 4
    with pytest.raises(RuntimeError, match="rate limited"):
        manager.supplier_http_request("DigiKey", lambda: response)
    state.next_at["digikey"] = time.monotonic()
    manager.supplier_http_request("DigiKey", lambda: SimpleNamespace(status_code=200, headers={}))
    assert state.failures["digikey"] == 0


def test_long_digikey_cooldown_does_not_sleep_or_call_provider(monkeypatch):
    state = manager.shared_state()
    state.defer("digikey", 60)
    calls = []
    monkeypatch.setattr(manager.time, "sleep", lambda _: pytest.fail("Cooldown must not sleep"))
    with pytest.raises(RuntimeError, match="rate limited"):
        manager.supplier_http_request("DigiKey", lambda: calls.append(1))
    assert not calls
    assert manager.supplier_http_request("Mouser", lambda: SimpleNamespace(status_code=200, headers={}))


def test_bulk_budget_waits_for_a_paced_slot_without_bypassing_limits(monkeypatch):
    clock = [0.0]
    fake_time = SimpleNamespace(monotonic=lambda: clock[0],
                                sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setattr(manager, "time", fake_time)
    class State:
        def reserve(self, provider, interval):
            assert provider == "newark"
            return max(0.0, 3.0 - clock[0])
        def failure_count(self, provider, failed):
            return 0
    response = SimpleNamespace(status_code=200, headers={})
    with manager.supplier_time_budget(5):
        result = manager._paced_supplier_http_request(
            State(), "Newark", lambda **kwargs: response)
    assert result is response
    assert clock[0] == pytest.approx(3.0)


def test_pacing_does_not_dispatch_before_an_unavailable_slot(monkeypatch):
    state = manager.shared_state()
    state.defer("newark", 60)
    with manager.supplier_time_budget(0.1), pytest.raises(RuntimeError, match="rate limited"):
        manager._paced_supplier_http_request(state, "Newark", lambda: pytest.fail("sent during cooldown"))


def test_local_quota_status_separates_pacing_from_cooldown(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(manager.time, "monotonic", lambda: clock[0])
    state = manager.LocalState()
    assert state.reserve("digikey", 10) == 0
    assert state.quota_status("digikey")["retry_at"]
    assert state.quota_status("digikey")["cooldown_until"] is None
    state.defer("digikey", 30)
    assert state.quota_status("digikey")["cooldown_until"]
    clock[0] += 31
    assert state.quota_status("digikey")["cooldown_until"] is None
    state.defer_local("digikey", 5)
    assert state.quota_status("digikey")["cooldown_until"]
