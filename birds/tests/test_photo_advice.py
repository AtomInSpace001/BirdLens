"""Photography advice (birds/photo_advice.py), on the results page and in a trip's plan."""
import json
from datetime import date
from pathlib import Path

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from birds import photo_advice
from birds.field_guide import get_field_notes
from birds.utils import us_families
from birds.tests.helpers import WEATHER

SEATTLE, WINTER = 47.6, date(2026, 12, 21)   # the low sun is southeast, then southwest
CLEAR = {**WEATHER, "cloud_cover": 5, "weather_code": 0, "wind_mph": 12}


def bird(sci, common, wanted=False):
    return {"sci": sci, "common": common, "wanted": wanted}


MALLARD, PINTAIL = bird("Anas platyrhynchos", "Mallard"), bird("Anas acuta", "Northern Pintail")
EAGLE, OSPREY = bird("Haliaeetus leucocephalus", "Bald Eagle"), bird("Pandion haliaetus", "Osprey")
ROBIN, WREN = bird("Turdus migratorius", "American Robin"), bird("Troglodytes pacificus", "Pacific Wren")


class WhereToStandTests(SimpleTestCase):
    def day(self, **weather):
        return photo_advice.for_day(SEATTLE, WINTER, {**CLEAR, **weather})

    def test_keeps_the_low_sun_behind_you(self):
        advice = self.day(wind_mph=3)
        self.assertEqual(advice["morning"], "The low sun is in the southeast: keep it behind you and face northwest.")
        self.assertEqual(advice["evening"], "The low sun is in the southwest: keep it behind you and face northeast.")

    def test_says_which_way_birds_will_fly(self):
        # They take off and land into the wind. In the morning you face northwest
        for wind, words in ((135, "behind you too"), (315, "in your face"), (45, "pass you to the right"),
                            (225, "pass you to the left")):
            with self.subTest(wind=wind):
                self.assertIn(words, self.day(wind_degrees=wind)["morning"])
        self.assertIn("The southeast wind is behind you too", self.day(wind_degrees=135)["morning"])

    def test_under_thick_cloud_or_rain_only_the_wind_matters(self):
        for weather in ({"cloud_cover": 85, "weather_code": 3}, {"cloud_cover": 80, "weather_code": 61}):
            advice = self.day(wind_degrees=180, **weather)
            self.assertEqual(set(advice), {"all_day", "iso"})
            self.assertIn("put the south wind behind you and face north", advice["all_day"])
        self.assertNotIn("wind", self.day(cloud_cover=85, wind_mph=2)["all_day"])
        # Any side will do for the light, so the background decides where to stand
        self.assertTrue(self.day(cloud_cover=85)["all_day"].startswith(
            "With no direct sun, the light is even from every side: when you find a bird, step left, right or lower"))

    def test_no_advice_for_standing_out_in_a_thunderstorm(self):
        self.assertEqual(self.day(weather_code=95), {})

    def test_a_day_without_a_forecast_still_has_the_sun(self):
        advice = photo_advice.for_day(SEATTLE, WINTER, {})
        self.assertIn("southeast", advice["morning"])
        self.assertNotIn("wind", advice["morning"])
        self.assertIn("four times that under thick cloud", advice["iso"])

    def test_a_polar_night_has_no_sun_to_stand_by(self):
        self.assertEqual(set(photo_advice.for_day(78.2, WINTER, {})), {"iso"})

    def test_more_cloud_needs_more_iso(self):
        expected = {5: "1600 early and late and 800", 60: "3200 early and late and 1600", 90: "6400 early and late and 3200"}
        for cloud, words in expected.items():
            self.assertIn(words, self.day(cloud_cover=cloud)["iso"])


class BirdsTests(SimpleTestCase):
    def test_one_entry_for_each_kind_in_the_field_notes_own_words(self):
        kinds = photo_advice.for_birds([ROBIN, MALLARD, PINTAIL])["kinds"]
        self.assertEqual([k["birds"] for k in kinds], [["Mallard", "Northern Pintail"], ["American Robin"]])
        self.assertEqual(kinds[0]["settings"], get_field_notes("Mallard", MALLARD["sci"])["settings"])

    def test_wanted_birds_come_first(self):
        kinds = photo_advice.for_birds([MALLARD, PINTAIL, {**ROBIN, "wanted": True}])["kinds"]
        self.assertEqual(kinds[0]["birds"], ["American Robin"])

    def test_the_rest_are_folded_away(self):
        advice = photo_advice.for_birds([MALLARD, EAGLE, OSPREY, ROBIN, WREN])
        self.assertEqual((len(advice["kinds"]), len(advice["more_kinds"])), (4, 1))
        html = render_to_string("partials/photo_advice_birds.html", advice)
        self.assertIn("Show 1 more kind of birds", html)
        self.assertIn("Show fewer", html)
        self.assertEqual(html.count("How to approach them"), 5)
        self.assertNotIn(">Osprey</p>\n    <p class=\"muted small\">Osprey", html)

    def test_a_shoot_puts_the_birds_photographers_seek_out_first(self):
        cards = [{"scientific_name": b["sci"], "common_name": b["common"], "photo_appeal": appeal}
                 for b, appeal in ((ROBIN, "low"), (MALLARD, "medium"), (EAGLE, "high"))]
        kinds = photo_advice.for_birds(photo_advice.shoot_subjects(cards))["kinds"]
        self.assertEqual(kinds[0]["birds"], ["Bald Eagle"])


class LightTests(SimpleTestCase):
    """The light a bird's feathers need (data/bird_light.json)."""

    def test_every_bird_in_the_lists_is_a_us_bird_in_one_list_only(self):
        us = {sci: common for family in us_families().values() for common, sci in family["species"]}
        path = Path(photo_advice.__file__).parent / "data" / "bird_light.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(set(data["tones"]) | {"dusk"}, set(photo_advice.TONES))
        listed = [pair for birds in data["tones"].values() for pair in birds.items()]
        self.assertEqual(len(listed), len({sci for sci, _ in listed}))
        for sci, common in [*listed, *data["by_day"].items()]:
            with self.subTest(common):
                self.assertEqual(us.get(sci), common)

    def test_each_tones_light(self):
        for common, sci, words in (
            ("Great Egret", "Ardea alba", "White feathers"), ("American Crow", "Corvus brachyrhynchos", "Dark feathers"),
            ("Bufflehead", "Bucephala albeola", "expose for the white"), ("Anna's Hummingbird", "Calypte anna", "strikes the feathers"),
            ("Great Horned Owl", "Bubo virginianus", "never use flash"), ("Common Nighthawk", "Chordeiles minor", "never use flash"),
            ("American Barn Owl", "Tyto furcata", "never use flash"),
            ("Snowy Owl", "Bubo scandiacus", "White feathers"), ("Burrowing Owl", "Athene cunicularia", "Forgiving"),
            ("American Robin", "Turdus migratorius", "Forgiving"), ("", "Nowhere avis", "Forgiving"),
            # iNaturalist's scientific name isn't eBird's
            ("American Herring Gull", "Larus argentatus smithsonianus", "White feathers"),
        ):
            with self.subTest(common):
                self.assertIn(words, photo_advice.light_for(common, sci))

    def test_the_numbers_are_the_camera_guides(self):
        guide = render_to_string("learn/camera-settings.html", {"article": {}})
        for numbers, tone in (("−0.3 to −1 stop", "white"), ("+1 stop or more", "dark")):
            self.assertIn(numbers, guide)
            self.assertIn(numbers, photo_advice.TONES[tone][1])

    def test_a_shoots_birds_by_tone_wanted_ones_first_mid_toned_left_out(self):
        crow, raven = bird("Corvus brachyrhynchos", "American Crow"), bird("Corvus corax", "Common Raven")
        egret = bird("Ardea alba", "Great Egret", wanted=True)
        tones = photo_advice.for_birds([ROBIN, crow, raven, egret])["tones"]
        self.assertEqual([(t["about"], t["birds"]) for t in tones],
                         [("White birds", ["Great Egret"]), ("Dark birds", ["American Crow", "Common Raven"])])
        html = render_to_string("partials/photo_advice_birds.html", photo_advice.for_birds([ROBIN, crow, egret]))
        self.assertIn("White feathers lose detail fast", html)
        self.assertNotIn("advice-tones", render_to_string("partials/photo_advice_birds.html", photo_advice.for_birds([ROBIN])))


class ToBringTests(SimpleTestCase):
    def bring(self, *birds, **weather):
        return " ".join(photo_advice.to_bring(list(birds), [{}, {**CLEAR, "temperature_f": 60, "rain_prob": 0, **weather}]))

    def test_each_thing_is_there_for_a_reason(self):
        self.assertEqual(self.bring(ROBIN), "")
        self.assertIn("kneel", self.bring(MALLARD))
        self.assertIn("beanbag", self.bring(EAGLE))
        self.assertIn("rain cover", self.bring(ROBIN, rain_prob=30))
        self.assertIn("rain cover", self.bring(ROBIN, weather_code=71))
        self.assertNotIn("rain cover", self.bring(ROBIN, weather_code=45))   # fog
        self.assertIn("batteries", self.bring(ROBIN, temperature_f=35))
        self.assertEqual(photo_advice.to_bring([ROBIN], [{}]), [])   # no forecast yet
