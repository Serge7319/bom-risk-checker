from datetime import datetime, timezone

import pytest

from integrations import supplier_request_manager as cache
from integrations import supplier_aggregator as agg
from integrations.supplier_capacity import workspace_scope
from integrations.newark_client import infer_newark_lifecycle
from integrations.mouser_client import infer_lifecycle_status
from apps.api import monitoring_scheduler as monitoring, monitoring_store


def offer(source, **changes):
    return {"source": source, "provider_status": "AVAILABLE", "manufacturer_part_number": "ABC-12",
            "manufacturer": "Texas Instruments", "lifecycle_status": "Active", "stock_total": 50,
            "unit_price": 1.2, "retrieved_at": "2026-12-28T12:00:00Z", **changes}


def test_mouser_never_reads_or_writes_cache_by_default(monkeypatch):
    monkeypatch.delenv("CADIVOR_MOUSER_CACHE_APPROVED", raising=False)
    cache.clear_local_cache()
    calls = []
    def lookup():
        return cache.cached_supplier_lookup("Mouser", "ABC", "Maker",
            lambda: calls.append(1) or {"source": "Mouser"}, bool)
    lookup()
    lookup()
    assert len(calls) == 2
    assert not cache.shared_state().values
    assert cache.supplier_cache_ttl("Newark") <= 48 * 3600


def test_mouser_workspace_requires_separate_report_rights(monkeypatch):
    monkeypatch.delenv("CADIVOR_MOUSER_REPORT_RETENTION_APPROVED", raising=False)
    monkeypatch.setattr(agg, "_provider_configured", lambda _: True)
    with workspace_scope("workspace-a"):
        assert agg._supplier_lookup_callable("Mouser") is None
        monkeypatch.setenv("CADIVOR_MOUSER_REPORT_RETENTION_APPROVED", "1")
        assert agg._supplier_lookup_callable("Mouser") is not None
    monkeypatch.delenv("CADIVOR_MOUSER_CACHE_APPROVED", raising=False)
    assert cache.supplier_cache_ttl("Mouser") == 0


@pytest.mark.parametrize("changes", [
    {"lifecycle_status": "Unknown"}, {"lifecycle_status": ""},
    {"manufacturer": "Other"}, {"manufacturer_part_number": "OTHER"},
])
def test_missing_or_unresolved_identity_targets_digikey(changes):
    assert agg._needs_digikey_target([offer("Newark", **changes)], "ABC-12", "Texas Instruments")


@pytest.mark.parametrize("changes", [
    {"lifecycle_status": "Obsolete"}, {"lifecycle_status": "NRND"},
    {"stock_total": None}, {"unit_price": None}, {"stock_total": 0}, {"lead_time_weeks": 26},
])
def test_known_lifecycle_does_not_spend_digikey_on_commercial_risk(changes):
    assert not agg._needs_digikey_target([offer("Mouser", **changes)], "ABC-12", "Texas Instruments", "High")


def test_missing_and_conflicting_evidence_target_digikey():
    assert agg._needs_digikey_target([], "ABC-12", "Texas Instruments")
    assert agg._needs_digikey_target(
        [offer("Mouser"), offer("Newark", lifecycle_status="Obsolete")], "ABC-12", "Texas Instruments"
    )


def test_routing_order_and_forced_refresh(monkeypatch):
    calls = []
    monkeypatch.setattr(agg, "_supplier_lookup_callable", lambda name: None if name == "Nexar Supply" else object())
    monkeypatch.setattr(agg, "_safe_supplier_lookup", lambda name, *args: calls.append(name) or offer(name))
    agg.get_supplier_results("ABC-12", manufacturer="Texas Instruments")
    assert calls == ["Mouser", "Newark"]
    calls.clear()
    agg.get_supplier_results("ABC-12", manufacturer="Texas Instruments", force_digikey=True)
    assert calls == ["Mouser", "Newark", "DigiKey"]
    calls.clear()
    agg.get_supplier_results("ABC-12", manufacturer="Texas Instruments", risk_hint="High")
    assert calls == ["Mouser", "Newark"]


def test_bom_prefetch_reuses_only_scoped_mouser_result(monkeypatch):
    calls = []
    monkeypatch.setattr(agg, "_supplier_lookup_callable", lambda name: None if name == "Nexar Supply" else object())
    monkeypatch.setattr(agg, "_safe_supplier_lookup", lambda name, *args: calls.append(name) or offer(name))
    key, entry = agg.prefetch_mouser_primary("ABC-12", "Texas Instruments")
    with agg.mouser_prefetch_scope({key: entry}):
        agg.get_supplier_results("ABC-12", manufacturer="Texas Instruments")
    assert calls == ["Mouser", "Newark"]
    calls.clear()
    agg.get_supplier_results("ABC-12", manufacturer="Texas Instruments")
    assert calls == ["Mouser", "Newark"]


def test_prefetched_deferrals_reach_bom_recovery(monkeypatch):
    monkeypatch.setattr(agg, "_supplier_lookup_callable", lambda _: None)
    key = agg._mouser_identity("ABC-12", "Texas Instruments")
    with agg.mouser_prefetch_scope({key: (offer("Mouser"), ("Mouser",))}), agg.telemetry.capture_deferrals() as reasons:
        agg.get_supplier_results("ABC-12", manufacturer="Texas Instruments")
    assert reasons == ["Mouser"]


def test_missing_lifecycle_is_unknown():
    assert infer_lifecycle_status({"Availability": "In stock"}) == "Unknown"
    assert infer_newark_lifecycle({"status": "Active", "stock": 50}) == "Unknown"
    assert infer_newark_lifecycle({"lifecycleStatus": "Active"}) == "Active"


def test_daily_and_weekly_due_use_utc_calendar_days():
    snap = {"retrieved_at": "2026-12-21T00:10:00Z"}
    now = datetime(2026, 12, 28, 0, 1, tzinfo=timezone.utc)
    assert monitoring.monitoring_due(snap, False, now)
    assert not monitoring.monitoring_due(snap, False, datetime(2026, 12, 27, tzinfo=timezone.utc))
    assert monitoring.monitoring_due(snap, True, datetime(2026, 12, 22, tzinfo=timezone.utc))
    assert not monitoring.monitoring_due(snap, True, datetime(2026, 12, 21, 23, tzinfo=timezone.utc))
    assert monitoring.monitoring_due(None, False, now)
    assert monitoring.monitoring_due({"retrieved_at": "invalid"}, False, now)


def test_daily_flags_are_workspace_and_analysis_scoped():
    monitoring_store.reset_monitoring_store_for_tests()
    monitoring_store.set_daily_part("a", "report", "ABC-12", True)
    assert monitoring_store.daily_parts("a", "report") == {"ABC-12"}
    assert not monitoring_store.daily_parts("b", "report")
    assert not monitoring_store.daily_parts("a", "other")
    monitoring_store.set_daily_part("a", "report", "ABC-12", False)
    assert not monitoring_store.daily_parts("a", "report")


def test_only_high_or_obsolete_eligible():
    report = {"parts": [{"MPN": "A", "risk_level": "High"}, {"MPN": "B", "Lifecycle": "Obsolete"},
                        {"MPN": "C", "risk_level": "Low"}, {"MPN": "D", "Lifecycle": "Unknown"}]}
    assert set(monitoring.daily_candidates(report)) == {"A", "B"}


def test_live_preview_never_caches_even_when_storage_is_approved(monkeypatch):
    monkeypatch.setenv("CADIVOR_MOUSER_CACHE_APPROVED", "1")
    monkeypatch.delenv("CADIVOR_MOUSER_REPORT_RETENTION_APPROVED", raising=False)
    monkeypatch.setattr(agg, "_provider_configured", lambda _: True)
    cache.clear_local_cache()
    calls = []
    with workspace_scope("workspace-a"), cache.supplier_live_preview():
        assert agg._supplier_lookup_callable("Mouser") is not None
        for _ in range(2):
            cache.cached_supplier_lookup("Mouser", "ABC", "Maker",
                lambda: calls.append(1) or {"source": "Mouser"}, bool)
    assert len(calls) == 2
    assert not cache.shared_state().values
    with workspace_scope("workspace-a"):
        assert agg._supplier_lookup_callable("Mouser") is None
