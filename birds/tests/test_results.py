"""Results: the page shell (light and weather) and the species JSON API behind it."""
import json
import math
import re
from datetime import date, timedelta
from urllib.parse import parse_qs, urlsplit

from django.test import TestCase
from django.urls import reverse

from birds.views import RADIUS_OPTIONS

from .helpers import (
    SUN_TIMES,
    StubbedSourcesMixin,
    assert_inline_scripts_parse,
    ebird_record,
    inat_result,
)

PLACE = {"lat": "38.935", "lon": "-74.906", "display_name": "Cape May, New Jersey"}

SWAN = ("Cygnus olor", "Mute Swan")
ROBIN = ("Turdus migratorius", "American Robin")
MALLARD = ("Anas platyrhynchos", "Mallard")
BUNTING = ("Passerina ciris", "Painted Bunting")
HAWK = ("Accipiter cooperii", "Cooper's Hawk")

EBIRD = [
    ebird_record(*SWAN, days_ago=0),
    ebird_record(*ROBIN, days_ago=3),
    ebird_record(*MALLARD, days_ago=1),
    ebird_record(*BUNTING, days_ago=0),   # no history here: an unusual visitor
]
INAT_ALL = [
    inat_result(*SWAN, count=200, taxon_id=11),
    inat_result(*ROBIN, count=150, taxon_id=12),
    inat_result(*MALLARD, count=120, taxon_id=13),
    inat_result(*HAWK, count=30, taxon_id=14),  # historical only
]
INAT_SEASON = [
    inat_result(*SWAN, count=80, taxon_id=11),
    inat_result(*MALLARD, count=40, taxon_id=13),
]


def long_date(d: date) -> str:
    return f"{d.strftime('%B')} {d.day}, {d.year}"


class ResultsPageTests(StubbedSourcesMixin, TestCase):
    url = reverse("birds:results")

    def get(self, **params):
        return self.client.get(self.url, {**PLACE, "target_date": "2026-12-06", **params})

    def test_missing_place_shows_a_way_back(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This search is missing a place")
        self.assertContains(response, f'href="{reverse("birds:home")}"')
        self.mocks["get_weather"].assert_not_called()

    def test_invalid_coordinates_show_the_error(self):
        response = self.client.get(self.url, {"lat": "north", "lon": "-74.9"})
        self.assertContains(response, "This search is missing a place")

    def test_renders_place_date_and_season(self):
        response = self.get(radius="10")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Birds near Cape May, New Jersey")
        self.assertContains(response, "Winter, December 6, 2026.")
        self.assertEqual(response.context["radius"], 10)

    def test_unknown_radius_uses_the_default(self):
        self.assertEqual(self.get(radius="7").context["radius"], 5)

    def test_bad_date_uses_today(self):
        response = self.get(target_date="not-a-date")
        self.assertEqual(response.context["target_date"], date.today().isoformat())

    def test_radius_links_keep_the_place_and_date(self):
        html = self.get(radius="5").content.decode()
        links = re.findall(r'<a class="chip" href="([^"]+)"', html)
        self.assertEqual(len(links), len(RADIUS_OPTIONS) - 1)  # the current radius isn't a link
        for href in links:
            params = parse_qs(urlsplit(href.replace("&amp;", "&")).query)
            self.assertEqual(params["lat"], ["38.935"])
            self.assertEqual(params["lon"], ["-74.906"])
            self.assertEqual(params["display_name"], ["Cape May, New Jersey"])
            self.assertEqual(params["target_date"], ["2026-12-06"])
            self.assertIn(int(params["radius"][0]), RADIUS_OPTIONS)

    def test_light_ribbon_data_is_embedded_as_json(self):
        html = self.get().content.decode()
        blob = re.search(r'<script id="gh-data" type="application/json">(.*?)</script>', html, re.S)
        self.assertIsNotNone(blob)
        data = json.loads(blob.group(1))
        mins = SUN_TIMES["_mins"]
        self.assertEqual(data["targetDate"], "2026-12-06")
        self.assertEqual(data["offsetH"], -5)
        self.assertEqual(
            [data[k] for k in ("cd", "sr", "gm", "sn", "ge", "ss", "cu")],
            [mins[k] for k in ("civil_dawn", "sunrise", "golden_morning_end", "solar_noon",
                               "golden_evening_start", "sunset", "civil_dusk")],
        )

    def test_shows_suggested_shooting_windows(self):
        response = self.get()
        labels = [s["label"] for s in response.context["shoot_suggestions"]]
        self.assertIn("All day", labels)
        self.assertContains(response, "All day")

    def test_page_still_renders_without_weather(self):
        self.mocks["get_weather"].return_value = {}
        response = self.get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["shoot_suggestions"], [])

    def test_page_scripts_parse(self):
        assert_inline_scripts_parse(self, self.get().content.decode())


class SpeciesApiTests(StubbedSourcesMixin, TestCase):
    url = reverse("birds:birds_data")
    ebird_records = EBIRD
    inat_all = INAT_ALL
    inat_season = INAT_SEASON

    def get(self, **params):
        response = self.client.get(self.url, {**PLACE, "radius": "5", "target_date": "2026-12-06", **params})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def card(self, data, sci):
        return next(c for c in data["cards"] if c["scientific_name"] == sci)

    def test_requires_coordinates(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"error": "Missing lat/lon"})

    def test_rejects_invalid_coordinates(self):
        response = self.client.get(self.url, {"lat": "x", "lon": "y"})
        self.assertEqual(response.status_code, 400)

    def test_radius_is_converted_to_kilometres(self):
        self.get(radius="10")
        lat, lon, radius_km = self.mocks["fetch_recent_sightings"].call_args.args
        self.assertEqual((lat, lon, radius_km), (38.935, -74.906, 16))
        self.assertEqual(self.mocks["fetch_species_counts"].call_args.kwargs["target_date"], date(2026, 12, 6))

    def test_returns_every_species_from_both_sources(self):
        data = self.get()
        names = {c["scientific_name"] for c in data["cards"]}
        self.assertEqual(names, {SWAN[0], ROBIN[0], MALLARD[0], BUNTING[0], HAWK[0]})
        self.assertEqual(data["total_species"], 5)

    def test_cards_are_ranked_by_expected_score(self):
        scores = [c["expected_score"] for c in self.get()["cards"]]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_card_shape(self):
        card = self.card(self.get(), SWAN[0])
        self.assertEqual(set(card), {
            "common_name", "scientific_name", "photo_url", "expected_score", "last_seen_date",
            "confidence", "has_historical", "has_recent", "rarity_event", "habitat_filtered",
            "category", "photo_appeal", "detail_url",
        })
        self.assertEqual(card["common_name"], "Mute Swan")
        self.assertEqual(card["photo_url"], "https://static.inaturalist.org/photos/11/medium.jpg")
        self.assertEqual(card["last_seen_date"], long_date(date.today()))
        self.assertTrue(card["has_recent"])
        self.assertTrue(card["has_historical"])
        self.assertEqual(card["confidence"], "High")
        self.assertEqual(card["category"], "waterbird")

    def test_detail_link_carries_the_search(self):
        card = self.card(self.get(), BUNTING[0])
        parts = urlsplit(card["detail_url"])
        self.assertEqual(parts.path, reverse("birds:species_detail", args=[BUNTING[0]]))
        params = parse_qs(parts.query)
        self.assertEqual(params["display_name"], ["Cape May, New Jersey"])
        self.assertEqual(params["radius"], ["5"])
        self.assertEqual(params["target_date"], ["2026-12-06"])

    def test_detail_link_survives_special_characters_in_the_place_name(self):
        data = self.get(display_name="Forsythe NWR & Brigantine #2")
        params = parse_qs(urlsplit(self.card(data, SWAN[0])["detail_url"]).query)
        self.assertEqual(params["display_name"], ["Forsythe NWR & Brigantine #2"])
        self.assertEqual(params["radius"], ["5"])

    def test_species_with_no_history_is_an_unusual_visitor(self):
        data = self.get()
        bunting = self.card(data, BUNTING[0])
        self.assertTrue(bunting["rarity_event"])
        self.assertEqual(bunting["photo_appeal"], "high")
        self.assertEqual([v["scientific_name"] for v in data["rare_visitors"]], [BUNTING[0]])

    def test_historical_only_species_is_not_recent(self):
        hawk = self.card(self.get(), HAWK[0])
        self.assertFalse(hawk["has_recent"])
        self.assertTrue(hawk["has_historical"])
        self.assertEqual(hawk["last_seen_date"], "")
        self.assertEqual(hawk["category"], "raptor")

    def test_waterbirds_drop_when_no_water_is_nearby(self):
        with_water = self.card(self.get(), MALLARD[0])
        self.mocks["check_water_habitat"].return_value = False
        data = self.get()
        without_water = self.card(data, MALLARD[0])
        self.assertIs(data["has_water"], False)
        self.assertTrue(without_water["habitat_filtered"])
        self.assertAlmostEqual(without_water["expected_score"], with_water["expected_score"] * 0.05, places=2)
        self.assertFalse(self.card(data, ROBIN[0])["habitat_filtered"])

    def test_local_encounter_rates_drive_the_score_when_available(self):
        self.mocks["get_local_rates"].return_value = {
            "American Robin": {"rate": 0.9, "checklists": 120},
            "Bird Not In Taxonomy": {"rate": 0.5, "checklists": 80},
        }
        self.mocks["get_taxonomy"].return_value = {"American Robin": ROBIN[0]}
        robin = self.card(self.get(), ROBIN[0])
        expected = 0.65 * 0.9 + 0.35 * math.exp(-3 / 14)
        self.assertAlmostEqual(robin["expected_score"], round(expected, 3), places=3)
        self.mocks["get_local_rates"].assert_called_once_with(38.935, -74.906, 8, date(2026, 12, 6))

    def test_upstream_failures_return_an_empty_list(self):
        self.mocks["fetch_recent_sightings"].side_effect = OSError("eBird down")
        self.mocks["fetch_species_counts"].side_effect = OSError("iNaturalist down")
        self.mocks["get_local_rates"].side_effect = OSError("no data file")
        data = self.get()
        self.assertEqual(data["cards"], [])
        self.assertEqual(data["total_species"], 0)
        self.assertEqual(data["rare_visitors"], [])

    def test_lists_at_most_five_unusual_visitors(self):
        extra = [ebird_record(f"Genus species{i}", f"Vagrant {i}") for i in range(8)]
        self.mocks["fetch_recent_sightings"].return_value = EBIRD + extra
        self.assertEqual(len(self.get()["rare_visitors"]), 5)

    def test_old_sightings_still_format_their_date(self):
        old = date.today() - timedelta(days=10)
        self.mocks["fetch_recent_sightings"].return_value = [ebird_record(*SWAN, days_ago=10)]
        self.assertEqual(self.card(self.get(), SWAN[0])["last_seen_date"], long_date(old))
