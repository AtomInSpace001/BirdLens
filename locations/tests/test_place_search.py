"""Place search: turn what someone searched for into US coordinates, with a database cache."""
from datetime import timedelta
from unittest import mock

import requests
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.testing import fake_response
from locations.models import GeocodeCache
from locations.services.geocoder import NOMINATIM_URL

NOMINATIM_MATCHES = [
    {"lat": "38.9351", "lon": "-74.9060", "addresstype": "city", "display_name": "Cape May, Cape May County, New Jersey, United States"},
    {"lat": "39.0826", "lon": "-74.8238", "display_name": "Cape May Court House, New Jersey, United States"},
]


class PlaceSearchTests(TestCase):
    url = reverse("locations:geocode")

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = mock.patch("core.lookups.requests.get")
        self.get = patcher.start()
        self.addCleanup(patcher.stop)
        self.respond(NOMINATIM_MATCHES)

    def respond(self, payload):
        self.get.return_value = fake_response(payload)

    def search(self, q):
        return self.client.get(self.url, {"q": q})

    def test_requires_a_query(self):
        for params in ({}, {"q": "   "}):
            response = self.client.get(self.url, params)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json(), {"error": "Missing query parameter 'q'"})
        self.get.assert_not_called()

    def test_only_accepts_get(self):
        self.assertEqual(self.client.post(self.url, {"q": "Cape May"}).status_code, 405)

    def test_returns_matches_as_numbers(self):
        response = self.search("Cape May")
        self.assertEqual(response.status_code, 200)
        results = response.json()["results"]
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]["lat"], 38.9351)
        self.assertEqual(results[0]["lon"], -74.906)
        self.assertEqual(results[0]["display_name"], NOMINATIM_MATCHES[0]["display_name"])
        self.assertEqual([r["kind"] for r in results], ["city", ""])

    def test_a_town_and_its_state_need_no_outside_look_up(self):
        place, = self.search("Duvall, WA").json()["results"]
        self.assertEqual((place["display_name"], place["kind"]), ("Duvall, Washington", "city"))
        self.get.assert_not_called()

    def test_asks_nominatim_for_us_places_and_identifies_itself(self):
        self.search("Cape May")
        args, kwargs = self.get.call_args
        self.assertEqual(args, (NOMINATIM_URL,))
        self.assertEqual(kwargs["params"]["q"], "Cape May")
        self.assertEqual(kwargs["params"]["countrycodes"], "us")
        self.assertEqual(kwargs["params"]["limit"], 5)
        # Nominatim's usage policy requires an identifying User-Agent
        self.assertTrue(kwargs["headers"]["User-Agent"].startswith("BirdLens/"))
        self.assertNotIn("@", kwargs["headers"]["User-Agent"])

    def test_best_match_is_cached(self):
        self.search("Cape May")
        cached = GeocodeCache.objects.get()
        self.assertEqual(cached.query_normalized, "cape may")
        self.assertEqual((cached.lat, cached.lon), (38.9351, -74.906))

    def test_repeat_search_uses_the_cache(self):
        self.search("Cape May")
        response = self.search("  CAPE   may ")
        self.assertEqual(self.get.call_count, 1)
        results = response.json()["results"]
        self.assertEqual([r["display_name"] for r in results], [NOMINATIM_MATCHES[0]["display_name"]])
        self.assertEqual(results[0]["kind"], "city")

    def test_an_address_nobody_has_searched_for_in_90_days_is_forgotten(self):
        self.search("Cape May")
        GeocodeCache.objects.update(last_used_at=timezone.now() - timedelta(days=89))
        self.search("Higbee Beach")
        self.assertEqual(GeocodeCache.objects.count(), 2)
        GeocodeCache.objects.filter(query_normalized="cape may").update(last_used_at=timezone.now() - timedelta(days=91))
        self.search("Reeds Beach")
        self.assertFalse(GeocodeCache.objects.filter(query_normalized="cape may").exists())

    def test_no_match_is_not_found(self):
        self.respond([])
        response = self.search("Atlantis")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"error": "No location found"})
        self.assertFalse(GeocodeCache.objects.exists())
        self.search("atlantis ")
        self.assertEqual(self.get.call_count, 1)   # remembered for a day

    def test_an_unreachable_search_says_so_and_is_not_remembered(self):
        self.get.side_effect = requests.ConnectionError("Nominatim unreachable")
        self.assertEqual(self.search("Cape May").status_code, 503)
        self.assertFalse(GeocodeCache.objects.exists())
        self.get.side_effect = None
        self.assertEqual(self.search("Cape May").status_code, 200)
