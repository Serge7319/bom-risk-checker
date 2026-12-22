"""Check shared marketing navigation and link styling across published pages."""
from html.parser import HTMLParser
from pathlib import Path
import re
import unittest
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1] / "marketing-web"


class FooterLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_footer = False
        self.links = []
        self.styles = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "footer":
            self.in_footer = True
        if tag == "a" and self.in_footer:
            self.links.append(attrs.get("href", ""))
        if tag == "link" and attrs.get("rel") == "stylesheet":
            self.styles.append(attrs.get("href", ""))

    def handle_endtag(self, tag):
        if tag == "footer":
            self.in_footer = False


class MarketingConsistencyTests(unittest.TestCase):
    def test_published_pages_share_footer_and_styles(self):
        sitemap = (ROOT / "sitemap.xml").read_text()
        urls = re.findall(r"<loc>https://www\.cadivor\.com(.*?)</loc>", sitemap)
        self.assertTrue(urls)
        homepage = (ROOT / "index.html").read_text()
        shared_footer = re.search(r"<footer\b[\s\S]*?</footer>", homepage).group()
        for url in urls:
            path = ROOT / ("index.html" if url == "/" else
                           url.lstrip("/") + "index.html" if url.endswith("/") else
                           url.lstrip("/") + ".html")
            with self.subTest(url=url):
                html = path.read_text()
                footers = re.findall(r"<footer\b[\s\S]*?</footer>", html)
                self.assertEqual(footers, [shared_footer])
                parser = FooterLinks()
                parser.feed(html)
                self.assertTrue(any(s.startswith("/site-consistency.css") for s in parser.styles))

    def test_footer_links_resolve(self):
        parser = FooterLinks()
        parser.feed((ROOT / "index.html").read_text())
        self.assertTrue(parser.links)
        for href in parser.links:
            with self.subTest(href=href):
                url = urlsplit(href)
                self.assertFalse(url.netloc)
                path = ROOT / url.path.lstrip("/")
                if url.path.endswith("/"):
                    path /= "index.html"
                elif not path.is_file():
                    path = path.with_suffix(".html")
                self.assertTrue(path.is_file(), str(path))

    def test_local_page_links_resolve(self):
        class PageLinks(HTMLParser):
            def __init__(self):
                super().__init__()
                self.links = []

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == "a" and attrs.get("href"):
                    self.links.append(attrs["href"])

        for page in ROOT.rglob("*.html"):
            parser = PageLinks()
            parser.feed(page.read_text())
            for href in parser.links:
                url = urlsplit(href)
                if url.scheme or url.netloc or not url.path:
                    continue
                target = (ROOT / unquote(url.path).lstrip("/")
                          if url.path.startswith("/") else page.parent / unquote(url.path))
                if target.is_dir():
                    target /= "index.html"
                elif not target.is_file() and target.with_suffix(".html").is_file():
                    target = target.with_suffix(".html")
                with self.subTest(page=page.relative_to(ROOT), href=href):
                    self.assertTrue(target.is_file(), str(target))

    def test_links_keep_keyboard_focus_without_underlines(self):
        css = (ROOT / "site-consistency.css").read_text()
        self.assertIn("text-decoration: none !important", css)
        self.assertIn("a:focus-visible", css)
        self.assertIn("outline:", css)


if __name__ == "__main__":
    unittest.main()
