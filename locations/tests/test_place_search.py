"""Place search: turn typed text into US coordinates, with a database cache."""
from unittest import mock

import requests
from django.test import TestCase
from django.urls import reverse

from locations.models import GeocodeCache
from locations.services.geocoder import NOMINATIM_URL

NOMINATIM_MATCHES = [
    {"lat": "38.9351", "lon": "-74.9060", "display_name": "Cape May, Cape May County, New Jersey, United States"},
    {"lat": "39.0826", "lon": "-74.8238", "display_name": "Cape May Court House, New Jersey, United States"},
]


class PlaceSearchTests(TestCase):
    url = reverse("locations:geocode")

    def setUp(self):
        patcher = mock.patch("locations.services.geocoder.requests.get")
        self.get = patcher.start()
        self.addCleanup(patcher.stop)
        self.respond(NOMINATIM_MATCHES)

    def respond(self, payload):
        response = mock.Mock()
        response.json.return_value = payload
        response.raise_for_status.return_value = None
        self.get.return_value = response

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

    def test_no_match_is_not_found(self):
        self.respond([])
        response = self.search("Atlantis")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"error": "No location found"})
        self.assertFalse(GeocodeCache.objects.exists())

    def test_network_error_is_not_found_and_not_cached(self):
        self.get.side_effect = requests.ConnectionError("Nominatim unreachable")
        self.assertEqual(self.search("Cape May").status_code, 404)
        self.assertFalse(GeocodeCache.objects.exists())
