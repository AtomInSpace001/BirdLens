"""A trip's plan (birds/trip_plan.py): which birds, at which hotspots, and when."""
from datetime import date, timedelta
from unittest import mock

from django.test import SimpleTestCase

from birds import trip_plan, views
from birds.services.solar import now_at
from birds.tests.helpers import SUN_TIMES
from sightings.services.time_of_day import PARTS

DAY = date(2027, 5, 14)
EAGLE, KNOT, WILLET, ROBIN = "Haliaeetus leucocephalus", "Calidris canutus", "Tringa semipalmata", "Turdus migratorius"
NAMES = {EAGLE: "Bald Eagle", KNOT: "Red Knot", WILLET: "Willet", ROBIN: "American Robin"}


def card(sci, recent=False, score=0.1, appeal="medium"):
    return {"scientific_name": sci, "common_name": NAMES[sci], "photo_url": "", "photo_credit": "",
            "expected_score": score, "photo_appeal": appeal, "has_recent": recent, "rarity_event": False,
            "last_seen_date": DAY if recent else None}


def spot(name, lat=38.94, lon=-74.96):
    return {"name": name, "lat": lat, "lon": lon}


def parts(best):
    """A bird's parts of the day, when it's reported most in one of them."""
    return {"area": "here", "season": "spring", "parts": [
        {"key": key, "label": label, "rate": 0.5 if key == best else 0.1, "thin": False} for key, label in PARTS]}


class PlanMixin:
    """build_plan on made-up birds, hotspots and checklists."""
    cards: list = []
    rates: dict = {}          # {scientific name: share of the checklists around there}
    hotspots: dict = {}       # {loc_id: spot(...)}
    checklists: dict = {}     # {loc_id: how many}
    reports: dict = {}        # {(loc_id, common name): how many of them}
    national: dict = {}
    times: dict = {}          # {common name: its best part of the day}
    weather: dict = {}

    def setUp(self):
        super().setUp()
        rates = {sci: {"rate": rate, "checklists": 500, "common_name": NAMES[sci]} for sci, rate in self.rates.items()}
        data = views._ScoredSpecies({}, {}, {}, rates, False, local_checklists=500)
        self.rates_at = mock.Mock(side_effect=lambda locs, names, wk: (
            {loc: n for loc, n in self.checklists.items() if loc in locs},
            {key: n for key, n in self.reports.items() if key[0] in locs and key[1] in names}))
        for target, stub in {
            "birds.views._score_species": {"return_value": data},
            "birds.views._ranked_cards": {"return_value": self.cards},
            "birds.views.get_taxonomy": {"return_value": {}},
            "birds.trip_plan.hotspot_names": {"return_value": self.hotspots},
            "birds.trip_plan.get_rates_at": {"new": self.rates_at},
            "birds.trip_plan.get_national_shares": {"return_value": self.national},
            "birds.trip_plan.get_time_of_day": {
                "side_effect": lambda lat, lon, names, day: next((parts(self.times[n]) for n in names if n in self.times), None)},
            "birds.trip_plan.get_sun_times": {"return_value": SUN_TIMES},
            "birds.trip_plan.get_weather": {"return_value": self.weather},
        }.items():
            patch = mock.patch(target, **stub)
            patch.start()
            self.addCleanup(patch.stop)

    def plan(self, wanted=(), done=(), days=1, radius=10, lat=38.94, name="", trip_places=()):
        return trip_plan.build_plan(lat, -74.96, radius, [DAY + timedelta(days=n) for n in range(days)],
                                    {sci: NAMES[sci] for sci in wanted}, set(done), name, trip_places)


def common(birds):
    return [b["common"] for b in birds]


class BirdsTests(PlanMixin, SimpleTestCase):
    cards = [card(ROBIN, score=0.6), card(WILLET, score=0.4), card(EAGLE, score=0.2), card(KNOT, score=0.15)]
    rates = {ROBIN: 0.6, WILLET: 0.4, EAGLE: 0.2, KNOT: 0.001}
    national = {"American Robin": 0.5, "Willet": 0.02, "Bald Eagle": 0.1, "Red Knot": 0.001}

    def test_wanted_birds_come_first_and_the_special_before_the_common(self):
        plan = self.plan(wanted=[EAGLE])
        self.assertEqual(common(plan["wanted"]), ["Bald Eagle"])
        # The robin is on more checklists, but it's everywhere; a Willet is worth the trip
        self.assertEqual(common(plan["others"]), ["Willet", "American Robin"])
        self.assertEqual(plan["others"][0]["special"], "20 times the US average")
        self.assertEqual(plan["others"][0]["share"], "40%")

    def test_birds_already_photographed_are_left_out(self):
        self.assertEqual(common(self.plan(done=[WILLET])["others"]), ["American Robin", "Bald Eagle"])

    def test_a_wanted_bird_that_is_hardly_reported_there_is_unlikely_whatever_its_score(self):
        plan = self.plan(wanted=[KNOT])
        self.assertEqual(plan["wanted"], [])
        self.assertEqual(plan["unlikely"], [{"sci": KNOT, "common": "Red Knot"}])
        self.assertNotIn("Red Knot", common(plan["others"]))

    def test_a_wanted_bird_not_in_the_search_at_all_is_unlikely(self):
        with mock.patch("birds.views._ranked_cards", return_value=[card(ROBIN)]):
            self.assertEqual(self.plan(wanted=[EAGLE])["unlikely"], [{"sci": EAGLE, "common": "Bald Eagle"}])


class SeenLatelyTests(PlanMixin, SimpleTestCase):
    cards = [card(KNOT, recent=True, score=0.1)]
    rates = {KNOT: 0.001}

    def test_a_bird_seen_there_lately_is_worth_going_for(self):
        bird = self.plan(wanted=[KNOT])["wanted"][0]
        self.assertEqual((bird["common"], bird["share"], bird["seen"]), ("Red Knot", "", "May 14"))


class PlacesTests(PlanMixin, SimpleTestCase):
    cards = [card(WILLET), card(KNOT), card(ROBIN)]
    rates = {WILLET: 0.2, KNOT: 0.01, ROBIN: 0.3}
    hotspots = {"L1": spot("Marsh Road", 38.95), "L2": spot("The Jetty", 38.99), "L3": spot("Town Park", 38.90),
                "L4": spot("Old Dump (no public access)", 38.97), "L5": spot("Far Beach", 39.40)}
    checklists = {"L1": 200, "L2": 100, "L3": 150, "L4": 900, "L5": 500}
    reports = {("L1", "Willet"): 160, ("L1", "American Robin"): 60, ("L2", "Red Knot"): 40, ("L2", "Willet"): 30,
               ("L3", "American Robin"): 90, ("L4", "Red Knot"): 900, ("L5", "Red Knot"): 250}
    times = {"Willet": "late", "Red Knot": "early"}

    def test_each_day_says_where_to_stand_and_the_plan_how_to_photograph_its_birds(self):
        plan = self.plan(wanted=[KNOT], days=2)
        for day in plan["days"]:
            self.assertIn("keep it behind you", day["advice"]["morning"])
            self.assertIn("ISO", day["advice"]["iso"])
        self.assertEqual({name for kind in plan["advice"]["kinds"] for name in kind["birds"]}, {"Willet", "Red Knot", "American Robin"})
        self.assertIn("kneel", plan["advice"]["bring"][0])

    def test_each_place_is_there_for_birds_the_others_miss(self):
        plan = self.plan(wanted=[KNOT])
        self.assertEqual([p["name"] for p in plan["places"]], ["Marsh Road", "The Jetty", "Town Park"])
        self.assertIsNone(plan["looked_miles"])
        jetty = plan["places"][1]
        self.assertEqual([(b["common"], b["share"], b["wanted"]) for b in jetty["birds"]],
                         [("Red Knot", "40%", True), ("Willet", "30%", False)])
        self.assertEqual(jetty["where"], "3 miles north")
        self.assertIn("destination=38.99,-74.96", jetty["maps_url"])

    def test_a_bird_scarce_around_there_is_likely_when_one_of_the_places_has_it(self):
        knot = self.plan(wanted=[KNOT])["wanted"][0]
        self.assertEqual(knot["place"]["name"], "The Jetty")
        self.assertEqual(knot["place"]["share"], "40%")

    def test_looks_further_out_when_there_are_too_few_hotspots(self):
        plan = self.plan(wanted=[KNOT], radius=2)
        self.assertEqual(plan["looked_miles"], 10)

    def test_the_days_are_at_the_shoot_with_the_birds_about_then(self):
        day = self.plan(wanted=[KNOT], name="Cape May Point")["days"][0]
        self.assertEqual(day["morning"]["place"]["name"], "Cape May Point")   # not a suggested place
        self.assertEqual(day["evening"]["place"]["name"], "Cape May Point")
        self.assertIn("Red Knot", day["morning"]["birds"])                    # knots are early birds here
        self.assertEqual(day["evening"]["birds"][0], "Willet")                # and Willets late ones
        self.assertEqual(day["sun"]["sunrise"], "7:05 AM")

    def test_a_shoot_for_evenings_plans_no_mornings(self):
        self.weather = {"cloud_cover": 10, "weather_code": 0, "wind_mph": 5, "wind_degrees": 0, "rain_prob": 0, "temperature_f": 60,
                        "photo_quality": "Good", "photo_part": "morning", "photo_parts": {"morning": "Good", "evening": "Poor"}}
        with mock.patch("birds.trip_plan.get_weather", return_value=self.weather):
            both, evenings = (trip_plan.build_plan(38.94, -74.96, 10, [DAY], {KNOT: "Red Knot"}, set(), "Cape May Point", (), parts)
                              for parts in (("morning", "evening"), ("evening",)))
        day = evenings["days"][0]
        self.assertNotIn("morning", day)
        self.assertEqual(day["evening"]["birds"], both["days"][0]["evening"]["birds"])
        # The forecast's rating is the evening's own
        self.assertEqual((day["weather"]["photo_quality"], day["weather"]["photo_part"]), ("Poor", ""))
        self.assertEqual(both["days"][0]["weather"]["photo_part"], "morning")

    def test_an_outing_much_better_for_the_birds_is_worth_saying(self):
        def better(morning, evening):
            return trip_plan._better_outing({"morning": (morning, []), "evening": (evening, [])})
        self.assertEqual([better(1.5, 1), better(1, 2.5), better(1.3, 1), better(0, 0), better(1, 0)],
                         ["morning", "evening", "", "", "morning"])
        self.assertEqual(trip_plan._better_outing(None), "")

    def test_every_day_of_a_shoot_is_at_its_own_place(self):
        days = self.plan(wanted=[KNOT], days=3, name="Cape May Point")["days"]
        self.assertEqual({d[part]["place"]["name"] for d in days for part in ("morning", "evening")}, {"Cape May Point"})

    def test_a_shoot_away_from_any_hotspot_counts_the_checklists_of_all_within_its_radius(self):
        here = self.plan(wanted=[KNOT])["here"]
        # Marsh Road, The Jetty and Town Park: the closed one and the one 30 miles off are left out
        self.assertEqual((here["checklists"], here["hotspots"], here["ebird_url"]), (450, 3, ""))
        self.assertEqual([(b["common"], b["share"]) for b in here["birds"]],
                         [("Red Knot", "9%"), ("Willet", "42%"), ("American Robin", "33%")])

    def test_a_shoot_at_a_hotspot_is_that_hotspot_and_it_is_not_suggested_again(self):
        plan = self.plan(wanted=[KNOT], lat=38.95, name="Marsh Road", trip_places=[("Marsh Road", 38.95, -74.96)])
        here = plan["here"]
        self.assertEqual((here["checklists"], here["hotspots"]), (200, 0))
        self.assertTrue(here["ebird_url"].endswith("/hotspot/L1"))
        self.assertEqual([(b["common"], b["share"]) for b in here["birds"]], [("Willet", "80%"), ("American Robin", "30%")])
        self.assertNotIn("Marsh Road", [p["name"] for p in plan["places"]])
        self.assertEqual({d[part]["place"]["name"] for d in plan["days"] for part in ("morning", "evening")},
                         {"Marsh Road"})

    def test_a_hotspot_another_shoot_of_the_trip_goes_to_is_not_suggested(self):
        plan = self.plan(wanted=[KNOT], trip_places=[("Somewhere", 38.94, -74.96), ("The Jetty", 38.99, -74.96)])
        # Two others within 10 miles are too few, so it looks further out
        self.assertEqual(([p["name"] for p in plan["places"]], plan["looked_miles"]), (["Marsh Road", "Town Park", "Far Beach"], 50))
        self.assertEqual(plan["here"]["hotspots"], 3)    # the shoot itself is still the area around it

    def test_a_town_a_little_way_from_a_hotspot_is_not_at_it(self):
        self.assertEqual(self.plan(lat=38.952, name="Cape May")["here"]["hotspots"], 3)

    def test_a_shoot_is_at_a_hotspot_of_its_name_a_little_way_off(self):
        plan = self.plan(lat=38.96, name="marsh road ", trip_places=[("marsh road ", 38.96, -74.96)])
        self.assertTrue(plan["here"]["ebird_url"].endswith("/hotspot/L1"))
        self.assertNotIn("Marsh Road", [p["name"] for p in plan["places"]])

    def test_birds_ebird_hides_are_tied_to_no_place(self):
        with mock.patch("birds.views._is_sensitive", side_effect=lambda names: "Red Knot" in names):
            plan = self.plan(wanted=[KNOT])
        self.assertNotIn("Red Knot", [b["common"] for p in plan["places"] for b in p["birds"]])
        self.assertNotIn("Red Knot", [b["common"] for b in plan["here"]["birds"]])
        self.assertTrue(all("Red Knot" not in call.args[1] for call in self.rates_at.call_args_list))


class NoPlacesTests(PlanMixin, SimpleTestCase):
    cards = [card(WILLET)]
    rates = {WILLET: 0.2}
    weather = {"cloud_cover": 85, "weather_code": 3, "wind_mph": 5, "wind_degrees": 0, "rain_prob": 10, "temperature_f": 60}

    def test_no_hotspots_with_checklists_still_plans_the_days(self):
        self.hotspots = {"L1": spot("Marsh Road")}
        with mock.patch("birds.trip_plan.hotspot_names", return_value=self.hotspots):
            plan = self.plan()
        self.assertEqual((plan["places"], plan["looked_miles"]), ([], 50))
        self.assertNotIn("morning", plan["days"][0])
        self.assertEqual(plan["days"][0]["sun"]["sunset"], "4:37 PM")
        with mock.patch("birds.trip_plan.hotspot_names", return_value=self.hotspots):
            day = self.plan(name="Somewhere quiet")["days"][0]
        self.assertEqual((day["morning"]["place"]["name"], day["morning"]["birds"]), ("Somewhere quiet", []))

    def test_no_hotspot_data_at_all(self):
        for target in ("birds.trip_plan.hotspot_names", "birds.trip_plan.get_rates_at"):
            with self.subTest(target), mock.patch(target, return_value=None):
                self.assertEqual(self.plan()["places"], [])

    def test_the_weather_says_what_it_does_to_the_light(self):
        self.assertTrue(self.plan()["days"][0]["light"].startswith("All day: "))

    def test_a_thunderstorm_says_stay_indoors_not_where_to_stand(self):
        self.weather = {**self.weather, "weather_code": 95}
        with mock.patch("birds.trip_plan.get_weather", return_value=self.weather):
            day = self.plan()["days"][0]
        self.assertIn("stay indoors", day["light"])
        self.assertEqual(day["advice"], {})


class ForecastTests(PlanMixin, SimpleTestCase):
    cards = [card(WILLET)]

    def test_says_when_the_forecast_starts_only_for_days_beyond_it(self):
        today = now_at(38.9, -74.9).date()
        near, far = trip_plan._days([today + timedelta(days=6), today + timedelta(days=7)], None, [], 38.9, -74.9)
        self.assertEqual(near["forecast_from"], "")
        self.assertEqual(far["forecast_from"], trip_plan.month_day(today + timedelta(days=1)))
