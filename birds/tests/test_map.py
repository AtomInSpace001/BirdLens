"""Hotspot map: the page, the eBird hotspot proxy and the month-by-month species counts."""
import re
from datetime import date
from pathlib import Path
from unittest import mock

import requests
from django.contrib.staticfiles import finders
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from birds.views import EBIRD_HOTSPOT_URL
from sightings.services.inaturalist import INAT_SPECIES_COUNTS_URL

from .helpers import assert_inline_scripts_parse


def fake_response(payload=None, error=None):
    response = mock.Mock()
    response.json.return_value = payload
    response.raise_for_status.side_effect = error
    return response


class MapPageTests(SimpleTestCase):
    def setUp(self):
        self.response = self.client.get(reverse("birds:map"))
        self.html = self.response.content.decode()

    def test_renders_the_map_and_its_controls(self):
        self.assertEqual(self.response.status_code, 200)
        self.assertTemplateUsed(self.response, "map.html")
        for element_id in ("map", "map-address", "sugg-list", "type-filter", "search-btn",
                           "locate-btn", "map-status", "month-slider", "season-panel"):
            self.assertIn(f'id="{element_id}"', self.html)

    def test_one_radius_chip_is_selected(self):
        self.assertEqual(len(re.findall(r'class="chip rad-btn is-selected"', self.html)), 1)

    def test_nav_marks_the_map_as_current(self):
        self.assertIn('aria-current="page">Hotspot map<', self.html)

    def test_map_libraries_are_loaded(self):
        for lib in ("leaflet-1.9.4/leaflet.js", "maplibre-gl-5.24.1/", "leaflet.markercluster-1.5.3/"):
            self.assertIn(lib, self.html)

    def test_a_month_that_fails_to_load_offers_to_try_again(self):
        self.assertIn("Couldn't load the birds for", self.html)
        self.assertIn('id="seasonal-retry"', self.html)

    def test_script_calls_the_map_endpoints(self):
        self.assertIn(reverse("birds:hotspots_api"), self.html)
        self.assertIn(reverse("birds:seasonal_api"), self.html)
        self.assertIn(reverse("locations:geocode"), self.html)

    def test_page_scripts_parse(self):
        assert_inline_scripts_parse(self, self.html)

    def test_hotspots_link_to_a_two_mile_search_for_today(self):
        # planUrl() builds the results link for a hotspot popup
        plan = re.search(r"function planUrl\(lat, lon, name\) \{(.*?)\n\}", self.html, re.S).group(1)
        self.assertIn(f'"{reverse("birds:results")}?"', plan)
        self.assertIn("radius: 2", plan)
        self.assertIn("target_date: todayIso()", plan)
        self.assertIn('<a class="hs-pop-name" href="\' + escapeHtml(planUrl(h.lat, h.lng, h.locName))', self.html)

    def test_popups_link_to_the_hotspot_on_google_maps(self):
        html = self.client.get(reverse("birds:map")).content.decode()
        self.assertIn('"https://www.google.com/maps/search/?api=1&query=" + encodeURIComponent(lat + "," + lon)', html)
        self.assertIn("escapeHtml(googleMapsUrl(h.lat, h.lng))", html)

    def test_plan_a_shoot_here_fills_in_the_planner(self):
        # So the day and radius can be picked there before searching
        planner = re.search(r"function plannerUrl\(lat, lon, name\) \{(.*?)\n\}", self.html, re.S).group(1)
        self.assertIn(f'"{reverse("birds:home")}?"', planner)
        self.assertIn("place: name, lat: lat, lon: lon, radius: 2", planner)
        self.assertIn('<a class="hs-pop-link" href="\' + escapeHtml(plannerUrl(h.lat, h.lng, h.locName)) + \'">'
                      "Plan a shoot here</a>", self.html)

    def test_place_search_is_shared_with_the_planner(self):
        self.assertTemplateUsed(self.response, "partials/place_search.html")
        self.assertIn('list: document.getElementById("sugg-list")', self.html)
        self.assertIn("Places.record({name: name, lat: lat, lon: lon});", self.html)

    def test_only_search_moves_the_map(self):
        # Picking a place fills the box, so the radius can still be changed
        search = self.html.split('searchBtn.addEventListener("click"', 1)[1].split("locateBtn.addEventListener", 1)[0]
        self.assertIn("var known = placeSearch.chosen();", search)
        self.assertEqual(search.count("doSearch("), 2)
        self.assertEqual(self.html.count("doSearch("), 3)   # those two, and the function itself

    def test_recent_places_start_hidden(self):
        self.assertIn('<div class="map-recent" id="map-recent" hidden>', self.html)

    def test_birds_link_to_their_pages(self):
        self.assertIn(f'var SPECIES_URL = "{reverse("birds:species_detail", args=["SCI"])}";', self.html)
        self.assertIn("speciesUrl(b.scientific_name)", self.html)


class MapLibrariesTests(SimpleTestCase):
    """The map libraries are served by BirdLens itself, so the maps don't
    depend on a public package site being up."""

    def assets(self, html):
        return re.findall(r'<(?:script|link)[^>]+(?:src|href)="([^"]+\.(?:js|css))"', html)

    def test_both_map_pages_load_their_libraries_from_birdlens(self):
        pages = {
            "hotspot map": reverse("birds:map"),
            "migration map": reverse("birds:species_migration", args=["Buteo platypterus"]),
        }
        for name, url in pages.items():
            with self.subTest(name), mock.patch("birds.views.get_taxonomy", return_value={}):
                assets = self.assets(self.client.get(url).content.decode())
                libraries = [a for a in assets if "/vendor/" in a]
                self.assertGreaterEqual(len(libraries), 4, assets)
                for asset in assets:
                    self.assertTrue(asset.startswith("/static/"), f"{name} loads {asset} from another site")
                    self.assertIsNotNone(finders.find(asset.removeprefix("/static/")), f"{asset} is missing")

    def test_each_library_ships_with_its_licence(self):
        vendor = Path(finders.find("vendor/leaflet-1.9.4/leaflet.js")).parents[1]
        for folder in vendor.iterdir():
            self.assertTrue(any("LICEN" in f.name.upper() for f in folder.iterdir()), folder.name)


@override_settings(EBIRD_API_KEY="test-key")
class HotspotApiTests(SimpleTestCase):
    url = reverse("birds:hotspots_api")
    hotspots = [
        {"locId": "L123", "locName": "Cape May Point State Park", "lat": 38.93, "lng": -74.96,
         "numSpeciesAllTime": 412},
    ]

    def test_requires_coordinates(self):
        response = self.client.get(self.url, {"lat": "38.9"})
        self.assertEqual(response.status_code, 400)

    @mock.patch("birds.views.requests.get")
    def test_proxies_ebird_with_the_server_side_key(self, get):
        get.return_value = fake_response(self.hotspots)
        response = self.client.get(self.url, {"lat": "38.93", "lon": "-74.9", "dist": "10"})
        self.assertEqual(response.json(), {"hotspots": self.hotspots})
        args, kwargs = get.call_args
        self.assertEqual(args, (EBIRD_HOTSPOT_URL,))
        self.assertEqual(kwargs["headers"], {"X-eBirdApiToken": "test-key"})
        self.assertEqual(kwargs["params"], {"lat": "38.93", "lng": "-74.9", "dist": "10", "fmt": "json"})

    @mock.patch("birds.views.requests.get")
    def test_default_distance_is_25(self, get):
        get.return_value = fake_response([])
        self.client.get(self.url, {"lat": "38.93", "lon": "-74.9"})
        self.assertEqual(get.call_args.kwargs["params"]["dist"], "25")

    @mock.patch("birds.views.requests.get")
    def test_upstream_error_returns_no_hotspots(self, get):
        get.return_value = fake_response(error=requests.HTTPError("403 Forbidden"))
        response = self.client.get(self.url, {"lat": "38.93", "lon": "-74.9"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["hotspots"], [])
        self.assertIn("403", response.json()["error"])

    def test_key_is_never_sent_to_the_browser(self):
        self.assertNotIn("test-key", self.client.get(reverse("birds:map")).content.decode())


class SeasonalCountsApiTests(SimpleTestCase):
    url = reverse("birds:seasonal_api")
    results = [
        {"count": 310, "taxon": {"name": "Haliaeetus leucocephalus", "preferred_common_name": "Bald Eagle"}},
        {"count": 95, "taxon": {"name": "Calidris alba", "preferred_common_name": "Sanderling"}},
        {"count": 4, "taxon": {"name": "Empidonax sp."}},
    ]

    def setUp(self):
        # Answers are cached per place and month; don't wait between tries
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = mock.patch("birds.views.SEASONAL_RETRY_WAIT", 0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_rejects_missing_or_bad_parameters(self):
        for params in ({}, {"lat": "38.9"}, {"lat": "38.9", "lon": "-74.9", "month": "May"}):
            self.assertEqual(self.client.get(self.url, params).status_code, 400)

    @mock.patch("birds.views.requests.get")
    def test_returns_species_for_the_month_with_categories(self, get):
        get.return_value = fake_response({"results": self.results})
        data = self.client.get(self.url, {"lat": "38.9", "lon": "-74.9", "dist": "10", "month": "5"}).json()
        self.assertEqual(data["month"], 5)
        self.assertEqual(data["species"], [
            {"name": "Bald Eagle", "scientific_name": "Haliaeetus leucocephalus", "count": 310, "category": "raptor"},
            {"name": "Sanderling", "scientific_name": "Calidris alba", "count": 95, "category": "shorebird"},
            {"name": "Empidonax sp.", "scientific_name": "Empidonax sp.", "count": 4, "category": "other"},
        ])

    @mock.patch("birds.views.requests.get")
    def test_asks_inaturalist_for_birds_in_that_month(self, get):
        get.return_value = fake_response({"results": []})
        self.client.get(self.url, {"lat": "38.9", "lon": "-74.9", "dist": "10", "month": "5"})
        args, kwargs = get.call_args
        self.assertEqual(args, (INAT_SPECIES_COUNTS_URL,))
        params = kwargs["params"]
        self.assertEqual((params["month"], params["radius"], params["iconic_taxa"]), ("5", 10, "Aves"))
        self.assertEqual(params["d2"], date.today().isoformat())

    @mock.patch("birds.views.requests.get")
    def test_defaults_to_this_month(self, get):
        get.return_value = fake_response({"results": []})
        data = self.client.get(self.url, {"lat": "38.9", "lon": "-74.9"}).json()
        self.assertEqual(data["month"], date.today().month)

    @mock.patch("birds.views.requests.get")
    def test_upstream_error_is_an_error_not_an_empty_month(self, get):
        # So the map offers to try again instead of showing "0 species"
        get.side_effect = requests.ConnectionError("iNaturalist unreachable")
        with self.assertLogs("birds.views", "WARNING"):
            response = self.client.get(self.url, {"lat": "38.9", "lon": "-74.9", "month": "12"})
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json(), {"error": "Couldn't reach iNaturalist", "month": 12, "species": []})
        self.assertEqual(get.call_count, 2)   # tried twice

    @mock.patch("birds.views.requests.get")
    def test_a_second_try_can_succeed(self, get):
        get.side_effect = [fake_response(error=requests.HTTPError("429 Too Many Requests")),
                           fake_response({"results": self.results})]
        with self.assertLogs("birds.views", "WARNING"):
            response = self.client.get(self.url, {"lat": "38.9", "lon": "-74.9", "month": "12"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["species"]), 3)

    @mock.patch("birds.views.requests.get")
    def test_answers_are_reused_but_failures_are_not(self, get):
        params = {"lat": "38.9", "lon": "-74.9", "dist": "16", "month": "12"}
        get.side_effect = requests.ConnectionError("down")
        with self.assertLogs("birds.views", "WARNING"):
            self.client.get(self.url, params)
        get.side_effect = None
        get.return_value = fake_response({"results": self.results})
        first = self.client.get(self.url, params).json()
        self.assertEqual(self.client.get(self.url, params).json(), first)
        self.assertEqual(get.call_count, 3)   # two failed tries, then one answer reused
