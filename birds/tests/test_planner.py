"""Planner (home page): pick a place, a radius and a day, then go to results."""
import re
from datetime import date

from django.contrib.staticfiles import finders
from django.test import RequestFactory, SimpleTestCase
from django.urls import reverse

from birds.views import DEFAULT_RADIUS, RADIUS_OPTIONS, _place_from, _radius_from, _target_date_from

from .helpers import assert_inline_scripts_parse


class PlannerPageTests(SimpleTestCase):
    def setUp(self):
        self.response = self.client.get(reverse("birds:home"))
        self.html = self.response.content.decode()

    def test_renders_the_planner_form(self):
        self.assertEqual(self.response.status_code, 200)
        self.assertTemplateUsed(self.response, "home.html")
        for element_id in ("plan-form", "search-input", "suggestions", "find-btn",
                           "target-date", "use-location", "location-status"):
            self.assertIn(f'id="{element_id}"', self.html)

    def test_radius_chips_match_the_radii_the_results_page_accepts(self):
        chips = [int(r) for r in re.findall(r'class="chip radius-btn[^"]*" data-radius="(\d+)"', self.html)]
        self.assertEqual(chips, RADIUS_OPTIONS)

    def test_default_radius_chip_is_selected(self):
        selected = re.findall(r'data-radius="(\d+)" aria-pressed="true"', self.html)
        self.assertEqual(selected, [str(DEFAULT_RADIUS)])

    def test_recent_places_start_hidden(self):
        self.assertRegex(self.html, r'<section class="recent" id="recent-searches" hidden>')

    def test_nav_marks_the_planner_as_current(self):
        self.assertIn('aria-current="page">Plan a shoot<', self.html)
        self.assertNotIn('aria-current="page">Hotspot map<', self.html)

    def test_skip_link_targets_main_content(self):
        self.assertIn('href="#main"', self.html)
        self.assertIn('id="main"', self.html)

    def test_stylesheet_is_linked_and_exists(self):
        self.assertIn("/static/css/birdlens.css", self.html)
        self.assertIsNotNone(finders.find("css/birdlens.css"))

    def test_script_calls_the_place_search_endpoint(self):
        self.assertIn(f'var GEOCODE_URL = "{reverse("locations:geocode")}"', self.html)
        self.assertIn("Places.lookUp(q)", self.html)

    def test_typing_asks_only_lebirds_own_list(self):
        # OpenStreetMap's place search bans apps that ask it as people type
        self.assertIn(f'var SUGGEST_URL = "{reverse("locations:suggest")}"', self.html)
        self.assertIn("ask(SUGGEST_URL, q)", self.html)
        self.assertEqual(self.html.count("ask(GEOCODE_URL, q)"), 1)   # lookUp, for a search someone pressed

    def test_script_sends_every_parameter_the_results_page_reads(self):
        self.assertIn(f'"{reverse("birds:results")}?lat="', self.html)
        for param in ("&lon=", "&display_name=", "&radius=", "&target_date="):
            self.assertIn(f'"{param}"', self.html)

    def test_page_scripts_parse(self):
        assert_inline_scripts_parse(self, self.html)

    def test_place_search_is_shared_with_the_map(self):
        self.assertTemplateUsed(self.response, "partials/place_search.html")
        self.assertIn('Places.attach({\n        input: input,\n        list: document.getElementById("suggestions")',
                      self.html)

    def test_searches_are_remembered_with_their_radius_and_day(self):
        self.assertIn("Places.record({name: name, lat: lat, lon: lon, radius: selectedRadius, date: dateInput.value})",
                      self.html)
        self.assertIn("var history = Places.recent(5);", self.html)

    def test_a_place_sent_here_is_filled_in_with_its_day(self):
        # "Plan a shoot here" (LeBird.plannerUrl) sends these
        for param in ("place", "lat", "lon", "radius", "target_date"):
            self.assertIn(f'sent.get("{param}")', self.html)
        self.assertIn('placeSearch.fill({name: sent.get("place"), lat: sentLat, lon: sentLon});', self.html)

    def test_only_find_birds_searches(self):
        # A suggestion, a recent place or "Use my location" fills the box, so the
        # radius and the day can still be changed
        submit = self.html.split('form.addEventListener("submit"', 1)[1].split("// Use my location", 1)[0]
        self.assertIn("var known = placeSearch.chosen();", submit)
        self.assertEqual(submit.count("goToResults("), 2)
        self.assertEqual(self.html.count("goToResults("), 3)   # those two, and the function itself


def asking(**params):
    return RequestFactory().get("/results/", params)


class PlannerInputParsingTests(SimpleTestCase):
    def test_known_radius_is_kept(self):
        for r in RADIUS_OPTIONS:
            self.assertEqual(_radius_from(asking(radius=r)), r)

    def test_unknown_or_bad_radius_falls_back_to_default(self):
        for raw in ("7", "", "ten", "-5"):
            self.assertEqual(_radius_from(asking(radius=raw)), DEFAULT_RADIUS)
        self.assertEqual(_radius_from(asking()), DEFAULT_RADIUS)

    def test_a_place_needs_real_coordinates(self):
        self.assertEqual(_place_from(asking(lat="38.9", lon="-74.9")), (38.9, -74.9))
        for lat, lon in (("", ""), ("38.9", ""), ("x", "y"), ("91", "0"), ("0", "-181"), ("nan", "0")):
            self.assertIsNone(_place_from(asking(lat=lat, lon=lon)), (lat, lon))
        self.assertIsNone(_place_from(asking(lat="38.9")))

    def test_iso_date_is_parsed(self):
        self.assertEqual(_target_date_from(asking(target_date="2026-05-12")), date(2026, 5, 12))

    def test_bad_date_falls_back_to_today(self):
        for raw in ("", "12/06/2026", "2026-13-01"):
            self.assertEqual(_target_date_from(asking(target_date=raw)), date.today())
        self.assertEqual(_target_date_from(asking()), date.today())
