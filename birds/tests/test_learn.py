"""Learn: the guides, and the ear-training quiz built from a search's likely birds."""
import random
import re
from datetime import date
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from birds import learn, views

from .helpers import StubbedSourcesMixin, assert_inline_scripts_parse, ebird_record, inat_result

SEARCH = {
    "lat": "38.935",
    "lon": "-74.906",
    "display_name": "Cape May, New Jersey",
    "radius": "5",
    "target_date": date.today().isoformat(),
}


def sounds_for(sci):
    return {"source": "xeno-canto", "sounds": [{
        "label": "Song", "file": f"https://xeno-canto.org/{sci}/download", "page": "https://xeno-canto.org/1",
        "recordist": "Ann Recordist", "place": "Cape May", "catalogue": "XC1",
        "licence": "CC BY 4.0", "licence_url": "https://creativecommons.org/licenses/by/4.0/", "length": "0:20",
    }]}


class GuideTests(TestCase):
    def test_index_lists_every_guide_in_order(self):
        response = self.client.get(reverse("birds:learn"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        positions = [html.index(reverse("birds:learn_article", args=[a.slug])) for a in learn.ARTICLES]
        self.assertEqual(positions, sorted(positions))
        for article in learn.ARTICLES:
            self.assertContains(response, article.title)

    def test_every_guide_renders(self):
        for article in learn.ARTICLES:
            with self.subTest(article.slug):
                response = self.client.get(reverse("birds:learn_article", args=[article.slug]))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, f"<title>{article.title} — LeBird</title>", html=False)
                self.assertContains(response, f"{article.minutes} minute read")
                self.assertGreater(len(re.findall(r"<h2>", response.content.decode())), 3)

    def test_links_between_guides_all_work(self):
        for article in learn.ARTICLES:
            html = self.client.get(reverse("birds:learn_article", args=[article.slug])).content.decode()
            for path in set(re.findall(r'href="(/learn/[^"]*)"', html)):
                with self.subTest(article=article.slug, link=path):
                    self.assertEqual(self.client.get(path).status_code, 200)

    def test_guides_page_through_in_reading_order(self):
        first, last = learn.ARTICLES[0], learn.ARTICLES[-1]
        first_page = self.client.get(reverse("birds:learn_article", args=[first.slug]))
        self.assertNotContains(first_page, ">Previous<")
        self.assertContains(first_page, learn.ARTICLES[1].title)
        last_page = self.client.get(reverse("birds:learn_article", args=[last.slug]))
        self.assertNotContains(last_page, ">Next<")
        self.assertContains(last_page, learn.ARTICLES[-2].title)

    def test_unknown_guide_is_not_found(self):
        self.assertEqual(self.client.get("/learn/no-such-guide/").status_code, 404)

    def test_ethics_guide_points_to_its_sources(self):
        response = self.client.get(reverse("birds:learn_article", args=["ethics"]))
        self.assertContains(response, "https://www.aba.org/aba-code-of-birding-ethics/")
        self.assertContains(response, "https://www.audubon.org/get-outside/audubon-guide-ethical-bird-photography-and-videography")

    def test_learn_is_in_the_main_navigation(self):
        home = self.client.get(reverse("birds:home"))
        self.assertContains(home, f'href="{reverse("birds:learn")}"')
        guide = self.client.get(reverse("birds:learn_article", args=["light"])).content.decode()
        self.assertRegex(guide, r'href="/learn/" aria-current="page">Learn<')


# Twelve birds people record here, most first, plus a rare visitor seen this week
COMMON = [(f"Genus species{i}", f"Bird {i}") for i in range(1, 13)]
RARITY = ("Rara avis", "Rare Visitor")


class EarTrainingTests(StubbedSourcesMixin, TestCase):
    inat_all = [inat_result(sci, common, count=500 - 30 * i, taxon_id=i + 1) for i, (sci, common) in enumerate(COMMON)]
    inat_season = inat_all
    ebird_records = [ebird_record(*RARITY, days_ago=1)]

    def setUp(self):
        super().setUp()
        self.with_sounds = {sci for sci, _ in COMMON}
        self.mocks["get_sounds"].side_effect = lambda sci: sounds_for(sci) if sci in self.with_sounds else None

    def quiz(self, **params):
        response = self.client.get(reverse("birds:ear_training_data"), {**SEARCH, **params})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_quizzes_on_the_likeliest_birds_with_recordings_best_first(self):
        data = self.quiz()
        names = [b["common_name"] for b in data["birds"]]
        self.assertEqual(names, [common for _, common in COMMON][:learn.QUIZ_BIRDS])
        self.assertTrue(data["enough"])
        self.assertEqual(data["choices"], 4)
        self.assertEqual(data["birds"][0]["sounds"], sounds_for(COMMON[0][0])["sounds"])

    def test_birds_without_recordings_are_skipped(self):
        self.with_sounds -= {COMMON[0][0], COMMON[2][0]}
        names = [b["common_name"] for b in self.quiz()["birds"]]
        self.assertNotIn("Bird 1", names)
        self.assertNotIn("Bird 3", names)
        self.assertEqual(names[:2], ["Bird 2", "Bird 4"])

    def test_rare_visitors_are_left_out(self):
        self.with_sounds.add(RARITY[0])
        self.assertNotIn(RARITY[1], [b["common_name"] for b in self.quiz()["birds"]])

    def test_only_the_quizs_birds_are_looked_up(self):
        self.quiz(missed="Nowhere avis")
        asked = {call.args[0] for call in self.mocks["get_sounds"].call_args_list}
        self.assertLessEqual(len(asked), learn.QUIZ_CANDIDATES + learn.QUIZ_SEEN_CANDIDATES)
        self.assertNotIn(RARITY[0], asked)
        self.assertNotIn("Nowhere avis", asked)   # a missed bird that isn't one of this place's

    def test_each_bird_says_which_pool_it_is_from(self):
        data = self.quiz(missed=f"{COMMON[2][0]},{RARITY[0]}")
        self.assertEqual({b["pool"] for b in data["birds"]}, {"likely"})   # Bird 3 is one of the likeliest already
        self.assertEqual(len(data["birds"]), len(COMMON))

    def test_too_few_birds_with_recordings_is_not_a_quiz(self):
        self.with_sounds = {COMMON[0][0], COMMON[1][0], COMMON[2][0]}
        data = self.quiz()
        self.assertEqual(len(data["birds"]), 3)
        self.assertFalse(data["enough"])

    def test_a_failed_recording_lookup_only_loses_that_bird(self):
        def sounds(sci):
            if sci == COMMON[0][0]:
                raise RuntimeError("down")
            return sounds_for(sci)
        self.mocks["get_sounds"].side_effect = sounds
        self.assertEqual(self.quiz()["birds"][0]["common_name"], "Bird 2")

    def test_each_bird_links_to_its_page_for_the_same_search(self):
        bird = self.quiz()["birds"][0]
        url = urlsplit(bird["detail_url"])
        self.assertEqual(url.path, reverse("birds:species_detail", args=[COMMON[0][0]]))
        self.assertEqual(parse_qs(url.query)["display_name"], [SEARCH["display_name"]])
        self.assertEqual(parse_qs(url.query)["radius"], ["5"])

    def test_a_place_is_required(self):
        url = reverse("birds:ear_training_data")
        self.assertEqual(self.client.get(url).status_code, 400)
        self.assertEqual(self.client.get(url, {"lat": "north", "lon": "-74"}).status_code, 400)
        self.assertEqual(self.client.get(url, {"lat": "95", "lon": "-74"}).status_code, 400)

    def test_quiz_page_for_a_search(self):
        response = self.client.get(reverse("birds:ear_training"), SEARCH)
        self.assertContains(response, "Learn the sounds of Cape May, New Jersey")
        self.assertContains(response, "Back to birds near Cape May, New Jersey")
        self.assertContains(response, reverse("birds:ear_training_data"))
        self.assertContains(response, "Don't play them to call birds in")
        assert_inline_scripts_parse(self, response.content.decode())
        # The page shell is fast: birds and recordings load afterwards
        self.mocks["get_sounds"].assert_not_called()

    def test_quiz_page_without_a_place_asks_for_one(self):
        response = self.client.get(reverse("birds:ear_training"))
        # Its own picker: no need to plan a shoot first
        self.assertContains(response, 'id="place-input"')
        self.assertContains(response, 'data-radius="100"')
        self.assertContains(response, 'id="place-when"')
        self.assertContains(response, "All Learn guides")
        self.assertNotContains(response, 'id="change-place"')
        self.assertNotContains(response, reverse("birds:ear_training_data"))
        assert_inline_scripts_parse(self, response.content.decode())

    def test_the_picker_offers_this_week_then_eleven_months(self):
        months = views._quiz_months(date(2026, 12, 23))
        self.assertEqual(len(months), 12)
        self.assertEqual(months[0], {"date": "2026-12-23", "label": "This week"})
        self.assertEqual(months[1], {"date": "2027-01-15", "label": "January 2027"})
        self.assertEqual(months[-1], {"date": "2027-11-15", "label": "November 2027"})

    def test_a_place_picked_here_leads_back_to_learn(self):
        response = self.client.get(reverse("birds:ear_training"), {**SEARCH, "from": "learn"})
        self.assertContains(response, f'<a class="back-link" href="{reverse("birds:learn")}">All Learn guides</a>', html=True)
        self.assertNotContains(response, f'{reverse("birds:results")}?')   # nothing leads to the results
        self.assertContains(response, "Pick another place")
        self.assertContains(response, 'id="change-place"')
        self.assertContains(response, "most likely within 5 miles of Cape May, New Jersey this week")
        assert_inline_scripts_parse(self, response.content.decode())

    def test_a_region_quizzes_on_its_birds(self):
        data = self.quiz(radius="100")
        self.assertEqual(self.mocks["fetch_species_counts"].call_args.args[2], round(100 * 1.609344))
        # A bird's page and the results ask no farther than a shoot's 20 miles
        url = urlsplit(data["birds"][0]["detail_url"])
        self.assertEqual(parse_qs(url.query)["radius"], ["20"])

    def test_a_region_page_says_how_far_and_asks_for_it(self):
        response = self.client.get(reverse("birds:ear_training"), {**SEARCH, "radius": "100", "from": "learn"})
        self.assertContains(response, "most likely within 100 miles of Cape May, New Jersey this week")
        self.assertIn("radius=100", response.context["query"])
        self.assertIn("radius=20", response.context["results_url"])

    def test_a_radius_it_doesnt_offer_is_a_shoots_default(self):
        self.quiz(radius="1000")
        self.assertEqual(self.mocks["fetch_species_counts"].call_args.args[2], round(5 * 1.609344))


class LinksIntoLearnTests(StubbedSourcesMixin, TestCase):
    inat_all = [inat_result("Accipiter cooperii", "Cooper's Hawk", count=90, taxon_id=5108)]

    def test_results_page_offers_ear_training_for_the_search(self):
        html = self.client.get(reverse("birds:results"), SEARCH).content.decode()
        match = re.search(r'href="(/learn/sounds/\?[^"]+)"', html)
        self.assertIsNotNone(match)
        query = parse_qs(urlsplit(match.group(1).replace("&amp;", "&")).query)
        self.assertEqual(query["display_name"], [SEARCH["display_name"]])
        self.assertEqual(query["target_date"], [SEARCH["target_date"]])
        self.assertIn(f'href="{reverse("birds:learn")}"', html)

    def test_species_page_links_to_the_guides_and_the_quiz(self):
        response = self.client.get(reverse("birds:species_detail", args=["Accipiter cooperii"]), SEARCH)
        for slug in ("camera-settings", "fieldcraft", "ethics", "reading-lebird"):
            self.assertContains(response, reverse("birds:learn_article", args=[slug]))
        self.assertContains(response, reverse("birds:ear_training") + "?lat=")


class QuizCandidatesTests(TestCase):
    def test_keeps_likely_birds_in_order_and_drops_rarities(self):
        cards = [
            {"scientific_name": "a", "has_historical": True},
            {"scientific_name": "r", "has_recent": True, "rarity_event": True},
            {"scientific_name": "b", "has_recent": True},
            {"scientific_name": "x"},  # no records at all
        ]
        self.assertEqual([c["scientific_name"] for c in learn.quiz_candidates(cards)], ["a", "b"])

    def test_stops_at_the_candidate_limit(self):
        cards = [{"scientific_name": str(i), "has_historical": True} for i in range(40)]
        self.assertEqual(len(learn.quiz_candidates(cards)), learn.QUIZ_CANDIDATES)


def pool_card(i, recent=False, rarity=False):
    return {"scientific_name": f"Genus {i}", "common_name": f"Bird {i}", "has_recent": recent,
            "has_historical": True, "rarity_event": rarity}


def names(cards):
    return [c["scientific_name"] for c in cards]


class QuizPoolTests(SimpleTestCase):
    """The quiz's three pools: the likeliest birds, others seen at the place, and birds missed before."""

    def test_the_likeliest_then_others_seen_there_those_seen_lately_first(self):
        cards = ([pool_card(i) for i in range(16)] + [pool_card(i, recent=True) for i in range(16, 26)]
                 + [pool_card(i) for i in range(26, 34)])
        pools = learn.quiz_pools(cards, rng=random.Random(1))
        self.assertEqual(names(pools["likely"]), [f"Genus {i}" for i in range(16)])
        seen = names(pools["seen"])
        self.assertEqual(len(seen), learn.QUIZ_SEEN_CANDIDATES)
        self.assertEqual(set(seen[:10]), {f"Genus {i}" for i in range(16, 26)})   # all ten seen lately
        self.assertTrue(set(seen[10:]) <= {f"Genus {i}" for i in range(26, 34)})

    def test_birds_missed_before_only_when_they_live_here_and_are_not_asked_already(self):
        cards = ([pool_card(i) for i in range(16)] + [pool_card(i, recent=True) for i in range(16, 32)]
                 + [pool_card(i) for i in range(32, 60)] + [pool_card(99, recent=True, rarity=True)])
        missed = ["Genus 40", "Genus 3", "Genus 99", "Nowhere avis", "Genus 41", "Genus 40"]
        pools = learn.quiz_pools(cards, missed, rng=random.Random(2))
        # Bird 3 is one of the likeliest, Bird 99 a rare visitor, Nowhere not a bird of this place
        expected = [name for name in ("Genus 40", "Genus 41") if name not in names(pools["seen"])]
        self.assertEqual(names(pools["missed"]), expected)

    def test_at_most_so_many_missed_birds(self):
        cards = [pool_card(i) for i in range(16)] + [pool_card(i, recent=True) for i in range(16, 32)] + \
                [pool_card(i) for i in range(32, 80)]
        pools = learn.quiz_pools(cards, [f"Genus {i}" for i in range(32, 80)], rng=random.Random(3))
        self.assertEqual(len(pools["missed"]), learn.QUIZ_MISSED)
