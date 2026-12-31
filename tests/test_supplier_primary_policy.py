"""Primary evidence policy and explicit refresh regression tests."""
from types import SimpleNamespace

import pytest

from integrations import supplier_aggregator as agg
from integrations import supplier_request_manager as manager
from integrations import mouser_client, newark_client
from integrations.provider_health import summarize_provider_health


@pytest.fixture(autouse=True)
def local_cache(monkeypatch):
    monkeypatch.delenv("CADIVOR_MIGRATION_DATABASE_URL", raising=False)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT", raising=False)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_ID", raising=False)
    manager.clear_local_cache()
    yield
    manager.clear_local_cache()


def offer(source, **overrides):
    return dict(source=source, provider_status="AVAILABLE", manufacturer_part_number="ABC-12",
                manufacturer="Texas Instruments", lifecycle_status="Active", stock_total=0,
                unit_price=1.25, retrieved_at="2026-12-24T12:00:00Z", **{}) | overrides


@pytest.mark.parametrize("bad", [
    {"provider_status": "PART_NOT_FOUND"}, {"provider_status": "RATE_LIMITED"},
    {"error": "failed"}, {"stock_total": None}, {"unit_price": 0},
    {"unit_price": float("nan")}, {"lifecycle_status": "Unknown"},
    {"lifecycle_status": "Obsolete"}, {"manufacturer_part_number": "ABC12"},
    {"manufacturer": "Murata"}, {"retrieved_at": ""},
])
def test_missing_or_conflicting_evidence_requires_newark(monkeypatch, bad):
    calls = []
    def lookup(source):
        def run(name, *args):
            calls.append(name)
            return offer(name, **bad) if name == "DigiKey" else offer(name)
        return run
    monkeypatch.setattr(agg, "_safe_supplier_lookup", lookup(None))
    monkeypatch.setattr(agg, "_supplier_lookup_callable", lambda _: object())
    with manager.supplier_primary_query_only():
        agg.get_supplier_results("ABC-12", manufacturer="Texas Instruments")
    assert "Newark" in calls


def test_two_verified_sources_skip_digikey_and_record_gap(monkeypatch):
    calls = []
    def lookup(name, *args):
        calls.append(name)
        return offer(name, stock_total=10)
    monkeypatch.setattr(agg, "_safe_supplier_lookup", lookup)
    monkeypatch.setattr(agg, "_supplier_lookup_callable", lambda name: None if name == "Nexar Supply" else object())
    with manager.supplier_primary_query_only():
        results = agg.get_supplier_results("ABC-12", manufacturer="Texas Instruments")
    assert calls == ["Mouser", "Newark"]
    assert next(r for r in results if r["source"] == "DigiKey")["provider_status"] == "SKIPPED_BY_POLICY"
    health = summarize_provider_health(results)
    assert health["skipped_sources"] == ["DigiKey"]
    assert health["responded_count"] < health["configured_count"]


def test_adapters_make_one_primary_request(monkeypatch):
    calls = []
    monkeypatch.setattr(mouser_client, "get_secret", lambda *a, **k: "test")
    monkeypatch.setattr(mouser_client, "_mouser_search_parts",
                        lambda endpoint, *a: (calls.append(endpoint) or [], False))
    with manager.supplier_primary_query_only():
        mouser_client.search_mouser_by_part_number("ABC")
    assert calls == ["partnumber"]
    calls.clear()
    class Response:
        def raise_for_status(self): pass
        def json(self): return {"manufacturerPartNumberSearchReturn": {"products": []}}
    monkeypatch.setattr(newark_client, "get_secret", lambda *a, **k: "test")
    monkeypatch.setattr(newark_client, "supplier_http_request",
                        lambda *a, **k: (calls.append(k["params"]["term"]) or Response()))
    with manager.supplier_primary_query_only():
        newark_client.search_newark_by_part_number("ABC")
    assert calls == ["manuPartNum:ABC"]


def test_manual_search_retains_fallback_and_primary_listing_avoids_sku(monkeypatch):
    calls = []
    monkeypatch.setattr(mouser_client, "get_secret", lambda *a, **k: "test")
    monkeypatch.setattr(mouser_client, "_mouser_search_parts",
                        lambda endpoint, *a: (calls.append(endpoint) or [], False))
    mouser_client.search_mouser_by_part_number("ABC")
    assert calls == ["partnumber", "keyword"]
    monkeypatch.setattr(newark_client, "resolve_newark_listing",
                        lambda product, **kw: {"sku_lookup_allowed": kw["allow_sku_lookup"]})
    with manager.supplier_primary_query_only():
        assert newark_client.normalize_newark_product({})["sku_lookup_allowed"] is False


def test_ttl_and_manual_bypass_update_cache():
    calls = []
    def fetch():
        calls.append(1)
        return {"version": len(calls)}
    def get():
        return manager.cached_supplier_lookup("Newark", "ABC", "Maker", fetch, bool)
    assert get()["version"] == 1
    state = manager.shared_state()
    assert 43190 < next(iter(state.values.values()))[0] - __import__("time").monotonic() <= 43200
    assert get()["version"] == 1
    with manager.supplier_cache_bypass():
        assert get()["version"] == 2
    assert get()["version"] == 2


@pytest.mark.parametrize("provider", ["DigiKey", "Mouser"])
def test_local_pacing_deferral_is_distinct_from_http_429(monkeypatch, provider):
    from integrations import supplier_telemetry as telemetry

    state = SimpleNamespace(cooldown=lambda _: 60, reserve=lambda *_: 60)
    monkeypatch.setattr(manager, "shared_state", lambda: state)
    def unexpected_request(*args, **kwargs):
        pytest.fail("A locally deferred request must not reach the provider")

    collector = telemetry.SupplierTelemetry()
    with telemetry.collect(collector), telemetry.stage("primary"):
        with pytest.raises(RuntimeError, match="rate limited"):
            manager.supplier_http_request(provider, unexpected_request)
    counts = collector.snapshot()["providers"][provider]["primary"]
    assert counts["locally_deferred"] == 1
    assert counts.get("http_requests", 0) == 0
    assert counts.get("rate_limited", 0) == 0


def test_primary_and_manual_cache_namespaces_are_separate():
    calls = []
    def get():
        return manager.cached_supplier_lookup("Newark", "ABC", "Maker",
            lambda: {"version": len(calls.append(1) or calls)}, bool)
    assert get()["version"] == 1
    with manager.supplier_primary_query_only():
        assert get()["version"] == 2
        assert get()["version"] == 2


def test_discovery_only_for_high_or_obsolete(monkeypatch):
    from apps.api.legacy_supplier_workflow import _needs_alternative_search
    import src.risk_engine
    monkeypatch.setattr(src.risk_engine, "calculate_risk", lambda p: {"risk_level": p["risk"]})
    assert not _needs_alternative_search({"supplier_data_verified": True, "risk": "Medium"})
    assert _needs_alternative_search({"supplier_data_verified": True, "risk": "High"})
    assert _needs_alternative_search({"supplier_data_verified": True, "risk": "Medium", "lifecycle_status": "Obsolete"})
    assert not _needs_alternative_search({"supplier_data_verified": False, "risk": "High"})


def test_skipped_source_cannot_establish_a_stock_shortage(monkeypatch):
    from src import risk_engine
    fields = {
        "stock": {"evidence_class": "live-authorized-supplier", "sources": [
            {"source": "DigiKey", "stock": 0}, {"source": "Mouser", "stock": 0}]},
        "lifecycle": {"evidence_class": "live-authorized-supplier"},
        "identity": {"evidence_class": "live-authorized-supplier"},
    }
    monkeypatch.setattr(risk_engine, "_field_evidence", lambda _: {"fields": fields})
    monkeypatch.setattr(risk_engine, "_stock_value", lambda part, **kw: part["total_market_stock"])
    part = {"quantity": 10, "total_market_stock": 0, "stock_data_complete": True,
            "lifecycle_status": "Active", "supplier_count": 2,
            "provider_health": {"configured_count": 3, "successful_count": 2,
                                "skipped_sources": ["Newark"]}}
    result = risk_engine.calculate_risk(part)
    assert not any("No on-hand stock" in r for r in result["risk_reasons"])
    assert any("partial" in r.lower() for r in result["risk_reasons"])


import pandas as pd
from apps.api import synthetic_analyze as analysis
from apps.api import legacy_supplier_workflow as workflow
from integrations import digikey_client


def test_reverification_does_not_probe_digikey_before_routing(monkeypatch):
    frame = pd.DataFrame([{"mpn": "ABC", "manufacturer": "Maker"}])
    intake = SimpleNamespace(dataframe=lambda: frame)
    monkeypatch.setattr(analysis, "parse_bom_intake", lambda *a, **kw: intake)
    monkeypatch.setattr(analysis, "_require_analyzable", lambda _: None)
    monkeypatch.setattr(digikey_client, "search_digikey_by_part_number",
                        lambda _: pytest.fail("Unexpected DigiKey probe"))
    monkeypatch.setattr(analysis, "analyze_dataframe",
                        lambda *a, **kw: (_ for _ in ()).throw(ValueError("Reached routing")))
    with pytest.raises(ValueError, match="Reached routing"):
        analysis.analyze_upload(filename="bom.csv", payload=b"test", workspace_id="test",
                                persist=False, force_supplier_refresh=True)


@pytest.mark.parametrize("fresh", [False, True])
def test_only_explicit_reverification_bypasses_evidence_cache(monkeypatch, fresh):
    calls = []
    monkeypatch.setattr(workflow, "_part_data_for_row",
                        lambda row, **kw: calls.append(kw) or {"supplier_data_verified": False})
    monkeypatch.setattr(workflow, "_part_analysis", lambda row, **kw: {"MPN": row["mpn"]})
    frame = pd.DataFrame([{"mpn": "ABC", "manufacturer": "Maker", "quantity": 1}])
    assert workflow.analyze_rows(frame, deferred_work=[], force_supplier_refresh=fresh)
    assert calls == ([{"force_refresh": True}] if fresh else [{}])
