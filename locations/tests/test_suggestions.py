"""Places suggested while someone types: LeBird's own list of US states,
counties and towns, plus eBird hotspots where the local data is installed.
Nothing outside is asked."""
from django.test import SimpleTestCase
from django.urls import reverse

from core.geo import STATES, distance_km
from core.testing import DataFolderMixin, write_parquet
from locations.services import places
from locations.services.places import named_exactly, suggest, us_places
from sightings.services import best_places


def names(query):
    return [p["display_name"] for p in suggest(query)]


class TownSuggestionTests(DataFolderMixin, SimpleTestCase):
    def setUp(self):
        super().setUp()
        self.start_clean(best_places, _names=None, _names_key=None)
        self.start_clean(places, _hotspots=[], _hotspots_from=None)

    def test_a_few_letters_find_a_town(self):
        self.assertIn("Duvall, Washington", names("duval"))
        self.assertEqual(names("duvall wa"), ["Duvall, Washington"])
        self.assertEqual(names("Duvall, Washington"), ["Duvall, Washington"])

    def test_the_biggest_come_first(self):
        self.assertEqual(names("portland")[:2], ["Portland, Oregon", "Portland, Maine"])

    def test_names_that_start_as_typed_come_first(self):
        found = names("san francisco")
        self.assertIn("San Francisco, California", found[:2])
        self.assertLess(found.index("San Francisco, California"), found.index("South San Francisco, California"))

    def test_states_and_counties_say_what_they_are(self):
        # A bird's page widens its circle for these
        kinds = {p["display_name"]: p["kind"] for p in suggest("king county")}
        self.assertEqual(kinds["King County, Washington"], "county")
        self.assertEqual(suggest("orego")[0]["kind"], "state")

    def test_spelling_doesnt_have_to_match(self):
        for typed in ("saint louis mo", "st. louis mo", "St Louis, Missouri"):
            self.assertIn("St. Louis, Missouri", names(typed), typed)
        self.assertIn("Fort Collins, Colorado", names("ft collins"))
        self.assertIn("Coeur d'Alene, Idaho", names("coeur dalene"))

    def test_each_word_starts_a_word_and_the_first_is_in_the_name(self):
        self.assertEqual(names("uvall"), [])
        self.assertNotIn("Duvall, Washington", names("washington duv"))

    def test_towns_with_the_same_name_give_their_county(self):
        found = names("st johns az")
        self.assertEqual(len(found), len(set(found)))
        self.assertIn("St. Johns, Apache County, Arizona", found)

    def test_addresses_and_nothing_at_all_suggest_nothing(self):
        for typed in ("", "   ", "!?", "98019", "123 main st seattle"):
            self.assertEqual(suggest(typed), [], typed)

    def test_the_list_is_whole_and_in_the_right_places(self):
        found = {}
        for p in us_places():
            found.setdefault(p.kind, []).append(p)
        self.assertEqual(len(found["state"]), len([s for s in STATES if s != "DC"]))
        self.assertGreater(len(found["county"]), 3000)
        self.assertGreater(len(found["city"]), 30000)
        for title, lat, lon in (("Seattle, Washington", 47.61, -122.33), ("Miami, Florida", 25.76, -80.19),
                                ("San Francisco, California", 37.77, -122.42), ("Anchorage, Alaska", 61.22, -149.9)):
            town, = [p for p in found["city"] if p.title == title]
            self.assertLess(distance_km(town.lat, town.lon, lat, lon), 12, title)

    def test_an_exact_name_needs_no_look_up(self):
        for typed in ("Duvall, WA", "duvall washington", "  DUVALL , wa"):
            self.assertEqual(named_exactly(typed)["display_name"], "Duvall, Washington", typed)
        # Not without its state, nor when two places share both
        for typed in ("Duvall", "St. Johns, AZ", "12 Main St, Duvall, WA", ""):
            self.assertIsNone(named_exactly(typed), typed)


class HotspotSuggestionTests(DataFolderMixin, SimpleTestCase):
    def setUp(self):
        super().setUp()
        self.start_clean(best_places, _names=None, _names_key=None)
        self.start_clean(places, _hotspots=[], _hotspots_from=None)
        write_parquet(self.data_dir / best_places.NAMES_FILE,
                      "loc_id VARCHAR, name VARCHAR, state_code VARCHAR, lat DOUBLE, lon DOUBLE",
                      [("L1", "Magee Marsh--Boardwalk", "US-OH", 41.63, -83.19),
                       ("L2", "Magee Marsh", "US-OH", 41.61, -83.2),
                       ("L3", "Magee Ranch (private)", "US-OH", 41.6, -83.2),
                       ("L4", "Magee Pond", "US-OH", 41.5, -83.2), ("L5", "Magee Point", "US-OH", 41.5, -83.1),
                       ("L6", "Magee River Overlook", "US-OH", 41.5, -83.0)])

    def test_parks_come_from_the_hotspots_after_the_towns(self):
        found = suggest("magee")
        self.assertEqual(found[0]["display_name"], "Magee, Mississippi")
        self.assertEqual([p["display_name"] for p in found if p["kind"] == "hotspot"],
                         ["Magee Pond, Ohio", "Magee Marsh, Ohio", "Magee Point, Ohio"])   # three, the shortest names

    def test_those_the_public_cant_visit_are_left_out(self):
        self.assertEqual(suggest("magee ranch"), [])

    def test_without_the_local_data_towns_are_still_suggested(self):
        (self.data_dir / best_places.NAMES_FILE).unlink()
        self.assertEqual([p["kind"] for p in suggest("magee")], ["city"])


class SuggestViewTests(DataFolderMixin, SimpleTestCase):
    url = reverse("locations:suggest")

    def test_answers_with_places(self):
        answer = self.client.get(self.url, {"q": "duvall wa"}).json()
        place, = answer["results"]
        self.assertEqual((place["display_name"], place["kind"]), ("Duvall, Washington", "city"))
        self.assertAlmostEqual(place["lat"], 47.74, places=1)

    def test_odd_queries_are_just_empty(self):
        for params in ({}, {"q": ""}, {"q": "z" * 5000}):
            response = self.client.get(self.url, params)
            self.assertEqual((response.status_code, response.json()), (200, {"results": []}))

    def test_only_accepts_get(self):
        self.assertEqual(self.client.post(self.url).status_code, 405)
