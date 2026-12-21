"""Regression checks for public security copy and upload notices."""
from html.parser import HTMLParser
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]

class TrustParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.sections = self.cards = self.security_links = 0
        self.in_trust = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "section" and "trust-home" in attrs.get("class", "").split():
            self.sections += 1
            self.in_trust = True
        if self.in_trust and tag == "article":
            self.cards += 1
        if self.in_trust and tag == "a" and attrs.get("href") == "/security/":
            self.security_links += 1

    def handle_endtag(self, tag):
        if tag == "section":
            self.in_trust = False

class SecurityReassuranceTests(unittest.TestCase):
    def test_home_has_four_cards_and_security_link(self):
        parser = TrustParser()
        parser.feed((ROOT / "marketing-web/index.html").read_text())
        self.assertEqual((parser.sections, parser.cards, parser.security_links), (1, 4, 1))

    def test_security_and_privacy_describe_retention_and_ai(self):
        security = (ROOT / "marketing-web/security/index.html").read_text()
        privacy = (ROOT / "marketing-web/privacy/index.html").read_text()
        self.assertIn('class="trust-flow"', security)
        self.assertIn("AI DATA PRIVACY", security)
        self.assertIn("unless the organization opts in", security)
        self.assertIn("after 30 days", security)
        self.assertIn("scheduled to run daily", privacy)
        self.assertNotIn("must be enabled in the production database", security)

    def test_upload_notices_distinguish_public_and_workspace(self):
        app = ROOT / "apps/web/src/app"
        workspace = (app / "bom-analyzer/page.tsx").read_text()
        public = (app / "public-bom-audit/page.tsx").read_text()
        self.assertIn('data-testid="workspace-upload-privacy"', workspace)
        self.assertIn('data-testid="public-upload-privacy"', public)
        self.assertIn("after 30 days", public)

if __name__ == "__main__":
    unittest.main()
