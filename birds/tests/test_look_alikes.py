"""Birds that look alike: the built list, how it's built, the bird page's section,
the Compare page and Sight ID's wrong answers."""
import io
import json
import tempfile
from pathlib import Path
from unittest import mock
from urllib.parse import quote

import numpy as np
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from PIL import Image

from birds import look_alikes as module
from birds.directory import by_scientific_name
from birds.field_guide import get_field_notes
from birds.look_alikes import LOOK_ALIKES_PATH, look_alikes
from birds.management.commands import build_look_alikes as build
from birds.tests.helpers import StubbedSourcesMixin, assert_inline_scripts_parse
from birds.utils import inat_taxa
from core.lookups import ServiceBusy

COOPERS, SHARPIE, GOSHAWK, REDTAIL = "Astur cooperii", "Accipiter striatus", "Astur atricapillus", "Buteo jamaicensis"
GREAT_GRAY = "Strix nebulosa"
PLACE = {"lat": "47.742", "lon": "-121.985", "display_name": "Duvall, Washington", "radius": "10", "target_date": "2027-01-09"}
KNOWN_PAIRS = [
    ("Cooper's Hawk", "Sharp-shinned Hawk"), ("Downy Woodpecker", "Hairy Woodpecker"),
    ("Greater Yellowlegs", "Lesser Yellowlegs"), ("Greater Scaup", "Lesser Scaup"),
    ("American Crow", "Common Raven"), ("Western Grebe", "Clark's Grebe"), ("House Finch", "Purple Finch"),
    ("Black-capped Chickadee", "Carolina Chickadee"), ("Willow Flycatcher", "Alder Flycatcher"),
    ("Long-billed Dowitcher", "Short-billed Dowitcher"), ("Snow Goose", "Ross's Goose"), ("Killdeer", "Semipalmated Plover"),
    ("Red-tailed Hawk", "Red-shouldered Hawk"), ("Yellow-billed Cuckoo", "Black-billed Cuckoo"),
    # Added by hand: people confuse them for more than their looks in photos
    ("Osprey", "Bald Eagle"), ("Northern Mockingbird", "Loggerhead Shrike"), ("House Finch", "House Sparrow"),
]
# Alike only in where they're photographed
NOBODY_CONFUSES = [
    ("Killdeer", "Blue Jay"), ("Downy Woodpecker", "Blue Jay"), ("Clark's Grebe", "Royal Tern"),
    ("Northern Cardinal", "Mourning Dove"), ("Bald Eagle", "Great Blue Heron"), ("Mallard", "Killdeer"),
]


def photo(n: int, credit: str) -> dict:
    return {"photo_url": f"https://static.inaturalist.org/photos/{n}/medium.jpg", "photo_credit": credit}


class TheListTests(SimpleTestCase):
    def test_birds_known_to_be_mixed_up_are_near_the_top_of_each_others_lists(self):
        by_name = {bird.common_name: sci for sci, bird in by_scientific_name().items()}
        for pair in KNOWN_PAIRS:
            for bird, other in (pair, pair[::-1]):
                with self.subTest(bird=bird):
                    self.assertIn(by_name[other], look_alikes(by_name[bird])[:5])

    def test_birds_nobody_confuses_are_in_neithers_list(self):
        by_name = {bird.common_name: sci for sci, bird in by_scientific_name().items()}
        for pair in NOBODY_CONFUSES:
            for bird, other in (pair, pair[::-1]):
                with self.subTest(bird=bird):
                    self.assertNotIn(by_name[other], look_alikes(by_name[bird]))

    def test_every_name_is_a_us_bird_and_none_is_its_own(self):
        data = json.loads(LOOK_ALIKES_PATH.read_text(encoding="utf-8"))
        known = set(by_scientific_name())
        for sci, others in data["birds"].items():
            with self.subTest(bird=sci):
                self.assertLessEqual({sci, *others}, known)
                self.assertNotIn(sci, others)
                self.assertEqual(len(others), len(set(others)))
                self.assertLessEqual(len(others), build.NEAREST)
        for pair in data["add"] + data["remove"]:
            self.assertEqual(len(set(pair) & known), 2, pair)

    def test_corrections_work_both_ways(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "look_alikes.json"
            path.write_text(json.dumps({"add": [["a", "c"], ["e", "h"], ["f", "g"]], "remove": [["a", "b"]],
                                        "birds": {"a": ["b", "d"], "b": ["a", "d"], "d": ["a"],
                                                  "e": ["f", "g", "i", "h"], "f": ["g", "e"]}}), encoding="utf-8")
            with mock.patch.object(module, "LOOK_ALIKES_PATH", path):
                module._data.cache_clear()
                self.addCleanup(module._data.cache_clear)
                self.assertEqual(look_alikes("a"), ("d", "c"))
                self.assertEqual(look_alikes("e"), ("f", "g", "h", "i"))   # up to third, the last the bird page shows
                self.assertEqual(look_alikes("f"), ("g", "e"))             # and no lower than it was
                self.assertEqual(look_alikes("b"), ("d",))
                self.assertEqual(look_alikes("c"), ("a",))
                self.assertEqual(look_alikes("nobody"), ())


class BuildTests(SimpleTestCase):
    def test_the_square_is_the_one_the_browser_frames(self):
        # Around the bird, a little larger than its box
        self.assertEqual(build.crop_square([100, 100, 200, 150], 1000, 800), (85, 60, 130))
        # Kept inside the photo
        self.assertEqual(build.crop_square([0, 0, 100, 100], 1000, 800), (0, 0, 130))
        # A bird filling a wide photo: the photo in the middle of the square
        self.assertEqual(build.crop_square([0, 0, 1000, 500], 1000, 500), (0, -250, 1000))

    def test_nearest_in_looks_come_first_and_the_rest_are_left_out(self):
        looks = {"crow": np.array([[1, 0, 0], [1, .1, 0]]), "raven": np.array([[1, .2, 0]]),
                 "egret": np.array([[0, 0, 1]]), "heron": np.array([[0, .2, 1]])}
        families = {"crow": "crows", "raven": "crows", "egret": "herons", "heron": "herons"}
        self.assertEqual(build.nearest(looks, families),
                         {"crow": ["raven"], "raven": ["crow"], "egret": ["heron"], "heron": ["egret"]})

    def test_birds_of_different_families_must_be_more_alike(self):
        def at(degrees):   # as alike as the cosine of the angle between them
            return np.array([[np.cos(np.radians(degrees)), np.sin(np.radians(degrees))]])
        looks = {"hawk": at(0), "eagle": at(60), "falcon": at(-55)}
        looks |= {f"unlike the {bird}": -look for bird, look in looks.items()}   # so the average is the middle
        families = dict.fromkeys(looks, "others") | {"hawk": "hawks", "eagle": "hawks", "falcon": "falcons"}
        found = build.nearest(looks, families)
        self.assertEqual(found["hawk"], ["eagle"])   # the falcon is nearer, but not near enough for another family
        same = build.nearest(looks, dict.fromkeys(looks, "all"))
        self.assertEqual(same["hawk"], ["falcon", "eagle"])

    def jpeg(self) -> bytes:
        out = io.BytesIO()
        Image.new("RGB", (500, 400), "gray").save(out, "JPEG")
        return out.getvalue()

    def test_a_photo_without_a_bird_is_left_out(self):
        with mock.patch.object(build.model, "find_birds", return_value=[]), \
                mock.patch.object(build.model, "embed") as embed:
            self.assertIsNone(build.summarise(self.jpeg()))
            self.assertIsNone(build.summarise(b"not a photo"))
        embed.assert_not_called()
        with mock.patch.object(build.model, "find_birds", return_value=[{"score": .9, "box": [0, 0, 100, 100]}]), \
                mock.patch.object(build.model, "embed", side_effect=lambda rgb: rgb.shape):
            self.assertEqual(build.summarise(self.jpeg()), (224, 224, 3))


class BuildCommandTests(SimpleTestCase):
    BIRDS = {"Corvidae": {"species": [["American Crow", "Corvus brachyrhynchos"], ["Common Raven", "Corvus corax"]]},
             "Ardeidae": {"species": [["Great Egret", "Ardea alba"]]}}
    LOOKS = {"Corvus brachyrhynchos": [1, 0], "Corvus corax": [1, .2], "Ardea alba": [0, 1]}

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work, self.out = Path(folder.name) / "work", Path(folder.name) / "look_alikes.json"
        self.asked = []
        taxa = {number: sci for sci, number in inat_taxa().items()}

        def chosen(ids, most):
            return {i: [{"photo_url": f"https://x/{taxa[i]}/{n}.jpg", "photo_credit": ""} for n in range(4)] for i in ids}

        def look(data):
            row = np.zeros(768)
            row[:2] = self.LOOKS[data.decode()]
            return row

        for target, name, kwargs in (
            (build, "us_families", {"return_value": self.BIRDS}), (build, "LOOK_ALIKES_PATH", {"new": self.out}),
            (build, "summarise", {"side_effect": look}), (build.model, "available", {"return_value": True}),
            (build.inaturalist, "fetch_usable_photos", {"side_effect": chosen}), (build, "API_GAP", {"new": 0}),
            (build, "LEAST_PER_BIRD", {"new": 0}), (build, "RETRY_GAP", {"new": 0}),
        ):
            patcher = mock.patch.object(target, name, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def photo(self, url, **kwargs):
        self.asked.append(url)
        response = mock.MagicMock(content=url.split("/")[3].encode(), headers={"Content-Length": "9"})
        response.__enter__.return_value = response
        return response

    def run_it(self, ask=None, **options):
        with mock.patch.object(build, "ask", side_effect=ask or self.photo):
            call_command("build_look_alikes", work=self.work, stdout=io.StringIO(), **options)
        return json.loads(self.out.read_text(encoding="utf-8"))

    def test_it_writes_each_birds_nearest_and_keeps_the_corrections(self):
        built = self.run_it()
        self.assertEqual(built["birds"], {"Corvus corax": ["Corvus brachyrhynchos"], "Corvus brachyrhynchos": ["Corvus corax"],
                                          "Ardea alba": []})
        self.assertEqual((built["add"], built["remove"]), ([], []))
        self.assertEqual(len(self.asked), 12)

        built["remove"] = [["Corvus corax", "Ardea alba"]]
        self.out.write_text(json.dumps(built), encoding="utf-8")
        self.assertEqual(self.run_it()["remove"], [["Corvus corax", "Ardea alba"]])
        self.assertEqual(len(self.asked), 12)   # every bird's summaries were kept: no photo asked for twice

    def test_it_stops_when_inaturalist_wont_answer_and_carries_on_later(self):
        def refuse(url, **kwargs):
            if "alba" in url:
                raise ServiceBusy("left alone")
            return self.photo(url)
        with self.assertRaisesMessage(CommandError, "Run it again later to carry on"):
            self.run_it(ask=refuse)
        self.assertFalse((self.work / "Ardea alba.npy").exists())   # not taken for a bird without photos
        self.assertFalse(self.out.exists())
        self.assertEqual(len(self.run_it()["birds"]), 3)


class LookAlikesPageTests(StubbedSourcesMixin, TestCase):
    taxonomy = {"Cooper's Hawk": COOPERS, "Sharp-shinned Hawk": SHARPIE, "American Goshawk": GOSHAWK,
                "Red-tailed Hawk": REDTAIL, "Great Gray Owl": GREAT_GRAY}
    photo_lists = {inat_taxa()[SHARPIE]: [photo(1, "© Ann Lee (CC BY)")], inat_taxa()[COOPERS]: [photo(2, "© Bo Day (CC BY)")]}
    alike = (SHARPIE, GOSHAWK, REDTAIL, GREAT_GRAY)

    def setUp(self):
        super().setUp()
        patcher = mock.patch("birds.views.look_alikes", side_effect=lambda sci: tuple(b for b in self.alike if b != sci))
        patcher.start()
        self.addCleanup(patcher.stop)

    def rates(self, checklists=1000, **by_name):
        found = {name.replace("_", " "): {"rate": rate, "checklists": checklists} for name, rate in by_name.items()}
        return {{"Coopers": "Cooper's Hawk", "Sharpie": "Sharp-shinned Hawk", "Goshawk": "American Goshawk",
                 "Redtail": "Red-tailed Hawk"}[name]: value for name, value in found.items()}

    def page(self, sci=COOPERS, **query):
        return self.client.get(reverse("birds:species_detail", args=[sci]), query)

    def section(self, response) -> str:
        html = response.content.decode()
        self.assertIn('id="look-alikes"', html)
        return html.split('id="look-alikes"')[1].split("</section>")[0]


class BirdPageTests(LookAlikesPageTests):
    def test_with_a_place_only_those_likely_there_with_their_share(self):
        self.mocks["get_local_rates"].return_value = self.rates(Coopers=.08, Sharpie=.031, Goshawk=.001, Redtail=.4)
        response = self.page(**PLACE)
        found = response.context["look_alikes"]
        self.assertEqual([b["common_name"] for b in found["birds"]], ["Sharp-shinned Hawk", "Red-tailed Hawk"])
        section = self.section(response)
        self.assertIn("likely near Duvall, Washington at this time of year", section)
        self.assertIn("On 3% of checklists", section)
        self.assertIn("© Ann Lee (CC BY)", section)
        # Its page and Compare keep the place
        self.assertIn("lat=47.742", found["birds"][0]["url"])
        self.assertTrue(found["birds"][0]["compare_url"].startswith(
            f"/species/compare/{quote(COOPERS)}/{quote(SHARPIE)}/?lat=47.742"))
        self.assertEqual(self.client.get(found["birds"][0]["compare_url"]).status_code, 200)

    def test_with_none_likely_there_it_says_so_and_shows_the_nearest(self):
        self.mocks["get_local_rates"].return_value = self.rates(Coopers=.08, Sharpie=.001)
        response = self.page(**PLACE)
        self.assertEqual([b["scientific_name"] for b in response.context["look_alikes"]["birds"]], [SHARPIE, GOSHAWK, REDTAIL])
        section = self.section(response)
        self.assertIn("None of the birds most like it is likely near Duvall, Washington", section)
        self.assertNotIn("of checklists", section)

    def test_without_a_place_or_across_a_wide_area_the_nearest_anywhere(self):
        for query in ({}, {**PLACE, "area": "wide"}):
            with self.subTest(query=query):
                response = self.page(**query)
                self.assertEqual(len(response.context["look_alikes"]["birds"]), 3)
                self.assertIn("The birds most like it, anywhere in the US.", self.section(response))
                self.assertNotIn("lat=", response.context["look_alikes"]["birds"][0]["compare_url"])

    def test_the_birds_own_photos_are_asked_for_in_the_same_request(self):
        self.page()
        asked = self.mocks["get_photo_lists"].call_args_list
        self.assertEqual([set(call.args[0]) for call in asked], [{inat_taxa()[sci] for sci in (COOPERS, SHARPIE, GOSHAWK, REDTAIL)}])

    def test_one_bird_reads_as_one(self):
        self.alike = (SHARPIE,)
        self.assertIn("The bird most like it, anywhere in the US.", self.section(self.page()))
        self.mocks["get_local_rates"].return_value = self.rates(Coopers=.08, Sharpie=.031)
        self.assertIn("The bird most like it that is likely near Duvall, Washington", self.section(self.page(**PLACE)))
        self.mocks["get_local_rates"].return_value = self.rates(Coopers=.08, Sharpie=.001)
        self.assertIn("The bird most like it isn't likely near Duvall, Washington", self.section(self.page(**{**PLACE, "target_date": "2027-01-10"})))

    def test_without_a_place_those_regular_in_the_us_come_before_strays(self):
        self.mocks["get_national_shares"].return_value = {"Red-tailed Hawk": .1, "Sharp-shinned Hawk": .000001}
        names = [b["common_name"] for b in self.page().context["look_alikes"]["birds"]]
        # A bird eBird hides has no share, and is no stray
        self.assertEqual(names, ["Red-tailed Hawk", "Great Gray Owl", "Sharp-shinned Hawk"])

    def test_a_bird_with_none_known_can_still_be_compared(self):
        self.alike = ()
        section = self.section(self.page())
        self.assertIn("LeBird doesn't list a close look-alike for this bird.", section)
        self.assertIn("Compare Cooper&#x27;s Hawk with another bird", section)
        self.assertNotIn("Found by comparing", section)

    def test_a_bird_off_the_us_list_has_no_section(self):
        self.alike = ()
        self.assertNotContains(self.page("Corvus corone"), "Look-alikes")   # Carrion Crow


class ComparePageTests(LookAlikesPageTests):
    def compare(self, first=COOPERS, second=SHARPIE, **query):
        return self.client.get(reverse("birds:compare", args=[first, second]), query)

    def test_both_birds_with_how_likely_each_is_there(self):
        self.mocks["get_local_rates"].return_value = self.rates(Coopers=.08, Sharpie=.031)
        response = self.compare(**PLACE)
        self.assertContains(response, "Cooper&#x27;s Hawk or Sharp-shinned Hawk?")
        self.assertContains(response, "<strong>8%</strong> of checklists", html=False)
        self.assertContains(response, "<strong>3%</strong> of checklists", html=False)
        self.assertContains(response, "Cooper&#x27;s Hawk is about 3 times as likely as Sharp-shinned Hawk near Duvall, Washington at")
        self.assertContains(response, "within 10 miles of Duvall, Washington, in the weeks around January 9")
        self.assertContains(response, "© Bo Day (CC BY)")
        self.assertIn("lat=47.742", response.context["birds"][1]["url"])
        assert_inline_scripts_parse(self, response.content.decode())

    def test_what_holds_for_both_is_said_once(self):
        notes = {n["label"]: n["same"] for n in self.compare().context["notes"]}
        self.assertTrue(notes["Where to look"])          # both are hawks
        self.assertContains(self.compare(), get_field_notes("Cooper's Hawk", COOPERS)["where_to_look"].split("'")[0], count=1)
        notes = {n["label"]: n["same"] for n in self.compare(second=GREAT_GRAY).context["notes"]}
        self.assertFalse(notes["Where to look"])

    def test_without_a_place_how_common_each_is_across_the_country(self):
        self.mocks["get_national_shares"].return_value = {"Cooper's Hawk": .05, "Sharp-shinned Hawk": .02}
        response = self.compare()
        self.assertContains(response, "On 5% of checklists")
        self.assertEqual(response.context["likelier"], "")
        self.assertContains(response, "across the lower 48 states and all year")

    def test_a_bird_ebird_hides_stays_hidden(self):
        self.mocks["get_local_rates"].return_value = self.rates(Coopers=.08)
        self.inat_all = []
        response = self.compare(second=GREAT_GRAY, **PLACE)
        self.assertEqual(response.context["birds"][1]["share_note"], "Hidden by eBird to protect it")
        self.assertEqual(response.context["likelier"], "")   # nothing said of it by comparison either

    def test_a_bird_nobody_reports_there(self):
        self.mocks["get_local_rates"].return_value = self.rates(Coopers=.08)
        response = self.compare(**PLACE)
        self.assertContains(response, "Not reported here at this time of year")
        self.assertContains(response, "Only Cooper&#x27;s Hawk is reported near Duvall, Washington")

    def test_only_two_different_us_birds(self):
        for first, second in ((COOPERS, COOPERS), (COOPERS, "Homo sapiens"), ("Pica pica x", SHARPIE)):
            for name in ("birds:compare", "birds:compare_sounds"):
                self.assertEqual(self.client.get(reverse(name, args=[first, second])).status_code, 404)

    def test_each_birds_first_recording(self):
        def sounds(sci):
            return {"source": "iNaturalist", "sounds": [{"file": f"{sci}-1"}, {"file": f"{sci}-2"}]} if sci == COOPERS else None
        self.mocks["get_sounds"].side_effect = sounds
        found = self.client.get(reverse("birds:compare_sounds", args=[COOPERS, SHARPIE])).json()
        self.assertEqual(found, {"sounds": {COOPERS: {"file": f"{COOPERS}-1"}, SHARPIE: None}})


class CompareSearchTests(LookAlikesPageTests):
    """Any bird can be looked up, to put beside the one a page is about."""

    def find(self, first=COOPERS, **query):
        return self.client.get(reverse("birds:compare_find", args=[first]), query)

    def test_birds_that_match_link_to_compare_and_keep_the_place(self):
        response = self.find(q="hawk", partial="1", junk="1", **PLACE)
        birds = response.context["birds"]
        self.assertEqual(len(birds), 6)
        self.assertNotIn("Cooper's Hawk", [bird["name"] for bird in birds])   # nothing to compare itself with
        self.assertTrue(birds[0]["url"].startswith(f"/species/compare/{quote(COOPERS)}/"))
        self.assertIn("lat=47.742", birds[0]["url"])
        self.assertIn("target_date=2027-01-09", birds[0]["url"])
        self.assertNotIn("junk", birds[0]["url"])
        self.assertContains(response, 'role="option" href=', count=6)
        self.assertNotIn("?", self.find(q="hawk", partial="1").context["birds"][0]["url"])

    def test_the_spelling_is_fixed_and_a_name_nobody_has_says_so(self):
        response = self.find(q="carinal", partial="1")
        self.assertContains(response, "No bird matches “carinal”. Birds that match “cardinal”:")
        self.assertIn("Northern Cardinal", [bird["name"] for bird in response.context["birds"]])
        response = self.find(q="<b>zzzz", partial="1")
        self.assertContains(response, "No bird matches “&lt;b&gt;zzzz”.")
        self.assertNotContains(response, "<a")

    def test_enter_opens_the_best_match(self):
        def to(bird):
            return reverse("birds:compare", args=[COOPERS, bird])
        response = self.find(q="bald eagle", **PLACE)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith(to("Haliaeetus leucocephalus") + "?lat=47.742"))
        self.assertRedirects(self.find(q="bald eagle"), to("Haliaeetus leucocephalus"), fetch_redirect_response=False)
        # No such name: the Birds page says so
        self.assertRedirects(self.find(q="zzzz", **PLACE), reverse("birds:bird_index") + "?q=zzzz", fetch_redirect_response=False)
        self.assertRedirects(self.find(), reverse("birds:bird_index"), fetch_redirect_response=False)

    def test_only_a_us_bird_can_be_compared(self):
        for first in ("Homo sapiens", "Corvus corone", "photo"):
            self.assertEqual(self.find(first, q="hawk").status_code, 404)

    def test_the_search_is_on_the_birds_page_and_on_compare_and_keeps_the_place(self):
        pages = {"the bird's page": lambda **query: self.page(**query),
                 "Compare": lambda **query: self.client.get(reverse("birds:compare", args=[COOPERS, SHARPIE]), query)}
        for name, page in pages.items():
            with self.subTest(name):
                html = page(**PLACE).content.decode()
                form = html.split('id="compare-search"')[1].split("</form>")[0]
                self.assertIn(f'action="/species/compare/{quote(COOPERS)}/"', form)
                self.assertIn('<input type="hidden" name="display_name" value="Duvall, Washington">', form)
                self.assertIn('<input type="hidden" name="target_date" value="2027-01-09">', form)
                self.assertIn("compare-search.js", html)
                for query in ({}, {**PLACE, "area": "wide"}):
                    form = page(**query).content.decode().split('id="compare-search"')[1].split("</form>")[0]
                    self.assertNotIn('type="hidden"', form)


class HowMuchLikelierTests(SimpleTestCase):
    def words(self, a, b):
        from birds.views import _likelier
        return _likelier({"common_name": "Crow", "rate": a}, {"common_name": "Raven", "rate": b}, "near Duvall")

    def test_the_words_match_the_rates(self):
        for a, b, words in (
            (.4, .38, "The two are about equally likely near Duvall at this time of year."),
            (.1, .15, "Raven is about one and a half times as likely as Crow near Duvall at this time of year."),
            (.2, .1, "Crow is about twice as likely as Raven near Duvall at this time of year."),
            (.05, .3, "Raven is about 6 times as likely as Crow near Duvall at this time of year."),
            (.5, .001, "Crow is over 20 times as likely as Raven near Duvall at this time of year."),
            (.5, 0, "Only Crow is reported near Duvall at this time of year."),
            (.004, .001, ""), (0, 0, ""), (None, .5, ""),
        ):
            with self.subTest(a=a, b=b):
                self.assertEqual(self.words(a, b), words)
