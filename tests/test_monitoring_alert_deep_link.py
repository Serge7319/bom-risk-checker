"""Monitoring alert emails return users to the exact alert after sign-in."""
from __future__ import annotations

import html
import re
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from apps.api.monitoring_store import _render_monitoring_alert_email

ROOT = Path(__file__).resolve().parents[1]
ROUTES = (ROOT / "apps" / "web" / "src" / "lib" / "routes.ts").read_text(encoding="utf-8")
SESSION = (ROOT / "apps" / "web" / "src" / "lib" / "session.ts").read_text(encoding="utf-8")
LOGIN = (ROOT / "apps" / "web" / "src" / "app" / "login" / "page.tsx").read_text(encoding="utf-8")
MONITORING = (ROOT / "apps" / "web" / "src" / "app" / "monitoring" / "page.tsx").read_text(encoding="utf-8")


class MonitoringAlertDeepLinkTests(unittest.TestCase):
    def test_email_cta_contains_the_specific_analysis_part_and_alert(self):
        _subject, html_body, text_body = _render_monitoring_alert_email(
            {
                "id": "alert-42",
                "analysis_id": "analysis/42",
                "part_number": "TPS5430DDAR",
                "alert_type": "Lead Time Spike",
                "alert_message": "Lead time increased.",
            }
        )

        match = re.search(r'<a href="([^"]+)"[^>]*>Review in Cadivor</a>', html_body)
        self.assertIsNotNone(match)
        link = urlparse(html.unescape(match.group(1)))
        self.assertEqual(link.netloc, "app.cadivor.com")
        self.assertEqual(link.path, "/monitoring")
        self.assertEqual(
            parse_qs(link.query),
            {
                "analysis_id": ["analysis/42"],
                "part_number": ["TPS5430DDAR"],
                "alert_id": ["alert-42"],
            },
        )
        self.assertIn(html.unescape(match.group(1)), text_body)

    def test_login_gate_saves_and_restores_a_safe_internal_destination(self):
        self.assertIn("candidate.startsWith(\"//\")", ROUTES)
        self.assertIn("target.origin !== \"https://cadivor.invalid\"", ROUTES)
        self.assertIn('pathname === "/login"', ROUTES)
        self.assertIn('safeInternalReturnTo(search.get("next"))', LOGIN)
        self.assertIn("loginHrefForCurrentRoute()", SESSION)
        self.assertIn("window.location.pathname", SESSION)
        self.assertIn("next: returnTo", SESSION)
        self.assertIn(": nextHref", LOGIN)

    def test_monitoring_page_opens_and_highlights_the_requested_active_alert(self):
        self.assertIn('searchParams.get("alert_id")', MONITORING)
        self.assertIn('id="monitoring-alerts"', MONITORING)
        self.assertIn("monitoring-alert-${alertId}", MONITORING)
        self.assertIn("isRequestedAlert", MONITORING)
        self.assertIn("scrollIntoView({ block: \"center\"", MONITORING)
        self.assertIn("This alert is no longer active in this analysis.", MONITORING)


if __name__ == "__main__":
    unittest.main()
