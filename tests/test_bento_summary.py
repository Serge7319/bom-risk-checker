import json
import os
import unittest
from copy import deepcopy
from datetime import datetime, timezone
from urllib.parse import urlparse

from apps.api.bento_summary import build_bento_summary, summary_is_current


class BentoSummaryTests(unittest.TestCase):
    def test_report_cards_use_only_current_assessments(self):
        from unittest.mock import patch
        from apps.api.report_cards import list_report_cards
        from apps.api.bento_summary import VERSION

        class Store:
            def list_reports(self, **kwargs):
                self.options = kwargs
                return [
                    {"id": "current", "_report_assessment": {"health_score": 42},
                     "_summary_state": {"version": VERSION, "valid_until": None}},
                    {"id": "old", "health_score": 99, "_report_assessment": {"health_score": 99},
                     "_summary_state": {"version": VERSION - 1}},
                ]

        store = Store()
        with patch("apps.api.report_cards._schedule") as schedule:
            rows = list_report_cards(store, "workspace")
        self.assertEqual(store.options, {"workspace_id": "workspace", "include_assessment": True})
        self.assertEqual(rows[0]["health_score"], 42)
        self.assertIsNone(rows[1]["health_score"])
        self.assertTrue(rows[1]["assessment_pending"])
        self.assertNotIn("_summary_state", rows[0])
        schedule.assert_called_once_with(store, "workspace", ["old"])

    def test_compact_metrics_and_unknowns(self):
        report = {
            "id": "report", "total_parts": 300, "high_risk_count": 100,
            "parts": [
                {"MPN": f"P{i}", "Risk Level": "High" if i % 3 == 0 else "Needs verification",
                 "Lifecycle": "Obsolete" if i % 3 == 0 else "Unknown",
                 "RoHS Status": "Compliant", "REACH Status": "Unknown",
                 "Unit Price": 2, "Quantity": 3, "Stock": 0, "Lead Time Weeks": 12,
                 "evidence": {"evidence_class": "live-authorized-supplier"},
                 "raw_payload": "x" * 2000}
                for i in range(300)
            ],
        }
        original = deepcopy(report)
        result = build_bento_summary(report)
        summary = result["bento_summary"]
        self.assertEqual(report, original)
        self.assertEqual(result["parts"], [])
        self.assertEqual(summary["lifecycle"], {"active": 0, "nrnd": 0, "obsolete": 100, "unknown": 200})
        self.assertEqual(summary["compliance"]["RoHS"]["pass_count"], 300)
        self.assertEqual(summary["compliance"]["REACH"]["unknown"], 300)
        self.assertEqual(summary["cost"]["total"], 1800)
        self.assertEqual(summary["stock"]["zeroStock"], 300)
        self.assertEqual(len(summary["top_risk_parts"]), 4)
        self.assertLess(len(json.dumps(result).encode()), 15000)
        self.assertNotIn("raw_payload", json.dumps(result))

    def test_missing_evidence_never_counts_as_verified_price(self):
        result = build_bento_summary({"parts": [
            {"MPN": "A", "Unit Price": 10, "Quantity": 1, "Lifecycle": "Unknown"},
        ]})["bento_summary"]
        self.assertFalse(result["cost"]["complete"])
        self.assertEqual(result["cost"]["priced"], 0)
        self.assertEqual(result["lifecycle"]["unknown"], 1)

    def test_summary_expires_with_commercial_evidence(self):
        summary = build_bento_summary({"parts": [{"evidence": {"fields": {
            "price": {"current": True, "retrieved_at": "2026-12-31T00:00:00Z",
                      "freshness_limit_seconds": 86400},
        }}}]})
        self.assertTrue(summary_is_current(summary, now=datetime(2026, 12, 31, 12, tzinfo=timezone.utc)))
        self.assertFalse(summary_is_current(summary, now=datetime(2027, 1, 2, tzinfo=timezone.utc)))


@unittest.skipUnless(os.environ.get("CADIVOR_TEST_BENTO_POSTGRES_URL"), "local PostgreSQL not configured")
class BentoPostgresTests(unittest.TestCase):
    def test_save_decision_invalidation_and_workspace_isolation(self):
        from apps.api.postgres_store import PostgresWorkspaceStore, close_workspace_pools
        url = os.environ["CADIVOR_TEST_BENTO_POSTGRES_URL"]
        parsed = urlparse(url)
        if parsed.hostname != "127.0.0.1" or parsed.path not in {"/bento_second", "/cadivor_test"}:
            self.fail("This test requires a dedicated local test database")
        store = PostgresWorkspaceStore(url)
        try:
            report = store.upsert_analysis_report(
                {"id": "bento-test", "filename": "test.csv", "total_parts": 1,
                 "parts": [{"MPN": "ABC", "Manufacturer": "Test"}]},
                workspace_id="bento-workspace", project_name="Project", bom_name="BOM",
            )
            self.assertEqual(report["id"], "bento-test")
            first = store.get_bento_summary("bento-test", workspace_id="bento-workspace")
            self.assertEqual(first["bento_summary"]["row_count"], 1)
            cards = store.list_reports(workspace_id="bento-workspace", include_assessment=True)
            card = next(row for row in cards if row["id"] == "bento-test")
            self.assertEqual(card["_report_assessment"]["total_parts"], 1)
            self.assertEqual(store.list_reports(workspace_id="other-workspace", include_assessment=True), [])
            self.assertIsNone(store.get_bento_summary("bento-test", workspace_id="other-workspace"))
            with store.read_session():
                with store._connect() as first_conn, store._connect() as second_conn:
                    self.assertIs(first_conn, second_conn)
                self.assertEqual(store.list_cost_decisions(workspace_id="bento-workspace", analysis_id="bento-test"), [])
                self.assertEqual(store.list_supply_scenarios(workspace_id="bento-workspace", analysis_id="bento-test"), [])
            store.create_decision_record(
                {"analysis_id": "bento-test", "part_a": "ABC", "decision": "approve_alternate", "part_b": "XYZ"},
                workspace_id="bento-workspace",
            )
            updated = store.get_bento_summary("bento-test", workspace_id="bento-workspace")
            self.assertEqual(updated["low_risk_count"], 1)
            with store._connect() as conn:
                conn.execute("UPDATE migration_reports SET payload=payload || '{\"filename\": \"new.csv\"}'::jsonb "
                             "WHERE id=%s AND workspace_id=%s", ("bento-test", "bento-workspace"))
                self.assertIsNone(conn.execute(
                    "SELECT bento_summary FROM migration_analyses WHERE id=%s", ("bento-test",)
                ).fetchone()["bento_summary"])
            self.assertEqual(store.get_bento_summary("bento-test", workspace_id="bento-workspace")["filename"], "new.csv")
        finally:
            close_workspace_pools()


if __name__ == "__main__":
    unittest.main()
