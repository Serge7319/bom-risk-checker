import unittest

from apps.api.carried_avl import carried_avl_records


class CarriedAvlTests(unittest.TestCase):
    def setUp(self):
        self.report = {
            "id": "revision-b", "revision": "B", "used_decision_ids": ["edr-1"],
            "parts": [{"MPN": "RK73B1JTTD103J", "Manufacturer": "KOA"}],
        }
        self.record = {
            "id": "edr-1", "analysis_id": "revision-a", "part_a": "ERJ-3GEYJ103V",
            "part_b": "RK73B1JTTD103J", "decision": "approve_alternate",
            "decision_candidate_scope": "all_selected",
            "decision_candidate_mpns": ["RK73B1JTTD103J", "RMCF0603JT10K0"],
            "reviewer": "Engineer",
            "validation_checks": ["manufacturer_datasheet_reviewed", "package_pinout_verified", "electrical_limits_verified"],
            "comparison_snapshot": {"candidate_snapshots": [
                {"part_b": "RK73B1JTTD103J", "manufacturer_b": "KOA"},
                {"part_b": "RMCF0603JT10K0", "manufacturer_b": "Stackpole"},
            ]},
        }

    def test_preserves_only_other_approved_candidate_with_provenance(self):
        result = carried_avl_records(self.report, {"revision-a"}, [self.record])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["part_a"], "RK73B1JTTD103J")
        self.assertEqual(result[0]["part_b"], "RMCF0603JT10K0")
        self.assertEqual(result[0]["source_decision_id"], "edr-1")
        self.assertTrue(result[0]["carried_avl_backup"])
        self.assertEqual(self.record["part_a"], "ERJ-3GEYJ103V")

    def test_requires_linked_ancestor_and_manual_approval(self):
        for ancestors, record in [
            ({"other"}, self.record),
            ({"revision-a"}, {**self.record, "decision": "reject_alternate"}),
            ({"revision-a"}, {**self.record, "validation_checks": []}),
            ({"revision-a"}, {**self.record, "decision_candidate_scope": "primary"}),
        ]:
            self.assertEqual(carried_avl_records(self.report, ancestors, [record]), [])
        self.assertEqual(carried_avl_records({**self.report, "used_decision_ids": []}, {"revision-a"}, [self.record]), [])

    def test_ambiguous_or_mismatched_primary_is_not_carried(self):
        for parts in [
            [{"MPN": "RK73B1JTTD103J", "Manufacturer": "Wrong"}],
            [{"MPN": "RK73B1JTTD103J"}, {"MPN": "RMCF0603JT10K0"}],
            [{"MPN": "ERJ-3GEYJ103V"}, {"MPN": "RK73B1JTTD103J"}],
        ]:
            self.assertEqual(carried_avl_records({**self.report, "parts": parts}, {"revision-a"}, [self.record]), [])

    def test_either_candidate_can_be_primary(self):
        report = {**self.report, "parts": [{"MPN": "RMCF0603JT10K0", "Manufacturer": "Stackpole"}]}
        result = carried_avl_records(report, {"revision-a"}, [self.record])
        self.assertEqual(result[0]["part_b"], "RK73B1JTTD103J")

    def test_newer_disposition_blocks_carry(self):
        approval = {**self.record, "created_at": "2026-12-01T00:00:00Z"}
        rejection = {**approval, "id": "edr-2", "decision": "reject_alternate",
                     "created_at": "2026-12-02T00:00:00Z"}
        self.assertEqual(carried_avl_records(self.report, {"revision-a"}, [approval, rejection]), [])


if __name__ == "__main__":
    unittest.main()

class ApprovedAlternateMetadataTests(unittest.TestCase):
    def test_revision_metadata_keeps_signed_backup_and_provenance(self):
        from apps.api.carried_avl import approved_alternates_metadata
        fixture = CarriedAvlTests()
        fixture.setUp()
        result = approved_alternates_metadata(fixture.report, {"revision-a"}, [fixture.record])
        self.assertEqual(result, [{
            "primary_mpn": "RK73B1JTTD103J", "alternate_mpn": "RMCF0603JT10K0",
            "manufacturer": "Stackpole", "source_analysis_id": "revision-a",
            "source_decision_id": "edr-1", "status": "approved",
        }])
        self.assertEqual(approved_alternates_metadata(fixture.report, {"other"}, [fixture.record]), [])
