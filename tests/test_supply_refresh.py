from datetime import datetime, timedelta, timezone

from apps.api.supply_refresh import fresh_snapshot, hydrate_candidates
from integrations import supplier_aggregator, supplier_request_manager
import threading

import pytest


def test_snapshot_expiry_and_missing_context():
    now = datetime.now(timezone.utc)
    snapshot = {"exact_snapshot_at": now.isoformat(), "_discovery_context": {"mpn": "ABC"}}
    assert fresh_snapshot(snapshot, now)
    assert not fresh_snapshot(snapshot, now + timedelta(minutes=16))
    assert not fresh_snapshot({"exact_snapshot_at": now.isoformat()}, now)
    assert not fresh_snapshot({**snapshot, "exact_snapshot_at": "invalid"}, now)


def test_hydration_is_bounded_and_rejects_wrong_identity():
    candidates = [{"mpn": mpn, "manufacturer": "Maker", "source_identity_verified": True,
                   "recommendation_score": score} for score, mpn in enumerate(["A", "B", "C"])]
    calls = []

    def lookup(row, **kwargs):
        mpn = row["mpn"]
        calls.append(mpn)
        return {"all_supplier_results": [
            {"source": "DigiKey", "provider_status": "ok", "manufacturer_part_number": mpn,
             "manufacturer": "Maker", "stock_total": 12},
            {"source": "Mouser", "provider_status": "ok", "manufacturer_part_number": mpn,
             "manufacturer": "Wrong Maker", "stock_total": 500},
            {"source": "DigiKey", "provider_status": "ok", "manufacturer_part_number": mpn,
             "manufacturer": "Maker", "stock_total": 10},
        ]}

    hydrated, diagnostics = hydrate_candidates(candidates, lookup, 10)
    assert calls == ["C", "B"]
    assert [c.get("stock") for c in hydrated] == [12, 12, None]
    assert not any(c.get("drop_in_verified") for c in hydrated)
    assert "qualification_required" in diagnostics[0]["reason"]
    assert diagnostics[-1]["reason"] == "hydration_limit"


def test_hydration_failure_does_not_block_other_candidates():
    def lookup(row, **kwargs):
        if row["mpn"] == "A":
            raise TimeoutError()
        return {"all_supplier_results": []}

    candidates = [{"mpn": mpn, "manufacturer": "Maker", "source_identity_verified": True} for mpn in ["A", "B"]]
    _, diagnostics = hydrate_candidates(candidates, lookup, 1)
    assert [d["reason"] for d in diagnostics] == ["api_timeout", "identity_unverified; qualification_required"]


def test_hydration_can_verify_catalog_identity_without_qualifying_fit():
    candidate = {"mpn": "ALT", "manufacturer": "Maker", "source_identity_verified": False}
    def lookup(row, **kwargs):
        return {"all_supplier_results": [{"source": "DigiKey", "provider_status": "ok",
            "manufacturer_part_number": row["mpn"], "manufacturer": "Maker", "stock_total": 100}]}
    hydrated, diagnostics = hydrate_candidates([candidate], lookup, 50)
    assert hydrated[0]["source_identity_verified"] is True
    assert hydrated[0]["stock"] == 100
    assert not hydrated[0].get("drop_in_verified")
    assert diagnostics[0]["reason"] == "stock_verified; qualification_required"


def test_unverified_catalog_identity_is_not_accepted_on_mismatch():
    candidate = {"mpn": "ALT", "manufacturer": "Maker", "source_identity_verified": False}
    def lookup(row, **kwargs):
        return {"all_supplier_results": [{"source": "DigiKey", "provider_status": "ok",
            "manufacturer_part_number": "OTHER", "manufacturer": "Maker", "stock_total": 100}]}
    hydrated, diagnostics = hydrate_candidates([candidate], lookup, 50)
    assert not hydrated[0]["source_identity_verified"]
    assert hydrated[0]["stock"] is None
    assert diagnostics[0]["reason"].startswith("identity_unverified")


def test_targeted_discovery_runs_only_one_provider(monkeypatch):
    calls = []
    monkeypatch.setattr(supplier_aggregator, "_provider_configured", lambda name: True)
    monkeypatch.setattr(supplier_aggregator, "search_digikey_substitutions", lambda mpn: calls.append("substitutes") or [])
    monkeypatch.setattr(supplier_aggregator, "search_digikey_catalog_candidates", lambda *a, **kw: calls.append("catalog") or [])
    monkeypatch.setattr(supplier_aggregator, "search_mouser_catalog_candidates", lambda *a, **kw: calls.append("mouser") or [])
    monkeypatch.setattr(supplier_aggregator, "search_newark_catalog_candidates", lambda *a, **kw: calls.append("newark") or [])
    result = supplier_aggregator.discover_alternative_candidates("ABC", include_family_search=False, targeted_only=True)
    assert calls == ["substitutes"]
    assert result["has_incomplete_evidence"]


def test_supplier_budget_bounds_worker_wait_and_http_timeout(monkeypatch):
    semaphore = threading.BoundedSemaphore(1)
    semaphore.acquire()
    try:
        with supplier_request_manager.supplier_time_budget(0.02):
            with pytest.raises(TimeoutError):
                with supplier_request_manager.supplier_slot(semaphore):
                    pass
    finally:
        semaphore.release()
    monkeypatch.setattr(supplier_request_manager, "shared_state", supplier_request_manager.LocalState)
    seen = []
    with supplier_request_manager.supplier_time_budget(0.5):
        supplier_request_manager.supplier_http_request("DigiKey", lambda **kw: seen.append(kw["timeout"]) or object(), timeout=30)
    assert 0 < seen[0] <= 0.5
