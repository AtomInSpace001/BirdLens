"""The Migration page: which birds are on the move across the lower 48 each
week (loaded from migration_moving_view), and a search for a bird's map."""
import json
import re
from datetime import date
from html import unescape
from unittest import mock

from django.test import TestCase
from django.urls import reverse

from sightings.services.migration import against_season

from .helpers import StubbedSourcesMixin, assert_inline_scripts_parse

URL = reverse("birds:migration")
DATA_URL = reverse("birds:migration_moving")
THIS_WEEK = min(date.today().isocalendar().week, 52)
SHARES = {
    "Northern Cardinal": 0.35, "Sandhill Crane": 0.02, "Willet": 0.018, "Broad-winged Hawk": 0.008,
    "Snowy Owl": 0.001, "Great Horned Owl": 0.013, "Barred Owl": 0.012, "Crane Hawk": 0.000001,
}


def path(season, flyway, direction, miles, start, end):
    """A path shaped like get_all_paths' (and get_migration's)."""
    return {"flyway": flyway, "season": season, "direction": direction, "miles": miles,
            "against_season": against_season(season, direction),
            "points": [[-75.0, 35.0, start], [-75.0, 37.0, (start + end) // 2], [-75.0, 40.0, end]],
            "summary": f"{flyway} flyway: its reports shift about {miles} miles {direction}."}


# Every bird's paths, by its name in the data
ALL_PATHS = {
    "Broad-winged Hawk": [path("spring", "Atlantic", "north", 900, 14, 20),
                          path("fall", "Atlantic", "south", 1000, 36, 42)],
    "Willet": [path("spring", "Atlantic", "north", 300, 12, 18)],
    "Snowy Owl": [path("fall", "Central", "south", 400, 40, 48)],
    "Northern Cardinal": [],
}


def page_data(response):
    html = response.content.decode()
    start = html.index('<script id="migration-data" type="application/json">') + len(
        '<script id="migration-data" type="application/json">')
    return json.loads(html[start:html.index("</script>", start)])


def map_hits(response):
    return [(unescape(name), unescape(href)) for href, name in
            re.findall(r'<a class="map-find-hit" href="([^"]+)">([^<]+)</a>', response.content.decode())]


class MigrationPageTests(StubbedSourcesMixin, TestCase):
    national_shares = SHARES
    all_paths = ALL_PATHS

    def test_starts_at_this_week_and_loads_the_birds_after(self):
        response = self.client.get(URL)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'<a href="{URL}" aria-current="page">Migration</a>', html=True)
        data = page_data(response)
        self.assertEqual((data["week"], data["thisWeek"]), (THIS_WEEK, THIS_WEEK))
        self.assertEqual(data["dataUrl"], DATA_URL)
        self.assertEqual(data["year"], date.today().year)
        self.assertEqual((data["group"], data["where"]), ("", ""))
        self.assertEqual(data["groups"][0], ["raptor", "Raptors"])
        self.assertEqual(data["regions"]["Atlantic"], "the East")
        self.assertEqual(data["nouns"]["raptor"], ["raptor", "raptors"])
        # The page itself doesn't wait for every bird's paths
        self.mocks["get_all_paths"].assert_not_called()
        assert_inline_scripts_parse(self, response.content.decode())

    def test_the_week_group_and_region_in_the_address_are_kept(self):
        data = page_data(self.client.get(URL, {"week": "17", "group": "raptor", "where": "Atlantic"}))
        self.assertEqual((data["week"], data["group"], data["where"]), (17, "raptor", "Atlantic"))

    def test_odd_values_are_ignored(self):
        data = page_data(self.client.get(URL, {"week": "60", "group": "dragons", "where": "Moon"}))
        self.assertEqual((data["week"], data["group"], data["where"]), (THIS_WEEK, "", ""))

    def test_the_search_finds_maps_that_open_at_the_week(self):
        response = self.client.get(URL, {"q": "crane", "week": "17"})
        hits = map_hits(response)
        crane = reverse("birds:species_migration", args=["Antigone canadensis"])
        self.assertEqual(hits, [("Sandhill Crane", f"{crane}?week=17")])   # Crane Hawk is a stray: no map
        self.assertContains(response, "Migration maps for birds that match “crane”:")

    def test_a_misspelt_search_shows_the_closest_spelling(self):
        response = self.client.get(URL, {"q": "crain"})
        self.assertEqual([name for name, _ in map_hits(response)], ["Sandhill Crane"])
        self.assertContains(response, "No birds match “crain”. Showing maps for birds that match “crane”.")

    def test_a_search_without_maps_says_so(self):
        response = self.client.get(URL, {"q": "crane hawk"})
        self.assertEqual(map_hits(response), [])
        self.assertContains(response, "No bird with a migration map matches “crane hawk”.")

    def test_more_matches_than_shown_link_to_the_birds_page(self):
        with mock.patch("birds.views.MAP_SEARCH_SHOWN", 2):
            response = self.client.get(URL, {"q": "owl"})
        self.assertEqual([name for name, _ in map_hits(response)], ["Great Horned Owl", "Barred Owl"])
        self.assertContains(response, f'<a href="{reverse("birds:bird_index")}?q=owl">', html=False)

    def test_typing_gets_just_the_results(self):
        response = self.client.get(URL, {"q": "crane", "partial": "1"})
        self.assertNotIn("<html", response.content.decode())
        self.assertEqual([name for name, _ in map_hits(response)], ["Sandhill Crane"])


class MigrationPageWithoutDataTests(StubbedSourcesMixin, TestCase):
    def test_the_search_says_the_data_is_missing(self):
        response = self.client.get(URL, {"q": "crane"})
        self.assertEqual(map_hits(response), [])
        self.assertContains(response, "Migration maps need BirdLens's local eBird data")

    def test_the_birds_on_the_move_say_the_data_is_missing(self):
        response = self.client.get(DATA_URL)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["birds"], [])


class MovingDataTests(StubbedSourcesMixin, TestCase):
    national_shares = SHARES
    all_paths = ALL_PATHS

    def test_birds_that_move_come_most_reported_first(self):
        response = self.client.get(DATA_URL)
        self.assertEqual(response.status_code, 200)
        birds = response.json()["birds"]
        # Willet is in the data under its old name; the cardinal doesn't move far
        self.assertEqual([b["name"] for b in birds], ["Saltmarsh Willet", "Broad-winged Hawk", "Snowy Owl"])

    def test_each_bird_has_its_map_and_the_weeks_each_path_covers(self):
        hawk = next(b for b in self.client.get(DATA_URL).json()["birds"] if b["name"] == "Broad-winged Hawk")
        self.assertEqual(hawk["group"], "raptor")
        self.assertEqual(hawk["url"], reverse("birds:species_migration", args=["Buteo platypterus"]))
        self.assertEqual(hawk["page"], reverse("birds:species_detail", args=["Buteo platypterus"]))
        self.assertEqual(hawk["paths"], [
            {"flyway": "Atlantic", "season": "spring", "direction": "north", "miles": 900, "from": 14, "to": 20},
            {"flyway": "Atlantic", "season": "fall", "direction": "south", "miles": 1000, "from": 36, "to": 42},
        ])

    def test_browsers_may_keep_it_for_an_hour(self):
        self.assertIn("max-age=3600", self.client.get(DATA_URL)["Cache-Control"])


class AgainstTheSeasonTests(StubbedSourcesMixin, TestCase):
    """Shifts against the season (south in spring, north in fall) mostly show
    where birders look, not birds moving, so the list leaves them out."""
    national_shares = SHARES
    all_paths = {
        **ALL_PATHS,
        "Great Horned Owl": [path("spring", "Atlantic", "south", 240, 10, 18),
                             path("fall", "Atlantic", "north", 170, 36, 42)],
        "Barred Owl": [path("spring", "Central", "southwest", 330, 10, 16),
                       path("fall", "Central", "west", 260, 36, 42)],
    }

    def test_a_bird_whose_shifts_all_run_against_the_season_is_left_out(self):
        names = [b["name"] for b in self.client.get(DATA_URL).json()["birds"]]
        self.assertEqual(names, ["Saltmarsh Willet", "Barred Owl", "Broad-winged Hawk", "Snowy Owl"])

    def test_only_its_shifts_with_the_season_are_listed(self):
        owl = next(b for b in self.client.get(DATA_URL).json()["birds"] if b["name"] == "Barred Owl")
        self.assertEqual([(p["season"], p["direction"]) for p in owl["paths"]], [("fall", "west")])

    def test_the_page_says_why(self):
        self.assertContains(self.client.get(URL), "Shifts against the season, south in spring or north in fall, aren")
