"""Every bird on the US list, searchable by name (birds.directory), on the
real list in birds/data/us_birds.json with made-up shares of checklists."""
from django.test import SimpleTestCase

from birds import directory
from birds.directory import (
    all_birds,
    by_scientific_name,
    count_of,
    has_map,
    most_reported,
    national_share,
    normalise,
    search,
    share_text,
)

# How commonly each bird is reported, as get_national_shares gives it (dataset names)
SHARES = {
    "Great Horned Owl": 0.013, "Barred Owl": 0.012, "Snowy Owl": 0.001,
    "Greater Yellowlegs": 0.02, "Eastern Meadowlark": 0.02,
    "Sandhill Crane": 0.02, "Whooping Crane": 0.0002, "Crane Hawk": 0.000001,
    "Red-tailed Hawk": 0.12, "Northern Cardinal": 0.35, "Mallard": 0.2, "Wood Duck": 0.05,
    "Willet": 0.018, "Marsh Wren": 0.02,
}


def names(birds):
    return [bird.common_name for bird in birds]


def bird(common):
    return next(b for b in all_birds() if b.common_name == common)


class ListTests(SimpleTestCase):
    def test_every_bird_on_the_us_list_is_there_once(self):
        birds = all_birds()
        self.assertGreater(len(birds), 1000)
        self.assertEqual(len({b.scientific_name for b in birds}), len(birds))
        self.assertEqual(by_scientific_name()["Buteo jamaicensis"].common_name, "Red-tailed Hawk")

    def test_each_bird_has_its_family_and_group(self):
        hawk = bird("Red-tailed Hawk")
        self.assertEqual((hawk.family, hawk.group), ("Hawks, Eagles, and Kites", "raptor"))
        self.assertEqual(bird("Yellow-rumped Warbler").group, "warbler")
        self.assertTrue(all(b.group in directory.GROUP_NAMES for b in all_birds()))

    def test_a_renamed_bird_keeps_the_name_the_data_uses(self):
        willet = bird("Saltmarsh Willet")
        self.assertEqual(willet.old_names, ("Willet",))
        self.assertEqual(willet.dataset_names, ("Saltmarsh Willet", "Willet"))
        self.assertEqual(national_share(willet, SHARES), 0.018)


class ShareTests(SimpleTestCase):
    def test_shares_read_as_whole_percentages_then_tenths(self):
        cardinal, owl = bird("Northern Cardinal"), bird("Snowy Owl")
        self.assertEqual(share_text(cardinal, 0.3457), "On 35% of checklists")
        self.assertEqual(share_text(owl, 0.0042), "On 0.4% of checklists")
        self.assertEqual(share_text(owl, 0.00996), "On 1% of checklists")     # not "1.0%"
        self.assertEqual(share_text(owl, 0.0004), "On under 0.1% of checklists")

    def test_birds_without_a_share_say_why(self):
        self.assertEqual(share_text(bird("Great Gray Owl"), None), "Hidden by eBird to protect it")
        # The data has a handful of reports of those hidden only in the US, which say nothing of how common they are
        self.assertEqual(share_text(bird("Long-eared Owl"), 1.3e-7), "Hidden by eBird to protect it")
        self.assertEqual(share_text(bird("Rock Pigeon"), None), "Not measured: most reports are of domestic birds")
        self.assertEqual(share_text(bird("Prairie Willet"), None), "Counted as Willet in the data")
        self.assertEqual(share_text(bird("Hawaiian Hawk"), None), "Not in the lower-48 data")

    def test_strays_have_no_map_worth_opening(self):
        self.assertTrue(has_map(national_share(bird("Whooping Crane"), SHARES)))
        self.assertFalse(has_map(national_share(bird("Crane Hawk"), SHARES)))
        self.assertFalse(has_map(None))

    def test_counts_name_the_group(self):
        self.assertEqual(count_of(1, "raptor"), "1 raptor")
        self.assertEqual(count_of(1428), "1,428 birds")
        self.assertEqual(count_of(3, "other"), "3 other birds")


class SearchTests(SimpleTestCase):
    def find(self, text, **kwargs):
        return names(search(text, SHARES, **kwargs).birds)

    def test_names_are_matched_without_case_hyphens_or_apostrophes(self):
        self.assertEqual(normalise("Cooper's Hawk"), "coopers hawk")
        self.assertEqual(normalise("  Red-TAILED  "), "red tailed")
        self.assertEqual(self.find("coopers hawk"), ["Cooper's Hawk"])
        self.assertEqual(self.find("redtailed")[0], "Red-tailed Hawk")

    def test_the_start_of_any_word_matches(self):
        self.assertEqual(self.find("red tail")[:2], ["Red-tailed Hawk", "Red-tailed Tropicbird"])
        self.assertEqual(self.find("blue heron"), ["Great Blue Heron", "Little Blue Heron"])

    def test_commoner_birds_come_first_among_equal_matches(self):
        # Crane Hawk's name starts with "crane", but Sandhill Crane is far commoner
        self.assertEqual(self.find("crane")[:2], ["Sandhill Crane", "Whooping Crane"])
        self.assertEqual(self.find("owl")[:3], ["Great Horned Owl", "Barred Owl", "Snowy Owl"])

    def test_owl_does_not_find_birds_with_owl_inside_a_word(self):
        found = self.find("owl")
        self.assertNotIn("Greater Yellowlegs", found)
        self.assertNotIn("Eastern Meadowlark", found)

    def test_inside_a_word_matches_only_when_nothing_else_does(self):
        found = self.find("agtai")      # no word in any name starts "agtai"
        self.assertTrue(found and all("Wagtail" in name for name in found), found)

    def test_an_exact_name_comes_first(self):
        self.assertEqual(self.find("mallard")[0], "Mallard")
        self.assertEqual(self.find("Buteo jamaicensis"), ["Red-tailed Hawk"])

    def test_scientific_names_and_genera_match(self):
        found = self.find("buteo")
        self.assertIn("Red-tailed Hawk", found)
        self.assertNotIn("Cooper's Hawk", found)

    def test_older_names_the_data_uses_still_find_the_bird(self):
        self.assertEqual(self.find("willet")[0], "Saltmarsh Willet")
        self.assertIn("Eastern Marsh Wren", self.find("marsh wren"))

    def test_plurals_and_family_names_match(self):
        self.assertIn("Red-tailed Hawk", self.find("hawks"))
        self.assertIn("House Finch", self.find("finches"))
        ducks = self.find("ducks")
        self.assertIn("Mallard", ducks)                 # a duck without "duck" in its name
        self.assertLess(ducks.index("Wood Duck"), ducks.index("Mallard"))   # names first, then family

    def test_a_misspelling_searches_the_closest_spelling(self):
        result = search("cardnal", SHARES)
        self.assertEqual(result.corrected, "cardinal")
        self.assertEqual(names(result.birds)[0], "Northern Cardinal")
        self.assertEqual(search("eagel", SHARES).corrected, "eagle")

    def test_nothing_close_finds_nothing(self):
        result = search("zzzz", SHARES)
        self.assertEqual((result.birds, result.corrected), ([], ""))
        self.assertEqual(search("   ", SHARES).birds, [])

    def test_a_filter_keeps_only_the_birds_it_passes(self):
        found = self.find("crane", keep=lambda b: has_map(national_share(b, SHARES)))
        self.assertEqual(found, ["Sandhill Crane", "Whooping Crane"])

    def test_without_shares_ties_go_alphabetically(self):
        found = names(search("crane").birds)
        self.assertEqual(found, sorted(found))


class BrowseTests(SimpleTestCase):
    def test_most_reported_first_then_birds_without_data_alphabetically(self):
        raptors = [b for b in most_reported(SHARES) if b.group == "raptor"]
        self.assertEqual(names(raptors)[:3], ["Red-tailed Hawk", "Great Horned Owl", "Barred Owl"])
        rest = names(raptors)[raptors.index(bird("Crane Hawk")) + 1:]
        self.assertEqual(rest, sorted(rest))

    def test_every_bird_is_listed(self):
        self.assertEqual(len(most_reported(SHARES)), len(all_birds()))
        self.assertEqual(names(most_reported(SHARES))[0], "Northern Cardinal")
