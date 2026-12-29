"""Bird first, when it matters (birds/ethics.py): nesting seasons, leks and rare birds."""
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from birds import ethics, views
from birds.utils import us_families

from .helpers import StubbedSourcesMixin, ebird_record, inat_result

MAY, JULY, DECEMBER, JANUARY = date(2027, 5, 10), date(2027, 7, 20), date(2026, 12, 20), date(2027, 1, 10)


def bird(common, sci):
    return {"common": common, "sci": sci}


ROBIN, TERN = bird("American Robin", "Turdus migratorius"), bird("Least Tern", "Sternula antillarum")
EGRET, GROUSE = bird("Great Egret", "Ardea alba"), bird("Greater Sage-Grouse", "Centrocercus urophasianus")
DUNLIN, ANNAS = bird("Dunlin", "Calidris alpina"), bird("Anna's Hummingbird", "Calypte anna")


def always(common, sci):
    return True


class DataTests(SimpleTestCase):
    def test_every_bird_and_family_listed_is_a_us_one_with_real_months(self):
        data = json.loads((Path(ethics.__file__).parent / "data" / "bird_ethics.json").read_text(encoding="utf-8"))
        us = {sci: common for family in us_families().values() for common, sci in family["species"]}
        nesting = data["nesting"]
        self.assertLessEqual(set(nesting["families"]), set(us_families()))
        for months in [*nesting["families"].values(), *nesting["birds"].values()]:
            self.assertTrue({months["from"], months["to"]} <= set(range(1, 13)), months)
        listed = [(sci, b["name"]) for sci, b in nesting["birds"].items()]
        for way in ("beach", "colonies", "leks"):
            listed += data[way].items()
        for sci, common in listed:
            with self.subTest(common):
                self.assertEqual(us.get(sci), common)
        self.assertFalse(set(data["beach"]) & set(data["colonies"]))

    def test_birds_that_nest_together_or_on_beaches_all_have_a_season(self):
        data = ethics._data()
        for name in data["beach"] | data["colonies"] | data["leks"]:
            with self.subTest(name):
                self.assertIsNotNone(ethics._nesting(name, name)[0])


class ForBirdTests(SimpleTestCase):
    def lines(self, b, day, **kwargs):
        return ethics.for_bird(b["common"], b["sci"], day, **kwargs)

    def test_says_when_its_family_nests_only_in_that_season(self):
        self.assertEqual(self.lines(ROBIN, MAY), [
            "Nesting season: birds in the American Robin's family nest from April to July across much of the US. "
            "If adults call, circle you or don't come back to the nest, you're too close."])
        self.assertEqual(self.lines(ROBIN, DECEMBER), [])

    def test_early_nesters_keep_their_own_time_over_new_year(self):
        for day in (DECEMBER, JANUARY, MAY):
            with self.subTest(day):
                self.assertIn("the Anna's Hummingbird nests from December to June along the West Coast", self.lines(ANNAS, day)[0])
        self.assertEqual(self.lines(ANNAS, JULY), [])

    def test_beach_and_colony_nesters_have_their_own_advice(self):
        self.assertIn("nests on open beaches", self.lines(TERN, MAY)[0])
        self.assertIn("nests in colonies", self.lines(EGRET, MAY)[0])

    def test_grouse_on_leks_in_spring(self):
        lek, nest = self.lines(GROUSE, MAY)
        self.assertIn("arrive at least an hour before sunrise, and leave after the birds do", lek)
        self.assertIn("Nesting season", nest)
        self.assertNotIn("Lek", " ".join(self.lines(GROUSE, JULY)))

    def test_not_where_it_only_passes_through(self):
        self.assertEqual(self.lines(ROBIN, MAY, nests_here=lambda common, sci: False), [])

    def test_by_a_scientific_name_that_isnt_ebirds(self):
        self.assertIn("nests on open beaches", ethics.for_bird("Least Tern", "Sterna antillarum", MAY)[0])


class ForBirdsTests(SimpleTestCase):
    def test_groups_the_birds_in_season_by_how_they_nest(self):
        found = ethics.for_birds([ROBIN, EGRET, TERN, GROUSE], [MAY], always)
        self.assertEqual([(f["about"], f["birds"]) for f in found], [
            ("Grouse on their leks", ["Greater Sage-Grouse"]), ("Beach nesters", ["Least Tern"]),
            ("Colony nesters", ["Great Egret"]), ("In nesting season", ["American Robin"])])
        self.assertEqual(ethics.for_birds([ROBIN, EGRET, TERN, GROUSE], [DECEMBER], always), [])

    def test_any_of_a_trips_days_will_do(self):
        self.assertTrue(ethics.for_birds([ROBIN], [date(2027, 3, 31), date(2027, 4, 1)], always))

    def test_many_birds_are_four_names_and_a_count(self):
        found = ethics.for_birds([bird(f"Robin {n}", "Turdus migratorius") for n in range(6)], [MAY], always)
        self.assertEqual((len(found[0]["birds"]), found[0]["more"]), (4, 2))


SPARROW, OSPREY = ("Zonotrichia albicollis", "White-throated Sparrow"), ("Pandion haliaetus", "Osprey")
CAPE_MAY = {"lat": "38.935", "lon": "-74.906", "display_name": "Cape May, New Jersey", "radius": "5", "target_date": "2027-04-20"}


def rate(share, checklists=900):
    return {"rate": share, "checklists": checklists}


class PagesTests(StubbedSourcesMixin, TestCase):
    """In April, at a place where the Osprey stays for the summer and the sparrow doesn't."""
    inat_all = [inat_result(*SPARROW, count=90, taxon_id=1), inat_result(*OSPREY, count=80, taxon_id=2),
                inat_result(DUNLIN["sci"], "Dunlin", count=70, taxon_id=3)]
    inat_season = inat_all
    taxonomy = {SPARROW[1]: SPARROW[0], OSPREY[1]: OSPREY[0], "Dunlin": DUNLIN["sci"]}
    local_checklists = 900

    def setUp(self):
        super().setUp()
        self.mocks["get_local_rates"].side_effect = lambda lat, lon, km, day: (
            {SPARROW[1]: rate(.002), OSPREY[1]: rate(.4), "Dunlin": rate(.05)} if day.month == 6
            else {SPARROW[1]: rate(.34), OSPREY[1]: rate(.5), "Dunlin": rate(.11)})

    def results(self, **search):
        return self.client.get(reverse("birds:birds_data"), {**CAPE_MAY, **search}).json()["bird_first"]

    def page(self, sci, **search):
        return self.client.get(reverse("birds:species_detail", args=[sci]), {**CAPE_MAY, **search})

    def test_the_results_name_only_the_birds_that_stay_to_nest(self):
        html = self.results()
        self.assertIn("Bird first now", html)
        self.assertIn("Osprey", html)
        self.assertNotIn("White-throated Sparrow", html)
        self.assertNotIn("Dunlin", self.results(target_date="2027-05-15"))   # on its way to the Arctic
        self.assertEqual(self.results(target_date="2026-11-15").strip(), "")

    def test_a_birds_page_says_so_only_where_it_stays(self):
        self.assertContains(self.page(OSPREY[0]), "Nesting season: birds in the Osprey&#x27;s family nest from April to August")
        self.assertNotContains(self.page(SPARROW[0]), "Nesting season")
        self.assertNotContains(self.page(OSPREY[0], target_date="2026-11-15"), "Nesting season")

    def test_without_past_checklists_every_bird_in_season_counts_but_arctic_ones(self):
        self.mocks["get_local_checklists"].return_value = None
        html = self.results(target_date="2027-05-15")
        self.assertIn("White-throated Sparrow", html)
        self.assertNotIn("Dunlin", html)
        self.assertIn("Dunlin", self.results(target_date="2027-06-05", lat="70.2", lon="-148.5"))   # in Alaska


    def test_a_beach_nester_counts_though_far_down_the_list(self):
        cards = [{"scientific_name": sci, "common_name": common} for sci, common in (OSPREY, (TERN["sci"], "Least Tern"), SPARROW)]
        birds = [bird(OSPREY[1], OSPREY[0])]
        data = SimpleNamespace(local_rates={TERN["sci"]: rate(.02), SPARROW[0]: rate(.3)})
        around = 38.9, -74.9, 16, 2027
        self.assertEqual([b["common"] for b in views._need_room(cards, birds, data, *around)], ["Osprey", "Least Tern"])
        data.local_rates[TERN["sci"]] = rate(.01)   # hardly ever there
        self.assertEqual(views._need_room(cards, birds, data, *around), birds)

    def test_sage_grouse_missing_from_the_data_in_lek_season_count_by_august(self):
        sci = views.MISSING_ON_LEKS
        cards = [{"scientific_name": sci, "common_name": "Greater Sage-Grouse"}]
        data = SimpleNamespace(local_rates={sci: rate(0)})   # April's
        for august, checklists, found in ((.036, 400, 1), (.001, 400, 0), (.036, 10, 0)):
            with (self.subTest(august=august, checklists=checklists),
                  patch.object(views, "_local_checklists", return_value=checklists),
                  patch.object(views, "_local_rates_by_scientific_name", return_value={sci: rate(august)})):
                self.assertEqual(len(views._need_room(cards, [], data, 40.7, -106.3, 32, 2027)), found)


class RareBirdTests(StubbedSourcesMixin, TestCase):
    ebird_records = [ebird_record("Rara avis", "Rare Visitor", days_ago=1)]
    local_rates = {"Rare Visitor": rate(0)}
    taxonomy = {"Rare Visitor": "Rara avis"}

    def test_a_rare_bird_asks_for_room(self):
        search = {**CAPE_MAY, "target_date": date.today().isoformat()}
        page = self.client.get(reverse("birds:species_detail", args=["Rara avis"]), search)
        self.assertTrue(page.context["rarity_event"])
        self.assertContains(page, ethics.RARE)
        self.assertContains(self.client.get(reverse("birds:results"), search), "keep to paths and off private land")
