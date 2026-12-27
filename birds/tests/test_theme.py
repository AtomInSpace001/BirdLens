"""The Twilight look: fonts BirdLens serves itself, colour tokens that exist, and text that stays readable."""
import re
from pathlib import Path

from django.conf import settings
from django.contrib.staticfiles import finders
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

TEMPLATES = Path(settings.BASE_DIR) / "templates"


def stylesheet():
    return Path(finders.find("css/birdlens.css")).read_text(encoding="utf-8")


def root_tokens():
    """The custom properties set in the stylesheet's :root block, as {"--name": "value"}."""
    root = re.search(r":root\s*\{(.*?)\}", stylesheet(), re.S).group(1)
    root = re.sub(r"/\*.*?\*/", "", root, flags=re.S)
    return {name: value.strip() for name, value in re.findall(r"(--[a-z0-9-]+)\s*:\s*([^;]+);", root)}


def contrast(a, b):
    """WCAG contrast ratio between two #rrggbb colours."""
    def luminance(hex_colour):
        channels = [int(hex_colour.lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


class FontTests(TestCase):
    def test_pages_load_fonts_from_birdlens(self):
        html = self.client.get(reverse("birds:home")).content.decode()
        self.assertNotIn("fonts.googleapis.com", html)
        self.assertNotIn("fonts.gstatic.com", html)
        preloads = re.findall(r'<link rel="preload" href="([^"]+)" as="font"', html)
        self.assertTrue(preloads)
        for href in preloads:
            self.assertTrue(href.startswith("/static/fonts/"), href)
            self.assertIsNotNone(finders.find(href.removeprefix("/static/")), f"{href} is missing")

    def test_every_font_the_stylesheet_names_exists(self):
        css_folder = Path(finders.find("css/birdlens.css")).parent
        fonts = re.findall(r'url\("([^"]+\.woff2)"\)', stylesheet())
        self.assertGreaterEqual(len(fonts), 6)
        for url in fonts:
            self.assertTrue((css_folder / url).resolve().is_file(), f"{url} is missing")

    def test_each_font_ships_with_its_licence(self):
        fonts = Path(finders.find("fonts/inter/OFL.txt")).parents[1]
        for folder in fonts.iterdir():
            with self.subTest(folder.name):
                licence = folder / "OFL.txt"
                self.assertTrue(licence.is_file())
                self.assertIn("SIL OPEN FONT LICENSE", licence.read_text(encoding="utf-8").upper())


class FoldTests(SimpleTestCase):
    def test_a_fold_changes_only_its_own_label(self):
        # An open fold once made the closed ones inside it say "Show less"
        rules = re.findall(r"[^{},]*\.more-birds[^{},]*\.when-(?:open|closed)", stylesheet())
        self.assertEqual(len(rules), 3)
        for rule in rules:
            self.assertRegex(rule, r"\.more-birds(\[open\])? > summary \.when-")


class ColourTokenTests(SimpleTestCase):
    def test_every_token_a_page_uses_is_defined(self):
        sources = {"birdlens.css": stylesheet()}
        for path in TEMPLATES.rglob("*.html"):
            sources[path.relative_to(TEMPLATES).as_posix()] = path.read_text(encoding="utf-8")
        defined = set()
        for text in sources.values():
            defined |= set(re.findall(r"(--[a-z0-9-]+)\s*:", text))
        for name, text in sources.items():
            used = set(re.findall(r"var\((--[a-z0-9-]+)", text))
            used |= set(re.findall(r'token\("(--[a-z0-9-]+)"\)', text))  # colours read by page scripts
            with self.subTest(name):
                self.assertFalse(used - defined, f"{name} uses tokens nothing defines")

    def test_the_stylesheet_has_no_broken_comments_or_blocks(self):
        css = re.sub(r"/\*.*?\*/", "", stylesheet(), flags=re.S)
        self.assertNotIn("*/", css)
        depth = 0
        for char in css:
            depth += {"{": 1, "}": -1}.get(char, 0)
            self.assertGreaterEqual(depth, 0)
        self.assertEqual(depth, 0)

    def test_text_colours_are_readable_where_they_are_used(self):
        t = root_tokens()
        text_on = {  # WCAG AA for body text: 4.5:1
            "--ink": ["--bg", "--surface", "--surface-2", "--selected"],
            "--ink-2": ["--bg", "--surface", "--surface-2"],
            # Night: the Found and Want to see marks on bird photos
            "--accent": ["--bg", "--surface", "--surface-2", "--night"],
            "--moss": ["--bg", "--surface", "--surface-2", "--selected", "--night"],
            "--coral": ["--bg", "--surface"],  # never as text on tiles: 4.1:1 there
            # Spectrograms' labels
            "--on-paper": ["--paper"],
            "--on-paper-2": ["--paper"],
        }
        for fg, backgrounds in text_on.items():
            for bg in backgrounds:
                with self.subTest(f"{fg} on {bg}"):
                    self.assertGreaterEqual(contrast(t[fg], t[bg]), 4.5)
        for bg in ("--accent", "--accent-hover"):
            with self.subTest(f"--on-accent on {bg}"):
                self.assertGreaterEqual(contrast(t["--on-accent"], t[bg]), 4.5)
        # Text-field outlines and blue-hour marks are shapes, which need 3:1.
        for fg, bg in (("--field-line", "--bg"), ("--field-line", "--surface"), ("--blue-light", "--surface")):
            with self.subTest(f"{fg} on {bg}"):
                self.assertGreaterEqual(contrast(t[fg], t[bg]), 3)
