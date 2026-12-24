import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from apps.api import monitoring_scheduler as scheduler


NOW = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)


class DigestDeliveryTests(unittest.TestCase):
    def test_opted_in_delivery_uses_html_and_text(self):
        with patch.object(scheduler.monitoring_store, "email_transport_ready", return_value=True), \
             patch.object(scheduler.monitoring_store, "get_user_preferences", return_value={"email_alerts": True}), \
             patch.object(scheduler.monitoring_store, "claim_weekly_digest_email", return_value=True), \
             patch.object(scheduler.monitoring_store, "finish_weekly_digest_email") as finish, \
             patch.object(scheduler, "_weekly_digest_data", return_value=([], 2)), \
             patch("src.email_delivery.send_transactional_email") as send:
            self.assertTrue(scheduler._send_weekly_monitoring_digest("w", {"user_id": "u", "email": "a@example.com"}))
        self.assertIn("max-width:640px", send.call_args.kwargs["html_body"])
        self.assertIn("Weekly Supply & Lifecycle Digest", send.call_args.kwargs["text_body"])
        finish.assert_called_once_with("w", "u", delivered=True)

    def test_only_current_watched_revisions_and_enabled_categories(self):
        reports = [
            {"id": "old", "project_name": "Drone", "bom_name": "PDU", "revision": "A",
             "revision_created_at": "2026-12-01", "total_parts": 2},
            {"id": "new", "project_name": "Drone", "bom_name": "PDU", "revision": "B",
             "revision_created_at": "2026-12-10", "total_parts": 2},
            {"id": "off", "project_name": "Other", "bom_name": "Board", "revision": "A",
             "revision_created_at": "2026-12-10", "total_parts": 1},
        ]
        def entry(aid, kind="Risk Signal", **extra):
            return {"analysis_id": aid, "part_number": "ABC", "alert_type": kind,
                    "severity": "High", "created_at": "2026-12-23T12:00:00Z", **extra}
        alerts = [entry("old"), entry("new"), entry("new", "Lifecycle Signal", current_value="Obsolete"),
                  entry("new", "Stock Drop"), entry("off"), entry("new", active=False),
                  entry("new", created_at="2026-12-10T12:00:00Z")]
        with patch.object(scheduler.migration_tools, "list_reports", return_value=reports), \
             patch.object(scheduler.migration_tools, "get_report",
                          return_value={"parts": [{"MPN": "ABC", "Manufacturer": "Acme"}]}), \
             patch.object(scheduler.monitoring_store, "unwatched_analysis_ids", return_value={"off"}), \
             patch.object(scheduler.monitoring_store, "list_alerts", return_value=alerts):
            rows, count = scheduler._weekly_digest_data("workspace", NOW, {"availability": False})
        self.assertEqual(count, 1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["analysis_id"], "new")
        self.assertEqual(rows[0]["manufacturer"], "Acme")
        self.assertIn("Obsolete", rows[0]["badges"])
        self.assertNotIn("Availability", rows[0]["badges"])

    def test_delivery_releases_claim_after_render_failure(self):
        with patch.object(scheduler.monitoring_store, "email_transport_ready", return_value=True), \
             patch.object(scheduler.monitoring_store, "get_user_preferences", return_value={"email_alerts": True}), \
             patch.object(scheduler.monitoring_store, "claim_weekly_digest_email", return_value=True), \
             patch.object(scheduler.monitoring_store, "finish_weekly_digest_email") as finish, \
             patch.object(scheduler, "_weekly_digest_data", side_effect=RuntimeError("unavailable")), \
             patch("src.email_delivery.send_transactional_email") as send:
            self.assertFalse(scheduler._send_weekly_monitoring_digest("w", {"user_id": "u", "email": "a@example.com"}))
        send.assert_not_called()
        finish.assert_called_once_with("w", "u", delivered=False)

    def test_opt_out_never_sends(self):
        with patch.object(scheduler.monitoring_store, "email_transport_ready", return_value=True), \
             patch.object(scheduler.monitoring_store, "get_user_preferences", return_value={"email_alerts": False}), \
             patch.object(scheduler.monitoring_store, "claim_weekly_digest_email") as claim:
            self.assertFalse(scheduler._send_weekly_monitoring_digest("w", {"user_id": "u", "email": "a@example.com"}))
        claim.assert_not_called()


if __name__ == "__main__":
    unittest.main()
