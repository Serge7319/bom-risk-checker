from apps.api.supply_diagnostics import supplier_stock_diagnostics


def test_diagnostics_preserve_exact_identity_and_missing_stock():
    rows = supplier_stock_diagnostics("ABC-123", "Texas Instruments", [
        {"source": "DigiKey", "provider_status": "available", "mpn": "ABC123",
         "manufacturer": "TI", "stock_total": 0},
        {"source": "Mouser", "provider_status": "available", "mpn": "ABC123",
         "manufacturer": "Other", "stock_total": 500},
        {"source": "Newark", "provider_status": "available", "mpn": "ABC123",
         "manufacturer": "TI", "stock_total": None},
    ], "2026-12-16T00:00:00Z")
    assert [r["reason"] for r in rows] == ["verified_stock", "manufacturer_mismatch", "null_stock_field"]
    assert all(r["retrieved_at"] == "2026-12-16T00:00:00Z" for r in rows)


def test_diagnostics_distinguish_provider_failures_and_no_result():
    rows = supplier_stock_diagnostics("ABC", "Maker", [
        {"source": "DigiKey", "provider_status": "error", "error_message": "HTTP 429"},
        {"source": "Mouser", "provider_status": "timeout"},
    ])
    assert [r["reason"] for r in rows] == ["rate_limited", "api_timeout", "no_provider_result"]


def test_wrong_mpn_and_missing_manufacturer_do_not_validate():
    rows = supplier_stock_diagnostics("ABC", "Maker", [
        {"source": "DigiKey", "provider_status": "available", "mpn": "ABCD", "manufacturer": "Maker", "stock_total": 10},
        {"source": "DigiKey", "provider_status": "available", "mpn": "ABC", "manufacturer": "Maker", "stock_total": 20},
        {"source": "Mouser", "provider_status": "available", "mpn": "ABC", "stock_total": 10},
        {"source": "element14", "provider_status": "not_found"},
    ])
    assert [r["reason"] for r in rows] == ["verified_stock", "manufacturer_unconfirmed", "no_exact_mpn_match"]
    assert supplier_stock_diagnostics("ABC", "Maker", [
        {"source": "DigiKey", "provider_status": "available", "mpn": "ABCD", "manufacturer": "Maker", "stock_total": 10},
    ])[0]["reason"] == "no_exact_mpn_match"
