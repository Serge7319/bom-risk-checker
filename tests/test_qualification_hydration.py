"""Regression coverage for identity-scoped alternate evidence hydration."""
from datetime import datetime, timedelta, timezone
import unittest

from apps.api.supply_refresh import hydrate_candidates
from src.alternate_candidate_evidence import normalize_candidate_evidence


class QualificationHydrationTests(unittest.TestCase):
    def setUp(self):
        self.offer = {
            "source": "DigiKey", "manufacturer_part_number": "ALT123",
            "manufacturer": "Maker", "retrieval_status": "ok",
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "stock_total": 500, "lifecycle_status": "Active", "lead_time_weeks": 6,
            "unit_price": 0.12, "unit_price_currency": "USD",
            "compliance_evidence": {"rohs": {
                "reported_value": "RoHS compliant", "source": "DigiKey",
                "evidence_class": "live-authorized-supplier",
                "manufacturer": "Maker", "mpn": "ALT123",
            }},
        }

    def candidate(self, offer=None):
        raw = {"Alternative Part": "ALT123", "Manufacturer": "Maker",
               "discovery_supplier_evidence": self.offer if offer is None else offer}
        return normalize_candidate_evidence([raw], original_mpn="ORIGINAL")

    def test_discovery_snapshot_preserves_provenance_without_mutating_provider(self):
        from src.alternative_engine import _discovery_supplier_evidence

        self.offer["compliance_evidence"]["rohs"]["retrieved_at"] = ""
        evidence = _discovery_supplier_evidence(self.offer)
        self.assertEqual(evidence["compliance_evidence"]["rohs"]["retrieved_at"],
                         self.offer["retrieved_at"])
        self.assertEqual(self.offer["compliance_evidence"]["rohs"]["retrieved_at"], "")
        self.assertEqual(evidence["lead_time_weeks"], 6)

    def test_discovery_evidence_survives_normalization_and_failed_exact_lookup(self):
        def timeout(*args, **kwargs):
            raise TimeoutError()
        hydrated, _ = hydrate_candidates(self.candidate(), timeout, 100)
        result = hydrated[0]
        self.assertEqual(result["stock"], 500)
        self.assertEqual(result["lifecycle_status"], "Active")
        self.assertEqual(result["lead_time_weeks"], 6)
        self.assertEqual(result["rohs_status"], "Supplier reports RoHS compliant")
        self.assertEqual(result["rohs_evidence_class"], "live-authorized-supplier")
        self.assertEqual(result["qualification_lookup_error"], "api_timeout")
        self.assertFalse(result.get("drop_in_verified", False))

    def test_stale_mismatched_and_untrusted_discovery_are_not_used(self):
        for changes in (
            {"retrieved_at": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()},
            {"manufacturer_part_number": "OTHER"},
            {"manufacturer": "Other Maker"},
            {"source": "Unknown"},
            {"retrieval_status": "error"},
        ):
            with self.subTest(changes=changes):
                hydrated, _ = hydrate_candidates(self.candidate({**self.offer, **changes}),
                    lambda *a, **k: {"all_supplier_results": []}, 100)
                self.assertIsNone(hydrated[0]["stock"])
                self.assertEqual(hydrated[0]["lifecycle_status"], "Unknown")

    def test_conflicts_are_preserved_and_stock_is_not_counted_twice(self):
        exact = {**self.offer, "provider_status": "ok", "stock_total": 300,
                 "lifecycle_status": "Obsolete",
                 "compliance_evidence": {"rohs": {
                     "reported_value": "Not compliant", "source": "DigiKey"}}}
        hydrated, _ = hydrate_candidates(self.candidate(),
            lambda *a, **k: {"all_supplier_results": [exact]}, 100)
        self.assertEqual(hydrated[0]["stock"], 300)
        self.assertTrue(hydrated[0]["lifecycle_conflict"])
        self.assertTrue(hydrated[0]["compliance_evidence"]["rohs"]["conflict"])

    def test_older_duplicate_cannot_inflate_lead_coverage(self):
        exact = {**self.offer, "provider_status": "ok", "stock_total": 30, "lead_time_weeks": None}
        hydrated, _ = hydrate_candidates(self.candidate(),
            lambda *a, **k: {"all_supplier_results": [exact]}, 100)
        self.assertEqual(hydrated[0]["stock"], 30)
        self.assertIsNone(hydrated[0]["lead_time_weeks"])

    def test_missing_lead_is_not_invented_or_covered_by_duplicate_stock(self):
        no_lead = {**self.offer, "lead_time_weeks": None}
        exact = {**self.offer, "provider_status": "ok", "stock_total": 30}
        hydrated, _ = hydrate_candidates(self.candidate(no_lead),
            lambda *a, **k: {"all_supplier_results": [exact]}, 100)
        self.assertEqual(hydrated[0]["stock"], 30)
        self.assertIsNone(hydrated[0]["lead_time_weeks"])


if __name__ == "__main__":
    unittest.main()
