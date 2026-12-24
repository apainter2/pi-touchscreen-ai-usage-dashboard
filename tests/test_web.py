import re
import unittest
from html.parser import HTMLParser
from pathlib import Path

import test_support  # noqa: F401  (adds src to the path)

WEB = Path(__file__).resolve().parents[1] / "src" / "ai_usage_dashboard" / "web"


class Tags(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.tags = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


class WebTests(unittest.TestCase):
    def read(self, name):
        return (WEB / name).read_text(encoding="utf-8")

    def pages(self):
        for path in sorted(WEB.glob("*.html")):
            yield path.name, Tags(path.read_text(encoding="utf-8")).tags

    def test_no_inline_script_or_style(self):
        for name, tags in self.pages():
            for tag, attrs in tags:
                with self.subTest(page=name, tag=tag):
                    self.assertNotEqual(tag, "style")
                    self.assertNotIn("style", attrs)
                    self.assertFalse([key for key in attrs if key.startswith("on")])
                    if tag == "script":
                        self.assertIn("src", attrs)
            self.assertNotRegex(self.read(name), r"<script[^>]*>\s*[^<\s]")

    def test_no_external_urls(self):
        for path in WEB.iterdir():
            if path.suffix in (".html", ".js", ".css"):
                with self.subTest(file=path.name):
                    text = path.read_text(encoding="utf-8")
                    self.assertNotRegex(text, r"https?:|data:|@import|[\"'(]//\w")

    def test_no_markup_injection_in_scripts(self):
        forbidden = r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\b|'style'"
        for path in WEB.glob("*.js"):
            with self.subTest(file=path.name):
                self.assertNotRegex(path.read_text(encoding="utf-8"), forbidden)

    def test_referenced_assets_exist(self):
        for name, tags in self.pages():
            for tag, attrs in tags:
                reference = attrs.get("src") or attrs.get("href")
                if not reference or reference.startswith("#") or reference in ("/", "/favicon.png"):
                    continue
                with self.subTest(page=name, reference=reference):
                    self.assertTrue((WEB / reference.lstrip("/")).is_file())

    def test_scripted_ids_exist(self):
        ids = {attrs.get("id") for _, attrs in Tags(self.read("index.html")).tags}
        used = set(re.findall(r"\$\('([\w-]+)'\)", self.read("app.js")))
        self.assertEqual(used - ids, set())

    def test_required_labels(self):
        page = self.read("index.html")
        for label in (
            "<title>AI Usage Dashboard</title>",
            "Codex · Account limits",
            "Claude Code · Account limits",
            "LiteLLM",
            "Tokens &amp; costs",
            "24 hours",
            "5 days",
            "Credits",
            "Saved resets",
            "Always on",
            'aria-label="About this data"',
            'aria-label="Enter fullscreen"',
        ):
            with self.subTest(label=label):
                self.assertIn(label, page)
        script = self.read("app.js")
        for label in ("Disconnected", "Awaiting update", "Unknown model", "Europe/London"):
            with self.subTest(label=label):
                self.assertIn(label, script)


if __name__ == "__main__":
    unittest.main()
