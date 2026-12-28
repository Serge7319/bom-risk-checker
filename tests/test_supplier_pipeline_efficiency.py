"""Offline regressions for primary scheduling and exact evidence selection."""
import threading
import time

import pandas as pd
import pytest

from apps.api import legacy_supplier_workflow as workflow
from integrations import digikey_client, mouser_client, newark_client
from integrations import supplier_aggregator as aggregator
from integrations.supplier_request_manager import primary_query_only, supplier_primary_query_only
from src import risk_engine


def listing(**updates):
    return {
        "ManufacturerProductNumber": "ABC-12",
        "Manufacturer": {"Name": "Maker"},
        **updates,
    }


def test_digikey_prefers_complete_exact_listing_without_extra_requests():
    sparse = listing()
    complete = listing(ProductStatus={"Name": "Active"},
                       ProductUrl="https://www.digikey.com/product-detail/ABC-12",
                       QuantityAvailable=25, UnitPrice=1.25)
    assert digikey_client._exact_keyword_product(
        [sparse, complete], "ABC-12", manufacturer="Maker"
    ) is complete


def test_digikey_does_not_mix_brands_codes_or_hide_conflicting_lifecycle():
    sparse = listing()
    other_brand = listing(Manufacturer={"Name": "Other"},
                          ProductStatus="Active", ProductUrl="https://www.digikey.com/p")
    other_code = listing(ManufacturerProductNumber="ABC12",
                         ProductStatus="Active", ProductUrl="https://www.digikey.com/p")
    assert digikey_client._exact_keyword_product(
        [sparse, other_brand, other_code], "ABC-12", manufacturer="Maker"
    ) is sparse
    active = listing(ProductStatus="Active", ProductUrl="https://www.digikey.com/p")
    obsolete = listing(ProductStatus="Obsolete", ProductUrl="https://www.digikey.com/q")
    assert digikey_client._exact_keyword_product(
        [sparse, active, obsolete], "ABC-12", manufacturer="Maker"
    ) is sparse


@pytest.mark.parametrize("payload,expected", [
    ({"productStatus": {"Name": "Active"}}, "Active"),
    ({"lifecycleStatus": {"Value": "Obsolete"}, "status": "Active"}, "Obsolete"),
    ({"status": "Inactive"}, "Unknown"),
    ({"status": "Not active"}, "Unknown"),
    ({"status": "Available"}, "Unknown"),
    ({"productStatus": {"Name": "Not recommended"}}, "NRND"),
])
def test_newark_lifecycle_requires_explicit_status(payload, expected):
    assert newark_client.infer_newark_lifecycle(payload) == expected


def test_mouser_enum_lifecycle():
    assert mouser_client.infer_lifecycle_status(
        {"LifecycleStatus": {"Name": "Active"}}
    ) == "Active"
    assert mouser_client.infer_lifecycle_status({"Availability": "100 in stock"}) == "Unknown"


def test_mouser_selects_requested_manufacturer_from_same_response(monkeypatch):
    parts = [{"ManufacturerPartNumber": "ABC-12", "Manufacturer": maker}
             for maker in ("Other", "Texas Instruments")]
    calls = []
    monkeypatch.setattr(mouser_client, "get_secret", lambda *a, **kw: "test")
    monkeypatch.setattr(mouser_client, "_mouser_search_parts",
                        lambda *a: (calls.append(a[0]) or parts, False))
    monkeypatch.setattr(mouser_client, "normalize_mouser_part", lambda p: dict(p))
    with supplier_primary_query_only():
        result = aggregator._invoke_supplier_lookup(
            mouser_client.search_mouser_by_part_number, "ABC-12",
            source_name="Mouser", manufacturer="Texas Instruments", retry_limit=0,
        )
    assert calls == ["partnumber"]
    assert result["Manufacturer"] == "Texas Instruments"


def test_newark_selects_requested_manufacturer_from_same_response(monkeypatch):
    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"manufacturerPartNumberSearchReturn": {"products": [
                {"manufacturerPartNumber": "ABC-12", "brandName": maker}
                for maker in ("Other", "Texas Instruments")
            ]}}

    calls = []
    monkeypatch.setattr(newark_client, "get_secret", lambda *a, **kw: "test")
    monkeypatch.setattr(newark_client, "supplier_http_request",
                        lambda *a, **kw: calls.append(kw["params"]["term"]) or Response())
    monkeypatch.setattr(newark_client, "normalize_newark_product", lambda p: dict(p))
    result = newark_client.search_newark_by_part_number("ABC-12", manufacturer="Texas Instruments")
    assert calls == ["manuPartNum:ABC-12"]
    assert result["brandName"] == "Texas Instruments"


def test_bounded_workers_dedupe_and_score_once_per_line(monkeypatch):
    monkeypatch.setenv("CADIVOR_BOM_SUPPLIER_WORKERS", "3")
    lock = threading.Lock()
    active = peak = 0
    lookups, scores = [], []

    def lookup(row):
        nonlocal active, peak
        assert primary_query_only()
        with lock:
            active += 1
            peak = max(peak, active)
            lookups.append(row["mpn"])
        time.sleep(0.02)
        with lock:
            active -= 1
        return {"supplier_data_verified": True, "quantity": row["quantity"]}

    def score(part):
        scores.append(part["quantity"])
        return {"risk_level": "High" if part["quantity"] > 2 else "Low"}

    monkeypatch.setattr(workflow, "_part_data_for_row", lookup)
    monkeypatch.setattr(risk_engine, "calculate_risk", score)
    monkeypatch.setattr(workflow, "_part_analysis",
                        lambda row, **kw: {"mpn": row["mpn"], "risk": kw["risk_result"]["risk_level"]})
    frame = pd.DataFrame([
        {"mpn": f"ABC-{i}", "manufacturer": "Maker", "quantity": i + 1}
        for i in range(6)
    ] + [{"mpn": "ABC-0", "manufacturer": "Maker", "quantity": 10}])
    deferred = []
    results = workflow.analyze_rows(frame, deferred_work=deferred)
    assert 1 < peak <= 3
    assert len(lookups) == 6
    assert scores == [1, 2, 3, 4, 5, 6, 10]
    assert len(results) == 7
    assert results[-1]["risk"] == "High"
    assert len(deferred) == 5
