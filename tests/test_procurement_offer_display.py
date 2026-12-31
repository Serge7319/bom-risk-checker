"""Browser/source contract: each supplier offer shows listing URL + retrieval time."""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROCUREMENT_PAGE = ROOT / "apps" / "web" / "src" / "components" / "ProcurementWorkspace.tsx"


class ProcurementOfferDisplayTests(unittest.TestCase):
    def test_offer_rows_render_listing_url_and_retrieved_at(self):
        source = PROCUREMENT_PAGE.read_text(encoding="utf-8")
        # Offers are grouped by listing before rendering price breaks.
        self.assertIn("offerGroups.entries()", source)
        self.assertIn("offer.product_url", source)
        self.assertIn("Supplier listing", source)
        self.assertIn("offer.retrieved_at", source)
        self.assertIn("Retrieved:", source)
        # Only render clickable listing links for absolute http(s) URLs.
        self.assertIn('row.sourceUrl.startsWith("https://")', source)
        self.assertIn('row.sourceUrl.startsWith("http://")', source)


if __name__ == "__main__":
    unittest.main()
