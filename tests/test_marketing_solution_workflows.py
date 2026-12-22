import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "marketing-web"
ROLES = ("engineering", "supply-chain", "quality", "leadership")


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.current = []
        self.ids = []
        self.styles = []
        self.headings = []
        self.heading = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a":
            self.links.append(attrs.get("href", ""))
            if attrs.get("aria-current") == "page":
                self.current.append(attrs.get("href"))
        if "id" in attrs:
            self.ids.append(attrs["id"])
        if tag == "link" and attrs.get("rel") == "stylesheet":
            self.styles.append(attrs.get("href", ""))
        if tag == "h2":
            self.heading = True
            self.headings.append("")

    def handle_endtag(self, tag):
        if tag == "h2":
            self.heading = False

    def handle_data(self, data):
        if self.heading:
            self.headings[-1] += data


class SolutionWorkflowTests(unittest.TestCase):
    def test_role_pages_are_distinct_and_linked(self):
        workflows = set()
        records = set()
        for role in ROLES:
            with self.subTest(role=role):
                page = PageParser()
                html = (ROOT / "solutions" / role / "index.html").read_text()
                page.feed(html)
                self.assertEqual(page.current, [f"/solutions/{role}/"])
                self.assertEqual(len(page.ids), len(set(page.ids)))
                self.assertTrue(any(s.startswith("/role-workflows.css") for s in page.styles))
                for other in ROLES:
                    self.assertIn(f"/solutions/{other}/", page.links)
                for link in page.links:
                    if link.startswith("/") and link.endswith("/"):
                        self.assertTrue((ROOT / link.strip("/") / "index.html").exists(), link)
                self.assertGreaterEqual(len(page.headings), 4)
                workflows.add(page.headings[0].strip())
                records.add(page.headings[1].strip())
        self.assertEqual(len(workflows), len(ROLES))
        self.assertEqual(len(records), len(ROLES))


if __name__ == "__main__":
    unittest.main()
