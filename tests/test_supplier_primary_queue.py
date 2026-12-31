"""Primary pacing, identity and outcome accounting without external requests."""
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from types import SimpleNamespace

import pandas as pd
import pytest

from integrations import supplier_request_manager as manager
from integrations import supplier_telemetry as telemetry
from integrations import supplier_aggregator as aggregator
from apps.api import legacy_supplier_workflow as workflow


@pytest.fixture(autouse=True)
def local_state(monkeypatch):
    monkeypatch.delenv("CADIVOR_MIGRATION_DATABASE_URL", raising=False)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT", raising=False)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_ID", raising=False)
    manager.clear_local_cache()
    yield
    manager.clear_local_cache()


def test_mouser_pacing_respects_published_limit(monkeypatch):
    monkeypatch.setenv("CADIVOR_MOUSER_REQUESTS_PER_SECOND", "2")
    assert manager.provider_interval("Mouser") == pytest.approx(60 / 90)
    monkeypatch.delenv("CADIVOR_MOUSER_REQUESTS_PER_SECOND")
    assert manager.provider_interval("Mouser") == pytest.approx(60 / 90)
    monkeypatch.setenv("CADIVOR_MOUSER_REQUESTS_PER_SECOND", "0.25")
    assert manager.provider_interval("Mouser") == 4


def test_mouser_access_denial_stops_shared_requests():
    collector = telemetry.SupplierTelemetry()
    with telemetry.collect(collector), telemetry.stage("primary"), manager.supplier_primary_query_only():
        response = manager.supplier_http_request("Mouser", lambda: SimpleNamespace(status_code=403, headers={}))
        assert response.status_code == 403
        with pytest.raises(manager.SupplierLocalDeferred):
            manager.supplier_http_request("Mouser", lambda: pytest.fail("access denial bypassed"))
    counts = collector.snapshot()["providers"]["Mouser"]["primary"]
    assert counts["http_status"] == {"403": 1}
    assert counts["access_denied"] == 1
    assert counts["locally_deferred"] == 1


@pytest.mark.parametrize("provider", ["DigiKey", "Mouser", "Newark"])
def test_primary_workers_wait_for_normal_pacing_without_dropping_calls(monkeypatch, provider):
    monkeypatch.setattr(manager, "provider_interval", lambda _: 0.025)
    reservations = []
    state = manager.shared_state()
    reserve = state.reserve
    def track_reservation(*args):
        delay = reserve(*args)
        if not delay:
            reservations.append(time.monotonic())
        return delay
    monkeypatch.setattr(state, "reserve", track_reservation)
    collector = telemetry.SupplierTelemetry()
    def request():
        return SimpleNamespace(status_code=200, headers={})
    def lookup():
        with manager.supplier_primary_query_only():
            return manager.supplier_http_request(provider, request).status_code
    with telemetry.collect(collector), telemetry.stage("primary"):
        with ThreadPoolExecutor(max_workers=12) as pool:
            futures = [pool.submit(copy_context().run, lookup) for _ in range(24)]
            assert [f.result() for f in futures] == [200] * 24
    counts = collector.snapshot()["providers"][provider]["primary"]
    assert counts["http_requests"] == 24
    assert not counts.get("locally_deferred")
    assert len(reservations) == 24
    assert all(b - a >= 0.024 for a, b in zip(reservations, reservations[1:]))


@pytest.mark.parametrize("provider", ["DigiKey", "Mouser", "Newark"])
def test_primary_never_bypasses_shared_cooldown(provider):
    manager.shared_state().defer(provider.casefold(), 60)
    collector = telemetry.SupplierTelemetry()
    with telemetry.collect(collector), telemetry.stage("primary"), manager.supplier_primary_query_only():
        with pytest.raises(manager.SupplierLocalDeferred):
            manager.supplier_http_request(provider, lambda: pytest.fail("cooldown bypassed"))
    counts = collector.snapshot()["providers"][provider]["primary"]
    assert counts["locally_deferred"] == 1
    assert not counts.get("http_requests")
    assert not counts.get("rate_limited")


def test_primary_identity_and_provider_outcomes_are_separate(monkeypatch):
    monkeypatch.setattr(workflow, "_part_data_for_row",
                        lambda row: {"supplier_data_verified": False})
    monkeypatch.setattr(workflow, "_part_analysis", lambda row, **kw: {"MPN": row["mpn"]})
    frame = pd.DataFrame([
        {"mpn": "ABC-1", "manufacturer": "Texas Instruments", "quantity": 1},
        {"mpn": "abc-1", "manufacturer": "Texas Instruments", "quantity": 2},
        {"mpn": "ABC1", "manufacturer": "Texas Instruments", "quantity": 1},
    ])
    collector = telemetry.SupplierTelemetry()
    with telemetry.collect(collector), telemetry.stage("primary"):
        assert len(workflow.analyze_rows(frame, deferred_work=[])) == 3
    assert collector.snapshot()["primary_bom"] == {
        "rows": 3, "unique_identities": 2, "duplicate_rows": 1,
    }


def test_primary_reports_lookup_outcomes_even_without_http(monkeypatch):
    monkeypatch.setattr(aggregator, "_supplier_lookup_callable", lambda _: object())
    def lookup(name, *args):
        return {"source": name, "provider_status": "PART_NOT_FOUND"}
    monkeypatch.setattr(aggregator, "_safe_supplier_lookup", lookup)
    collector = telemetry.SupplierTelemetry()
    with telemetry.collect(collector), telemetry.stage("primary"), manager.supplier_primary_query_only():
        aggregator.get_supplier_results("ABC", manufacturer="Maker")
    counts = collector.snapshot()["providers"]["DigiKey"]["primary"]
    assert counts["lookup_started"] == 1
    assert counts["lookup_part_not_found"] == 1
    assert not counts.get("http_requests")
