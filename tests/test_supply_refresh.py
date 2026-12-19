from datetime import datetime, timedelta, timezone

from apps.api.supply_refresh import classify_supply_blocker, fresh_snapshot, hydrate_candidates, simulation_fit_evidence, passive_simulation_match

from integrations import supplier_aggregator, supplier_request_manager
import threading

import pytest


def test_readiness_uses_current_distinct_authorized_stock_and_horizon():
    def offer(supplier, stock, lead):
        return {"supplier": supplier, "stock": stock, "lead_time_weeks": lead,
                "stock_verified": True, "is_current": True}

    offers = [offer("DigiKey", 60, 2), offer("DigiKey", 50, 2),
              offer("Mouser", 40, 10), offer("Unknown", 1000, 0)]
    assert classify_supply_blocker(offers, "Active", False, 100, 16)["needs_alternates"] is False
    result = classify_supply_blocker(offers, "Active", False, 100, 8)
    assert result["reasons"] == ["lead_time_outside_horizon_or_unknown"]
    assert result["needs_alternates"] is False
    assert result["verified_stock"] == 100 and result["within_horizon_stock"] == 60
    assert classify_supply_blocker(offers, "Obsolete", False, 100, 0)["reasons"] == ["lifecycle_risk"]
    assert classify_supply_blocker(offers, "Active", True, 101, 0)["reasons"] == [
        "stock_shortfall", "lifecycle_conflict"]
    assert classify_supply_blocker([{**offers[0], "is_current": False}], "Active", False, 1, 0)["reasons"] == [
        "stock_unverified"]


def test_hydration_uses_only_matching_compliance_and_lifecycle():
    def listing(source, maker, rohs, lifecycle):
        return {"source": source, "provider_status": "ok", "manufacturer_part_number": "ALT",
                "manufacturer": maker, "stock_total": 100, "lead_time_weeks": 4,
                "lifecycle_status": lifecycle, "compliance_evidence": {
                    "rohs": {"reported_value": rohs, "evidence_class": "live-authorized-supplier"}}}

    rows = [listing("DigiKey", "Maker", "RoHS compliant", "Active"),
            listing("Mouser", "Other", "Not compliant", "Obsolete")]
    candidate = {"mpn": "ALT", "manufacturer": "Maker", "drop_in_verified": True}
    hydrated, _ = hydrate_candidates([candidate], lambda *a, **k: {"all_supplier_results": rows}, 50)
    assert hydrated[0]["lifecycle_status"] == "Active"
    assert hydrated[0]["rohs_status"] == "Supplier reports RoHS compliant"
    assert hydrated[0]["rohs_evidence_class"] == "live-authorized-supplier"
    rows.append(listing("Newark", "Maker", "Not compliant", "Obsolete"))
    hydrated, _ = hydrate_candidates([candidate], lambda *a, **k: {"all_supplier_results": rows}, 50)
    assert hydrated[0]["lifecycle_conflict"]
    assert hydrated[0]["compliance_evidence"]["rohs"]["conflict"]


def test_provisional_fit_requires_documented_matching_package_and_family():
    candidate = {"mpn": "ALT", "manufacturer": "Maker", "comparison_family": "Capacitor",
                 "comparison_rows": [{"Key": "package", "Status": "Match", "Part A MPN": "ORIG",
                    "Part B MPN": "ALT", "OriginalSource": "Datasheet p. 2",
                    "CandidateSource": "Datasheet p. 3"}]}
    matched = [{"description": "ceramic capacitor"}]
    assert simulation_fit_evidence(candidate, matched, "ORIG")
    assert not simulation_fit_evidence(candidate, [{"description": "resistor"}], "ORIG")
    assert not simulation_fit_evidence(candidate, matched, "OTHER")
    row = candidate["comparison_rows"][0]
    row["CandidateSource"] = "supplier catalog"
    assert not simulation_fit_evidence(candidate, matched, "ORIG")
    row["CandidateSource"] = "Datasheet p. 3"
    candidate["comparison_rows"].append({**row, "Key": "rated_voltage", "Status": "Different"})
    assert not simulation_fit_evidence(candidate, matched, "ORIG")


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


def test_targeted_discovery_falls_back_when_digikey_is_throttled(monkeypatch):
    calls = []
    monkeypatch.setattr(supplier_aggregator, "_provider_configured", lambda name: True)
    def throttled(mpn):
        calls.append("substitutes")
        raise RuntimeError("HTTP 429 rate limited")
    monkeypatch.setattr(supplier_aggregator, "search_digikey_substitutions", throttled)
    monkeypatch.setattr(supplier_aggregator, "search_digikey_catalog_candidates", lambda *a, **kw: calls.append("catalog") or [])
    monkeypatch.setattr(supplier_aggregator, "search_mouser_catalog_candidates", lambda query, **kw: calls.append(("mouser", query)) or [
        {"source": "Mouser", "manufacturer_part_number": "ALT", "manufacturer": "Other Maker",
         "stock_total": 1000, "description": "Ceramic capacitor"}])
    monkeypatch.setattr(supplier_aggregator, "search_newark_catalog_candidates", lambda *a, **kw: calls.append("newark") or [])
    result = supplier_aggregator.discover_alternative_candidates("ABC", include_family_search=False,
        targeted_only=True, manufacturer="Original Maker",
        original_data={"description": "Multilayer Ceramic Capacitor 0.1uF 50V X7R 0603"})
    assert calls[0] == "substitutes" and "newark" in calls and "catalog" not in calls
    assert any(isinstance(call, tuple) and "0.1uF 50V X7R 0603" in call[1] for call in calls)
    assert any(row.get("manufacturer") == "Other Maker" for row in result["candidates"])
    assert result["has_incomplete_evidence"]


def test_passive_catalog_fit_is_provisional_and_requires_all_values():
    original = {"description": "Multilayer Ceramic Capacitor 0.1uF 50V X7R 0603"}
    candidate = {"description": "Ceramic capacitor 100nF 50V X7R 0603", "package": "0603 (1608 Metric)"}
    assert passive_simulation_match(original, [candidate])
    assert not passive_simulation_match(original, [{**candidate, "description": "Ceramic capacitor 100nF 16V X7R 0603"}])
    assert not passive_simulation_match(original, [{**candidate, "package": "0805"}])
    assert not passive_simulation_match(original, [{"description": "Ceramic capacitor 100nF 50V 0603"}])
    assert not passive_simulation_match(original, [candidate, {**candidate, "description": "Ceramic capacitor 100nF 16V X7R 0603"}])
    hydrated, _ = hydrate_candidates([{"mpn": "ALT", "manufacturer": "Maker"}],
        lambda *a, **kw: {"all_supplier_results": [{**candidate, "source": "DigiKey",
            "provider_status": "ok", "manufacturer_part_number": "ALT", "manufacturer": "Maker",
            "stock_total": 500}]}, 100, original_mpn="ORIG", original_data=original)
    assert hydrated[0]["simulation_fit_verified"]
    assert hydrated[0]["simulation_fit_basis"] == "category_package_value_match"
    assert not hydrated[0].get("drop_in_verified")
    insufficient, _ = hydrate_candidates([{"mpn": "ALT", "manufacturer": "Maker"}],
        lambda *a, **kw: {"all_supplier_results": [{**candidate, "source": "DigiKey",
            "provider_status": "ok", "manufacturer_part_number": "ALT", "manufacturer": "Maker",
            "stock_total": 20}]}, 100, original_mpn="ORIG", original_data=original)
    assert not insufficient[0]["simulation_fit_verified"]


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


def test_provisional_catalog_agreement_is_category_scoped_and_rejects_conflicts():
    from apps.api.supply_refresh import catalog_simulation_fit
    candidate = {"mpn": "ALT", "comparison_family": "Capacitor", "comparison_rows": [
        {"Key": "capacitance", "Status": "Listing agreement", "Part A MPN": "ORIG", "Part B MPN": "ALT"},
        {"Key": "package", "Status": "Listing agreement", "Part A MPN": "ORIG", "Part B MPN": "ALT"},
    ]}
    offers = [{"description": "Ceramic capacitor"}]
    assert catalog_simulation_fit(candidate, offers, "ORIG")
    assert not catalog_simulation_fit(candidate, [{"description": "Resistor"}], "ORIG")
    assert not catalog_simulation_fit(candidate, offers, "OTHER")
    candidate["comparison_rows"].append({"Key": "rated_voltage", "Status": "Different",
        "Part A MPN": "ORIG", "Part B MPN": "ALT"})
    assert not catalog_simulation_fit(candidate, offers, "ORIG")


def test_provisional_passive_allows_unknown_rating_but_rejects_known_mismatch():
    original = {"description": "Multilayer Ceramic Capacitor 0.1uF 50V X7R 0603"}
    candidate = {"description": "Ceramic capacitor 100nF 0603"}
    assert passive_simulation_match(original, [candidate], provisional=True)
    assert not passive_simulation_match(original, [candidate])
    assert passive_simulation_match(original, [{"description": "Ceramic capacitor 100nF"}], provisional=True)
    assert not passive_simulation_match(original, [{**candidate, "rated_voltage": "16V"}], provisional=True)


def test_provisional_category_value_matches_do_not_override_known_conflicts():
    from apps.api.supply_refresh import provisional_category_value_match
    candidate = {"mpn": "ALT", "comparison_family": "Capacitor", "comparison_rows": [
        {"Key": "capacitance", "Status": "Listing agreement", "Part A MPN": "ORIG", "Part B MPN": "ALT"}]}
    matched = [{"description": "ceramic capacitor"}]
    assert provisional_category_value_match(candidate, matched, "ORIG")
    assert not provisional_category_value_match(candidate, [{"description": "resistor"}], "ORIG")
    candidate["comparison_rows"].append({"Key": "package", "Status": "Different", "Part A MPN": "ORIG", "Part B MPN": "ALT"})
    assert not provisional_category_value_match(candidate, matched, "ORIG")


def test_bulk_discovery_runs_one_catalog_query_per_blocker(monkeypatch):
    calls = []
    monkeypatch.setattr(supplier_aggregator, "_provider_configured", lambda name: True)
    for name in ("search_mouser_catalog_candidates", "search_newark_catalog_candidates", "search_digikey_catalog_candidates"):
        monkeypatch.setattr(supplier_aggregator, name, lambda query, _name=name, **kw: calls.append((_name, query)) or [])
    monkeypatch.setattr(supplier_aggregator, "search_digikey_substitutions",
                        lambda *a, **kw: pytest.fail("bulk discovery must not query substitutions first"))
    result = supplier_aggregator.discover_alternative_candidates(
        "ABC123", include_family_search=False, targeted_only=True, single_fallback=True,
        original_data={"description": "Ceramic capacitor 0.1uF 50V X7R 0603"})
    assert len(calls) == 1
    assert result["has_incomplete_evidence"]

def test_bulk_discovery_reuses_catalog_evidence_without_live_hydration():
    from datetime import datetime, timezone
    calls = []
    def unexpected_lookup(*args, **kwargs):
        calls.append(args)
        return {}
    candidate = {"mpn": "ALT", "manufacturer": "Maker", "discovery_supplier_evidence": {
        "source": "DigiKey", "retrieval_status": "available",
        "manufacturer_part_number": "ALT", "manufacturer": "Maker",
        "stock_total": 100, "retrieved_at": datetime.now(timezone.utc).isoformat(),
    }}
    hydrated, diagnostics = hydrate_candidates([candidate], unexpected_lookup, 10, discovery_only=True)
    assert not calls
    assert hydrated[0]["stock"] == 100
    assert hydrated[0]["stock_verified"] is True
    assert not hydrated[0].get("drop_in_verified")
    assert diagnostics[0]["reason"].startswith("stock_verified")


def test_bulk_exact_query_context_is_scoped():
    from integrations.supplier_aggregator import _PRIMARY_QUERY_ONLY, supplier_primary_query_only
    assert not _PRIMARY_QUERY_ONLY.get()
    with supplier_primary_query_only():
        assert _PRIMARY_QUERY_ONLY.get()
    assert not _PRIMARY_QUERY_ONLY.get()
