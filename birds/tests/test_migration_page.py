"""The migration map page: a bird's year across the lower 48, and the species page's link to it."""
import gzip
import json
from datetime import date
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import TestCase
from django.urls import reverse

from .helpers import StubbedSourcesMixin, assert_inline_scripts_parse

HAWK = ("Buteo platypterus", "Broad-winged Hawk")
SEARCH = {
    "lat": "38.935",
    "lon": "-74.906",
    "display_name": "Cape May, New Jersey",
    "radius": "10",
    "target_date": "2026-05-12",
}
# A small answer shaped like get_migration's
MIGRATION = {
    "blocks": [[-75.1, 38.7, -74.4, 38.7, -74.4, 39.2, -75.1, 39.2]],
    "weeks": ["0"] * 17 + ["A"] + ["0"] * 34,
    "labels": [f"Week {wk}" for wk in range(1, 53)],
    "paths": [{"flyway": "Atlantic", "season": "spring", "points": [[-80.0, 30.0, 8], [-75.0, 42.0, 24]],
               "miles": 900, "direction": "north",
               "summary": "Atlantic flyway: its reports shift about 900 miles north from mid-February to early June."}],
    "note": "",
}


def migration_url(sci=HAWK[0]):
    return reverse("birds:species_migration", args=[sci])


def data_url(sci=HAWK[0]):
    return reverse("birds:species_migration_data", args=[sci])


class MigrationPageTests(StubbedSourcesMixin, TestCase):
    taxonomy = {HAWK[1]: HAWK[0], "Red-tailed Hawk": "Buteo jamaicensis"}

    def page_data(self, response):
        html = response.content.decode()
        start = html.index('<script id="mig-data" type="application/json">') + len('<script id="mig-data" type="application/json">')
        return json.loads(html[start:html.index("</script>", start)])

    def test_names_the_bird_and_loads_its_data(self):
        response = self.client.get(migration_url())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<h1 class="display">Broad-winged Hawk across the US</h1>', html=True)
        self.assertContains(response, "<title>Broad-winged Hawk across the US — LeBird</title>")
        data = self.page_data(response)
        self.assertEqual(data["dataUrl"], data_url())
        self.assertIsNone(data["place"])
        self.assertEqual(data["startFrom"], "today")

    def test_without_a_search_it_starts_at_this_week_and_goes_back_to_the_bird(self):
        response = self.client.get(migration_url())
        self.assertEqual(self.page_data(response)["startWeek"], min(date.today().isocalendar().week, 52))
        self.assertContains(response, f'<a class="back-link" id="back-link" href="{reverse("birds:species_detail", args=[HAWK[0]])}">'
                                      "Back to Broad-winged Hawk</a>", html=True)

    def test_a_search_is_pinned_and_starts_the_slider_at_the_trip(self):
        response = self.client.get(migration_url(), SEARCH)
        data = self.page_data(response)
        self.assertEqual(data["startWeek"], 20)          # May 12, 2026 is in ISO week 20
        self.assertEqual(data["startFrom"], "trip")
        self.assertEqual(data["place"], {"lat": 38.935, "lon": -74.906, "name": "Cape May, New Jersey"})
        # Back to the bird's page for the same search
        back = response.content.decode().split('class="back-link" id="back-link" href="')[1].split('"')[0].replace("&amp;", "&")
        self.assertEqual(urlsplit(back).path, reverse("birds:species_detail", args=[HAWK[0]]))
        self.assertEqual({k: v[0] for k, v in parse_qs(urlsplit(back).query).items()}, SEARCH)

    def test_a_week_from_the_migration_page_starts_there_and_goes_back_to_it(self):
        response = self.client.get(migration_url(), {"week": "17"})
        data = self.page_data(response)
        self.assertEqual((data["startWeek"], data["startFrom"]), (17, "picked"))
        self.assertContains(response, f'<a class="back-link" id="back-link" href="{reverse("birds:migration")}?week=17">'
                                      "Back to Migration</a>", html=True)
        # ... and the bird's own page is a link away
        self.assertContains(response, f'<a href="{reverse("birds:species_detail", args=[HAWK[0]])}">'
                                      "Its field guide: photos, sounds and where to look</a>", html=True)

    def test_a_bird_the_data_leaves_out_for_a_season_isnt_called_unreported(self):
        self.assertEqual(self.page_data(self.client.get(migration_url()))["missing"], "")
        with patch("birds.views._ebird_name", return_value="Greater Sage-Grouse"):
            data = self.page_data(self.client.get(migration_url("Centrocercus urophasianus")))
        self.assertIn("no reports of it from February to May", data["missing"])

    def test_only_a_map_opened_from_the_migration_page_adds_the_field_guide_link(self):
        for params in ({}, SEARCH):
            with self.subTest(params=bool(params)):
                self.assertNotContains(self.client.get(migration_url(), params), "Its field guide")

    def test_a_week_out_of_range_starts_at_this_week(self):
        for week in ("0", "53", "spring"):
            with self.subTest(week=week):
                data = self.page_data(self.client.get(migration_url(), {"week": week}))
                self.assertEqual(data["startWeek"], min(date.today().isocalendar().week, 52))
                self.assertEqual(data["startFrom"], "today")

    def test_a_trip_outranks_a_picked_week(self):
        data = self.page_data(self.client.get(migration_url(), {**SEARCH, "week": "40"}))
        self.assertEqual((data["startWeek"], data["startFrom"]), (20, "trip"))

    def test_a_week_53_trip_starts_at_week_52(self):
        data = self.page_data(self.client.get(migration_url(), {**SEARCH, "target_date": "2026-12-31"}))
        self.assertEqual(data["startWeek"], 52)

    def test_a_bird_without_a_common_name_is_named_by_its_scientific_name(self):
        response = self.client.get(migration_url("Buteo nonexistens"))
        self.assertContains(response, "Buteo nonexistens across the US")

    def test_explains_how_to_read_it(self):
        response = self.client.get(migration_url())
        for text in ("not how many birds there are", "lower 48 states only", "one path per flyway",
                     "not individual birds", "longitude bands"):
            self.assertContains(response, text)

    def test_paths_against_the_season_are_marked_and_explained(self):
        html = self.client.get(migration_url()).content.decode()
        # The note shows only once a path against the season is drawn
        self.assertIn('id="mig-against-note" hidden>', html)
        self.assertIn("run the opposite way to most migration", html)
        self.assertIn("if (path.against_season)", html)

    def test_page_scripts_parse(self):
        assert_inline_scripts_parse(self, self.client.get(migration_url(), SEARCH).content.decode())

    def test_a_place_name_cannot_break_out_of_the_page_data(self):
        response = self.client.get(migration_url(), {**SEARCH, "display_name": "</script><script>alert(1)</script>"})
        self.assertNotContains(response, "<script>alert(1)</script>")
        self.assertEqual(self.page_data(response)["place"]["name"], "</script><script>alert(1)</script>")


class MigrationDataTests(StubbedSourcesMixin, TestCase):
    taxonomy = {HAWK[1]: HAWK[0], "Gray Jay": "Perisoreus canadensis", "Canada Jay": "Perisoreus canadensis"}
    migration = MIGRATION

    def test_returns_the_birds_year(self):
        response = self.client.get(data_url())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"migration": MIGRATION})
        self.mocks["get_migration"].assert_called_once_with({HAWK[1]})

    def test_looks_up_every_name_the_bird_has_had(self):
        self.client.get(data_url("Perisoreus canadensis"))
        self.assertEqual(self.mocks["get_migration"].call_args.args[0], {"Gray Jay", "Canada Jay"})

    def test_a_name_in_the_query_is_ignored(self):
        # Only the bird's own names: a query can't pull another bird's data under this one
        self.client.get(data_url(), {"common_name": "Northern Cardinal"})
        self.assertEqual(self.mocks["get_migration"].call_args.args[0], {HAWK[1]})

    def test_no_data_is_null(self):
        self.mocks["get_migration"].return_value = None
        self.assertEqual(self.client.get(data_url()).json(), {"migration": None})

    def test_is_compressed_and_cacheable(self):
        response = self.client.get(data_url(), HTTP_ACCEPT_ENCODING="gzip")
        self.assertEqual(response["Content-Encoding"], "gzip")
        self.assertIn("max-age=3600", response["Cache-Control"])
        self.assertEqual(json.loads(gzip.decompress(response.content)), {"migration": MIGRATION})


class SpeciesPageLinkTests(StubbedSourcesMixin, TestCase):
    """The species page links to the map when the local data has the bird."""
    taxonomy = {HAWK[1]: HAWK[0]}
    has_migration = True

    def link(self, response):
        """The href of the "Across the US" section's link."""
        html = response.content.decode()
        self.assertIn(">Across the US</h2>", html)
        section = html[html.index(">Across the US</h2>"):]
        return section.split('href="')[1].split('"')[0].replace("&amp;", "&")

    def test_a_general_page_links_the_map(self):
        response = self.client.get(reverse("birds:species_detail", args=[HAWK[0]]))
        self.assertEqual(self.link(response), migration_url())
        self.assertContains(response, "Open its migration map")
        self.mocks["has_migration_data"].assert_called_once_with({HAWK[1]})

    def test_a_page_for_a_search_passes_the_search_on(self):
        response = self.client.get(reverse("birds:species_detail", args=[HAWK[0]]), SEARCH)
        link = self.link(response)
        self.assertEqual(urlsplit(link).path, migration_url())
        self.assertEqual({k: v[0] for k, v in parse_qs(urlsplit(link).query).items()}, SEARCH)

    def test_no_link_without_local_data(self):
        self.mocks["has_migration_data"].return_value = False
        response = self.client.get(reverse("birds:species_detail", args=[HAWK[0]]))
        self.assertNotContains(response, ">Across the US</h2>")
        self.assertNotContains(response, migration_url())

    def test_without_local_data_a_placed_page_still_links_the_best_places(self):
        self.mocks["has_migration_data"].return_value = False
        response = self.client.get(reverse("birds:species_detail", args=[HAWK[0]]), SEARCH)
        self.assertNotContains(response, "Open its migration map")
        self.assertIn("#where-to-go", self.link(response))
