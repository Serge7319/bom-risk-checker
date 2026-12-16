from apps.api.supply_evidence import apply_live_supply_evidence


def test_refresh_is_scoped_to_exact_part_and_manufacturer():
    parts = [
        {"mpn": "ABC-1", "manufacturer": "Maker", "supplier_offers": [
            {"distributor": "Mouser", "unit_price": 5},
            {"distributor": "Newark", "unit_price": 6},
        ]},
        {"mpn": "ABC-1", "manufacturer": "Other"},
    ]
    live = {"abc1::maker": {
        "manufacturer": "Maker", "stock_verified": True, "lifecycle_status": "Active",
        "offers": [{"supplier": "Mouser", "offered_mpn": "ABC-1", "stock_verified": True,
                    "stock": 100, "unit_price": 4, "price_breaks": [{"quantity": 10, "unit_price": 4}]}],
    }}
    apply_live_supply_evidence(parts, live)
    assert parts[0]["supplier_data_verified"] is True
    assert len(parts[0]["supplier_offers"]) == 2
    assert parts[0]["supplier_offers"][1]["price_breaks"][0]["quantity"] == 10
    assert "supplier_offers" not in parts[1]


def test_failed_or_mismatched_refresh_does_not_replace_saved_offers():
    original = [{"distributor": "DigiKey", "unit_price": 1}]
    parts = [{"mpn": "ABC", "manufacturer": "Maker", "supplier_offers": original.copy()}]
    apply_live_supply_evidence(parts, {"abc::maker": {
        "manufacturer": "Maker", "stock_verified": True,
        "offers": [{"supplier": "DigiKey", "offered_mpn": "ABCD", "stock_verified": True}],
    }})
    assert parts[0]["supplier_offers"] == original
