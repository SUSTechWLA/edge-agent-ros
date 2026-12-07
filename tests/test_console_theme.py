"""Static contract for the console light/dark theme (SDD-081).

The theme is one stylesheet of semantic tokens plus a small switcher, so the
contract is checked on the files themselves: both palettes must expose the same
token names, no page stylesheet may re-declare a token against itself or against a
missing value, and every console page must load the switcher before paint and the
theme after its own stylesheets. The generated token audit is run as well so a
hand edit that reintroduces a raw colour is caught here rather than in a browser.
"""
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "console" / "web"
PAGES = ("index.html", "campus-mission.html", "exploration-mission.html", "field-review.html",
         "review-compare.html", "calibration-studio.html")
TOKEN = re.compile(r"(--[a-z0-9-]+)\s*:\s*([^;]+);")


def block(css, selector):
    start = css.index(selector) + len(selector)
    return css[start:css.index("}", start)]


def tokens(css, selector):
    return dict(TOKEN.findall(block(css, selector)))


class ConsoleThemeContract(unittest.TestCase):
    def test_both_palettes_define_the_same_tokens(self):
        css = (WEB / "theme.css").read_text(encoding="utf-8")
        light = tokens(css, ":root{")
        dark = tokens(css, ':root[data-theme="dark"]{')
        self.assertIn("--bg", light)
        self.assertEqual(sorted(light), sorted(dark))
        for name in ("--on-brand", "--on-accent", "--stage-text", "--stage-border"):
            self.assertIn(name, light)
        self.assertEqual(light["--stage-text"], dark["--stage-text"])
        self.assertEqual(light["--stage-border"], dark["--stage-border"])

    def test_palettes_declare_their_colour_scheme(self):
        css = (WEB / "theme.css").read_text(encoding="utf-8")
        self.assertIn("color-scheme:light", block(css, ":root{"))
        self.assertIn("color-scheme:dark", block(css, ':root[data-theme="dark"]{'))

    def test_no_stylesheet_redeclares_a_token_against_itself(self):
        for path in sorted(WEB.glob("*.css")):
            css = path.read_text(encoding="utf-8")
            self.assertNotIn("var(None)", css, path.name)
            for name, value in TOKEN.findall(css):
                self.assertNotEqual(value.strip(), f"var({name})", f"{path.name}: {name}")

    def test_every_page_loads_the_switcher_before_paint(self):
        for page in PAGES:
            html = (WEB / page).read_text(encoding="utf-8")
            self.assertNotIn('name="color-scheme"', html, page)
            self.assertRegex(html, r"<script src=\"[^\"]*theme\.js(\?v=[0-9.]+)?\"></script>", page)
            self.assertLess(html.index("theme.js"), html.index("</head>"), page)
            self.assertLess(html.index("theme.css"), html.index("</head>"), page)
            head = html[:html.index("</head>")]
            stylesheets = re.findall(r"<link rel=\"stylesheet\" href=\"([^\"]+)\"", head)
            self.assertTrue(stylesheets, page)
            self.assertTrue(stylesheets[-1].split("?")[0].endswith("theme.css"), page)

    def test_generated_token_audit_is_consistent(self):
        result = subprocess.run([sys.executable, "-E", "-s", str(ROOT / "scripts" / "console_theme_tokens.py"),
                                 "check"], capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("consistent", result.stdout)


if __name__ == "__main__":
    unittest.main()
