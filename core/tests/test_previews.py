"""The description search engines show, and the card a link to LeBird gets in a message."""
import re
from pathlib import Path
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.staticfiles import finders
from django.test import TestCase
from django.urls import reverse

from birds.tests.helpers import StubbedSourcesMixin


class PreviewTests(StubbedSourcesMixin, TestCase):
    def card(self, url, data=None):
        html = self.client.get(url, data).content.decode()
        found = dict(re.findall(r'<meta (?:name|property)="([\w:]+)" content="([^"]*)">', html))
        return found, html

    def test_the_card_says_what_the_page_is(self):
        card, _ = self.card(reverse("birds:learn"))
        self.assertEqual((card["og:site_name"], card["og:title"]), ("LeBird", "Learn"))
        self.assertIn("guides to finding birds", card["description"])
        self.assertEqual(card["og:description"], card["description"])
        self.assertEqual(card["twitter:card"], "summary_large_image")

    def test_the_picture_is_a_full_address_to_a_real_file(self):
        card, _ = self.card(reverse("birds:home"))
        picture = urlsplit(card["og:image"])
        self.assertEqual((picture.scheme, picture.netloc), ("http", "testserver"))
        data = Path(finders.find(picture.path.removeprefix(settings.STATIC_URL))).read_bytes()
        size = tuple(int.from_bytes(data[at:at + 4]) for at in (16, 20))   # a PNG says its size there
        self.assertEqual(size, (int(card["og:image:width"]), int(card["og:image:height"])))

    def test_a_place_with_quotes_in_its_name_is_escaped_once(self):
        search = {"lat": "47.742", "lon": "-121.985", "target_date": "2026-12-30", "display_name": 'O\'Hare "x"><b>'}
        card, html = self.card(reverse("birds:results"), search)
        self.assertEqual(card["og:title"], "Birds near O&#x27;Hare &quot;x&quot;&gt;&lt;b&gt;")
        self.assertIn(search["target_date"][-2:], card["description"])
        self.assertNotIn('"x"><b>', html)

    def test_every_page_has_one(self):
        for name in ("home", "bird_index", "map", "migration", "learn"):
            card, _ = self.card(reverse(f"birds:{name}"))
            self.assertTrue(20 < len(card["description"]) < 200, name)
            self.assertNotIn(" on , ", card["description"])
