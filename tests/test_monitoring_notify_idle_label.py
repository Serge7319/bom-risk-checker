"""Monitoring idle Notify label and refresh/notify separation (source contract)."""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MONITORING_PAGE = ROOT / "apps" / "web" / "src" / "app" / "monitoring" / "page.tsx"


class MonitoringNotifyIdleLabelTests(unittest.TestCase):
    def test_idle_unpersisted_alerts_show_notify_not_notifying(self):
        source = MONITORING_PAGE.read_text(encoding="utf-8")
        # The command center uses a persisted alert ID when sending.
        self.assertIn("selectedChange.alert_id && notifying === selectedChange.alert_id", source)
        self.assertIn('disabled={!selectedChange.alert_id || Boolean(notifying)}', source)
        self.assertIn('"Notifying…"', source)
        self.assertIn('"Notify"', source)

    def test_refresh_note_and_notify_are_explicit_and_separated(self):
        source = MONITORING_PAGE.read_text(encoding="utf-8")
        self.assertIn("Email was not sent — use Notify for delivery.", source)
        self.assertIn("Explicit email action — not run by Refresh", source)
        self.assertIn("refreshLiveMonitoring(", source)
        self.assertIn("notifyMonitoringAlert(", source)
        refresh = source.split("async function refresh(", 1)[1].split("if (!session)", 1)[0]
        self.assertNotIn("notifyMonitoringAlert(", refresh)


if __name__ == "__main__":
    unittest.main()
