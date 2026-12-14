"""Text from outside (a page's address, eBird, iNaturalist) never reaches a page as HTML."""
import re

from django.conf import settings
from django.test import SimpleTestCase

# Leaflet shows a tooltip's or pop-up's text as HTML
MAP_TEXT = re.compile(r"\.bind(?:Tooltip|Popup)\(\s*(.{0,160})", re.DOTALL)
# These are built from LeBird's own words and numbers, or escape their parts as they're put together
BUILT_SAFELY = ("squareWords(q)", "function()", "path.flyway", "popup,", "'<div class=\"hs-pop-name\">' + s.n")


class MapTextTests(SimpleTestCase):
    def test_every_map_tooltip_and_popup_escapes_its_text(self):
        found = 0
        for path in (settings.BASE_DIR / "templates").rglob("*.html"):
            for text in MAP_TEXT.findall(path.read_text(encoding="utf-8")):
                found += 1
                with self.subTest(f"{path.name}: {text[:60]}"):
                    self.assertTrue(re.match(r"""(?:["'][^"']*["']\s*\+\s*)?(?:LeBird\.)?esc\(""", text)
                                    or text.startswith(BUILT_SAFELY))
        self.assertGreater(found, 5)


class PhotoCreditTests(SimpleTestCase):
    """Nearly every photo is shown under a Creative Commons licence, which asks for the photographer's name."""

    def test_wherever_a_birds_photo_is_shown_its_credit_is_too(self):
        found = 0
        for path in (settings.BASE_DIR / "templates").rglob("*.html"):
            page = path.read_text(encoding="utf-8")
            for bird in set(re.findall(r"""src\s*=["'{ +(esc]*(\w+)\.photo(?:_url)?\b""", page)) - {"item"}:
                found += 1
                with self.subTest(f"{path.name}: {bird}"):
                    self.assertIn(f"{bird}.photo_credit", page)
        self.assertGreater(found, 4)
