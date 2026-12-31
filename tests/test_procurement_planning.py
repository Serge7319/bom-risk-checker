import pytest

from apps.api.procurement_planning import _options, catalog_default_plans


def offer(supplier, price, lead, **extra):
    return {"supplier": supplier, "offered_mpn": "A", "offered_manufacturer": "Maker",
            "currency": "USD", "unit_price": price, "stock": 100, "stock_verified": True,
            "price_verified": True, "lead_time_weeks": lead, "lead_time_verified": True, **extra}


def test_default_plans_price_tiers_and_eligibility():
    parts = [
        {"mpn": "A", "manufacturer": "Maker", "quantity": 3, "lifecycle": "Active",
         "supplier_offers": [offer("DigiKey", 5, 8, pack_quantity=5,
                                  price_breaks=[{"quantity": 1, "unit_price": 5}, {"quantity": 5, "unit_price": 2}]),
                             offer("Mouser", 4, 1)]},
        {"mpn": "B", "manufacturer": "Maker", "quantity": 1, "lifecycle": "Obsolete",
         "supplier_offers": [offer("Mouser", 1, 1, offered_mpn="B")]},
    ]
    options = _options(parts[0])
    assert options[0]["purchaseQuantity"] == 5 and options[0]["extendedPrice"] == 10
    plans = catalog_default_plans(parts)
    assert plans["low-cost"][0]["supplier"] == "DigiKey"
    assert plans["fastest"][0]["supplier"] == "Mouser"
    assert all(plan[1] is None for plan in plans.values())


def test_no_unverified_or_ambiguous_default_plans():
    part = {"mpn": "A", "manufacturer": "Maker", "quantity": 1,
            "supplier_offers": [offer("DigiKey", 1, 1, stock_verified=False)]}
    assert catalog_default_plans([part])["low-cost"] == [None]
    assert catalog_default_plans([part, part]) is None
    part["supplier_offers"][0]["supplier"] = "Digi-Key"
    assert catalog_default_plans([part]) is None
