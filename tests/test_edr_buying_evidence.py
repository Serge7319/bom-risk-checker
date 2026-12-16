from apps.api.edr_buying_evidence import refresh_approved_evidence


def test_only_approved_exact_identity_candidates_are_refreshed():
    checks = ["manufacturer_datasheet_reviewed", "package_pinout_verified", "electrical_limits_verified"]
    record = {"id": "edr", "decision": "approve_alternate", "reviewer": "Engineer",
              "part_b": "ALT", "manufacturer_b": "Maker", "validation_checks": checks}
    calls = []

    def lookup(mpn, maker):
        calls.append((mpn, maker))
        return {"manufacturer_part_number": mpn, "manufacturer": maker, "supplier_data_verified": True}

    result = refresh_approved_evidence([record, {**record, "id": "rejected", "decision": "reject_alternate"}],
                                       lookup, lambda part: part)
    assert calls == [("ALT", "Maker")]
    assert result["edr"]["ALT"]["supplier_data_verified"]
    assert not refresh_approved_evidence([record], lambda *_: {
        "manufacturer_part_number": "OTHER", "manufacturer": "Maker", "supplier_data_verified": True
    }, lambda part: part)


def test_multi_candidate_manufacturers_and_conflicts():
    record = {"id": "edr", "decision": "approve_alternate", "reviewer": "Engineer",
              "decision_candidate_scope": "all_selected", "decision_candidate_mpns": ["A", "B"],
              "validation_checks": ["manufacturer_datasheet_reviewed", "package_pinout_verified", "electrical_limits_verified"],
              "comparison_snapshot": {"candidate_snapshots": [
                  {"part_b": "A", "manufacturer_b": "Maker A"}, {"part_b": "B", "manufacturer_b": "Maker B"}]}}
    def lookup(mpn, maker):
        return {"manufacturer_part_number": mpn, "manufacturer": maker, "supplier_data_verified": True,
                "lifecycle_conflict": mpn == "B"}
    result = refresh_approved_evidence([record], lookup, lambda part: part)
    assert set(result["edr"]) == {"A"}
