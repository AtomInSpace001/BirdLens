"""Ranking helpers: bird categories and photo appeal."""
import json

from django.test import SimpleTestCase

from birds.utils import (
    FAMILY_GROUPS,
    OTHER_FAMILIES,
    SONGBIRD_ORDER,
    US_BIRDS_PATH,
    get_photo_appeal,
    get_species_category,
)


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


class FamilyGroupTests(SimpleTestCase):
    """Groups come from each bird's family, not from words in its name."""

    def test_names_that_fooled_the_old_keyword_matching(self):
        cases = {
            "Greater Yellowlegs": "shorebird",   # "owl"
            "Eastern Meadowlark": "songbird",    # "owl", "lark"
            "Common Nighthawk": "other",         # "hawk"
            "Indian Peafowl": "other",           # "owl"
            "American Goshawk": "raptor",
            "Eastern Bluebird": "songbird",      # "tern"
            "Western Tanager": "songbird",       # "tern"
            "Eastern Screech-Owl": "raptor",
            "Ruffed Grouse": "other",            # "ruff"
            "Chatham Albatross": "waterbird",    # "chat"
            "American Goldfinch": "songbird",
            "Brant": "waterbird",
            "Killdeer": "shorebird",
            "Bushtit": "songbird",
        }
        for name, group in cases.items():
            self.assertEqual(get_species_category(name), group, name)

    def test_scientific_name_finds_the_family_when_common_names_differ(self):
        self.assertEqual(get_species_category("A name eBird doesn't use", "Tringa melanoleuca"), "shorebird")

    def test_birds_off_the_us_list_fall_back_to_whole_word_keywords(self):
        self.assertEqual(get_species_category("Ornate Hawk-Eagle"), "raptor")
        self.assertEqual(get_species_category("Yellowlegged Imaginary Bird"), "other")

    def test_every_family_in_the_us_list_has_a_decided_group(self):
        # Fails after a taxonomy update (manage.py build_us_birds) adds a family:
        # put it in FAMILY_GROUPS or OTHER_FAMILIES in birds/utils.py.
        families = json.loads(US_BIRDS_PATH.read_text(encoding="utf-8"))["families"]
        undecided = [name for name, info in families.items()
                     if name not in FAMILY_GROUPS and name not in OTHER_FAMILIES
                     and info["order"] != SONGBIRD_ORDER]
        self.assertEqual(undecided, [])
        self.assertGreater(sum(len(f["species"]) for f in families.values()), 1000)


class PhotoAppealTests(SimpleTestCase):
    def test_sought_after_species_are_high(self):
        self.assertEqual(get_photo_appeal("Painted Bunting", 3), "high")
        self.assertEqual(get_photo_appeal("Snowy Owl", 0), "high")
        self.assertEqual(get_photo_appeal("Wood Duck", 0), "high")
        self.assertEqual(get_photo_appeal("Harlequin Duck", 0), "high")
        self.assertEqual(get_photo_appeal("Mallard", 0), "normal")

    def test_unusual_visitors_are_high(self):
        self.assertEqual(get_photo_appeal("Mourning Dove", 0, rarity_event=True), "high")

    def test_frequently_seen_species_are_medium(self):
        self.assertEqual(get_photo_appeal("Mourning Dove", 80), "medium")
        self.assertEqual(get_photo_appeal("Mourning Dove", 79), "normal")
