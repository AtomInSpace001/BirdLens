"""Ranking helpers: bird categories, photo appeal and the no-water penalty."""
from django.test import SimpleTestCase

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
        self.assertEqual(mallard["expected_score"], round(0.8 * WATERBIRD_PENALTY, 3))
        self.assertTrue(mallard["habitat_filtered"])
        self.assertEqual(robin["expected_score"], 0.6)
        self.assertFalse(robin["habitat_filtered"])
