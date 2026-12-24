import unittest
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlparse

from apps.api.monitoring_digest import render_digest, summarize_alerts


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.hrefs.extend(value for key, value in attrs if key == "href")


def alert(**overrides):
    return {
        "project_name": "Drone_02", "bom_name": "Controller", "revision": "B",
        "part_number": "MPU-6050", "analysis_id": "a1", "severity": "High",
        "alert_type": "Risk Signal", "created_at": "2026-12-23T12:00:00Z",
        **overrides,
    }


class DigestTests(unittest.TestCase):
    def test_deduplicates_project_and_part_and_merges_badges(self):
        rows = summarize_alerts([
            alert(alert_message="High risk: verbose internal reason"),
            alert(part_number="mpu-6050", alert_type="Lifecycle Signal",
                  current_value="Obsolete", evidence_source="live-authorized-supplier"),
            alert(project_name="SPY-8", severity="Medium", alert_type="Price Increase"),
        ])
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["severity"], "High Risk")
        self.assertIn("Obsolete", rows[0]["badges"])
        self.assertEqual(rows[0]["summary"], "Lifecycle recorded as Obsolete in live authorized supplier evidence.")
        self.assertEqual(rows[1]["project_name"], "SPY-8")

    def test_summaries_use_evidence_and_never_dump_system_messages(self):
        cases = [
            (alert(alert_type="Lifecycle Signal", current_value="Obsolete",
                   alert_message="Lifecycle value is recorded but lacks verified provenance"),
             "Lifecycle recorded as Obsolete in the saved analysis."),
            (alert(alert_message="Authorized supplier lifecycle records conflict; verify"),
             "Lifecycle records conflict — verify manufacturer status."),
            (alert(alert_type="Lead Time Spike", previous_value="26", current_value="52",
                   alert_message="Supplier lead time increased"),
             "Lead time increased to 52 weeks."),
            (alert(alert_message="High risk: Verified manufacturer lead time is at least 52 weeks"),
             "Verified manufacturer lead time is 52 weeks or longer."),
        ]
        for item, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(summarize_alerts([item])[0]["summary"], expected)

    def test_html_escapes_data_and_encodes_monitoring_links(self):
        rows = summarize_alerts([alert(project_name='<script>bad</script>',
                                       part_number='A&B / 1', manufacturer='A < B')])
        html, plain = render_digest(rows, 3, now=datetime(2026, 12, 24, tzinfo=timezone.utc))
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("A &lt; B", html)
        self.assertIn("max-width:640px", html)
        self.assertIn("Weekly Digest · Dec 24, 2026", html)
        self.assertIn("Review All 1 Alerts", html)
        links = Links()
        links.feed(html)
        inspect = next(url for url in links.hrefs if "mpn=" in url)
        self.assertEqual(urlparse(inspect).path, "/monitoring")
        self.assertEqual(parse_qs(urlparse(inspect).query), {"mpn": ["A&B / 1"], "analysis_id": ["a1"]})
        self.assertIn(inspect, plain)

    def test_limit_counts_and_empty_state(self):
        rows = summarize_alerts([alert(part_number=f"P{i}", severity="Medium") for i in range(10)])
        html, plain = render_digest(rows, 2)
        self.assertEqual(html.count("Inspect →"), 8)
        self.assertIn("Review All 10 Alerts", html)
        self.assertIn("2 more alerts", plain)
        self.assertIn("10 Medium Signals", plain)
        empty, text = render_digest([], 0)
        self.assertIn("No new active monitoring alerts", empty)
        self.assertIn("Review All 0 Alerts", text)


if __name__ == "__main__":
    unittest.main()
