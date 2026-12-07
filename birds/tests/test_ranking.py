"""Ranking helpers: bird categories, photo appeal and the no-water penalty."""
from unittest import mock

import requests
from django.test import SimpleTestCase

from locations.services import habitat

from birds.utils import WATERBIRD_PENALTY, apply_habitat_filter, get_photo_appeal, get_species_category


class CategoryTests(SimpleTestCase):
    def test_each_category(self):
        cases = {
            "Bald Eagle": "raptor",
            "Ruby-throated Hummingbird": "hummingbird",
            "Semipalmated Plover": "shorebird",
            "Yellow Warbler": "warbler",
            "Mallard": "waterbird",
            "American Robin": "songbird",
            "Mourning Dove": "other",
        }
        for name, category in cases.items():
            self.assertEqual(get_species_category(name), category, name)

    def test_more_specific_groups_win(self):
        self.assertEqual(get_species_category("Osprey"), "raptor")             # also a waterbird
        self.assertEqual(get_species_category("Spotted Sandpiper"), "shorebird")  # also a waterbird
        self.assertEqual(get_species_category("Great Horned Owl"), "raptor")

    def test_case_does_not_matter(self):
        self.assertEqual(get_species_category("NORTHERN CARDINAL"), "songbird")


class PhotoAppealTests(SimpleTestCase):
    def test_sought_after_species_are_high(self):
        self.assertEqual(get_photo_appeal("Painted Bunting", 3), "high")
        self.assertEqual(get_photo_appeal("Snowy Owl", 0), "high")

    def test_unusual_visitors_are_high(self):
        self.assertEqual(get_photo_appeal("Mourning Dove", 0, rarity_event=True), "high")

    def test_frequently_seen_species_are_medium(self):
        self.assertEqual(get_photo_appeal("Mourning Dove", 80), "medium")
        self.assertEqual(get_photo_appeal("Mourning Dove", 79), "normal")


class HabitatFilterTests(SimpleTestCase):
    def cards(self):
        return [
            {"common_name": "Mallard", "expected_score": 0.8, "habitat_filtered": False},
            {"common_name": "American Robin", "expected_score": 0.6, "habitat_filtered": False},
        ]

    def test_nothing_changes_near_water(self):
        self.assertEqual(apply_habitat_filter(self.cards(), has_water=True), self.cards())

    def test_waterbirds_are_penalized_away_from_water(self):
        mallard, robin = apply_habitat_filter(self.cards(), has_water=False)
        self.assertEqual(mallard["expected_score"], round(0.8 * WATERBIRD_PENALTY, 6))
        self.assertTrue(mallard["habitat_filtered"])
        self.assertEqual(robin["expected_score"], 0.6)
        self.assertFalse(robin["habitat_filtered"])


class WaterCheckTests(SimpleTestCase):
    """The OpenStreetMap lookup that decides whether there's water nearby."""

    def setUp(self):
        for patcher in (mock.patch.object(habitat, "_cache", {}),
                        mock.patch.object(habitat, "_failed_at", {}),
                        mock.patch("locations.services.habitat.requests.post")):
            started = patcher.start()
            self.addCleanup(patcher.stop)
        self.post = started

    def respond(self, total):
        response = mock.Mock()
        response.json.return_value = {"elements": [{"tags": {"total": str(total)}}]}
        response.raise_for_status.return_value = None
        self.post.return_value = response

    def test_reports_whether_water_is_nearby(self):
        self.respond(3)
        self.assertTrue(habitat.check_water_habitat(38.93, -74.9, 8))
        self.respond(0)
        self.assertFalse(habitat.check_water_habitat(35.0, -110.0, 8))

    def test_answers_are_cached(self):
        self.respond(0)
        habitat.check_water_habitat(35.0, -110.0, 8)
        habitat.check_water_habitat(35.0, -110.0, 8)
        self.assertEqual(self.post.call_count, 1)

    def test_failures_assume_water_and_back_off(self):
        self.post.side_effect = requests.ConnectionError("Overpass unreachable")
        self.assertTrue(habitat.check_water_habitat(35.0, -110.0, 8))
        self.assertTrue(habitat.check_water_habitat(35.0, -110.0, 8))
        self.assertEqual(self.post.call_count, 1)  # the second call didn't wait on Overpass again

    def test_failed_lookups_are_retried_after_the_backoff(self):
        self.post.side_effect = requests.ConnectionError("Overpass unreachable")
        habitat.check_water_habitat(35.0, -110.0, 8)
        later = habitat._failed_at[(35.0, -110.0, 8)] + habitat.FAILURE_BACKOFF_SECONDS + 1
        self.respond(0)
        self.post.side_effect = None
        with mock.patch("locations.services.habitat.time.monotonic", return_value=later):
            self.assertFalse(habitat.check_water_habitat(35.0, -110.0, 8))
        self.assertEqual(self.post.call_count, 2)
