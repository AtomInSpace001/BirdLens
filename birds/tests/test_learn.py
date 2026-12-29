"""Learn: the guides, and the quizzes by sound and by sight, built from the birds likely at a search or on a trip."""
import random
import re
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from birds import learn, quiz_scores, views
from birds.models import QuizMixUp
from users.models import Shoot, Trip

from .helpers import StubbedSourcesMixin, assert_inline_scripts_parse, ebird_record, inat_result, run_node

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
        self.assertEqual([{name: value for name, value in clue.items() if name not in ("ease", "key")}
                          for clue in data["birds"][0]["sounds"]], sounds_for(COMMON[0][0])["sounds"])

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
        self.assertIn("radius=100", response.context["birds_url"])
        self.assertIn("radius=20", response.context["back_url"])

    def test_a_radius_it_doesnt_offer_is_a_shoots_default(self):
        self.quiz(radius="1000")
        self.assertEqual(self.mocks["fetch_species_counts"].call_args.args[2], round(5 * 1.609344))


def photos_for(taxon_id, count=2):
    return [{"photo_url": f"https://static.inaturalist.org/photos/{taxon_id}{n}/medium.jpg",
             "photo_credit": f"(c) Ann Lee {n}, some rights reserved (CC BY-NC)"} for n in range(count)]


class SightQuizTests(StubbedSourcesMixin, TestCase):
    inat_all = EarTrainingTests.inat_all
    inat_season = inat_all
    photo_lists = {i + 1: photos_for(i + 1) for i in range(len(COMMON))}

    def setUp(self):
        super().setUp()
        taxa = patch.object(views, "inat_taxa", return_value={sci: i + 1 for i, (sci, _) in enumerate(COMMON)})
        taxa.start()
        self.addCleanup(taxa.stop)

    def quiz(self, **params):
        response = self.client.get(reverse("birds:sight_quiz_data"), {**SEARCH, **params})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_quizzes_on_the_likeliest_birds_with_photos_and_their_credits(self):
        data = self.quiz()
        self.assertTrue(data["enough"])
        self.assertEqual([b["common_name"] for b in data["birds"]], [common for _, common in COMMON][:learn.QUIZ_BIRDS])
        self.assertEqual(data["birds"][0]["photos"][1], {
            "url": "https://static.inaturalist.org/photos/11/medium.jpg",
            "large": "https://static.inaturalist.org/photos/11/large.jpg",
            "credit": "(c) Ann Lee 1, some rights reserved (CC BY-NC)",
            "page": "https://www.inaturalist.org/photos/11",
            "ease": None,
            "key": quiz_scores.key("sight", data["birds"][0]["scientific_name"], "https://www.inaturalist.org/photos/11"),
        })
        self.assertNotIn("sounds", data["birds"][0])
        self.mocks["get_sounds"].assert_not_called()

    def test_each_bird_has_the_birds_there_its_taken_for(self):
        # Bird 2 is out of the quiz without photos, but still a wrong answer; Bird 99 doesn't live there
        self.mocks["get_photo_lists"].return_value = {k: v for k, v in self.photo_lists.items() if k != 2}
        sci = {common: name for name, common in COMMON}
        alike = {sci["Bird 1"]: ("Avis nowhere", sci["Bird 2"], sci["Bird 3"], *[sci[f"Bird {n}"] for n in range(4, 9)])}
        with patch("birds.views.look_alikes", side_effect=lambda name: alike.get(name, ())):
            birds = {b["common_name"]: b for b in self.quiz()["birds"]}
        self.assertNotIn("Bird 2", birds)
        self.assertEqual([b["common_name"] for b in birds["Bird 1"]["mix_ups"]], ["Bird 2", "Bird 3", "Bird 4", "Bird 5", "Bird 6"])
        self.assertEqual(birds["Bird 3"]["mix_ups"], [])
        # A bird can look like another and sound nothing like it
        with patch("birds.views.look_alikes", side_effect=lambda name: alike.get(name, ())):
            sounds = self.client.get(reverse("birds:ear_training_data"), SEARCH).json()["birds"]
        self.assertEqual([b["mix_ups"] for b in sounds], [[]] * len(sounds))

    def test_the_birds_people_really_take_it_for_come_first(self):
        sci = {common: name for name, common in COMMON}
        QuizMixUp.objects.create(kind="sight", scientific_name=sci["Bird 1"], other=sci["Bird 7"], offered=20, picked=9)
        with patch("birds.views.look_alikes", return_value=(sci["Bird 2"], sci["Bird 7"])):
            birds = {b["common_name"]: b for b in self.quiz()["birds"]}
        self.assertEqual([b["common_name"] for b in birds["Bird 1"]["mix_ups"]], ["Bird 7", "Bird 2"])

    def test_birds_with_no_photo_lebird_may_show_are_skipped(self):
        # Bird 1 has none, and iNaturalist couldn't be asked about Bird 3
        self.mocks["get_photo_lists"].return_value = {**{k: v for k, v in self.photo_lists.items() if k != 3}, 1: []}
        names = [b["common_name"] for b in self.quiz()["birds"]]
        self.assertEqual(names[:2], ["Bird 2", "Bird 4"])

    def test_too_few_birds_with_photos_is_not_a_quiz(self):
        self.mocks["get_photo_lists"].return_value = {}
        self.assertEqual(self.quiz(), {"birds": [], "choices": 4, "enough": False})

    def test_a_place_is_required(self):
        self.assertEqual(self.client.get(reverse("birds:sight_quiz_data")).status_code, 400)

    def test_the_page_for_a_search(self):
        response = self.client.get(reverse("birds:sight_quiz"), SEARCH)
        self.assertContains(response, "Learn the birds of Cape May, New Jersey by sight")
        self.assertContains(response, "See a photo of one of the birds most likely within 5 miles of Cape May, New Jersey this week")
        self.assertContains(response, 'id="quiz-photo"')
        self.assertContains(response, "Back to birds near Cape May, New Jersey")
        for sounds_only in ("quiz-audio\" controls", "Don't play them", "Headphones"):
            self.assertNotContains(response, sounds_only)
        self.assertTrue(response.context["birds_url"].startswith(reverse("birds:sight_quiz_data") + "?lat="))
        assert_inline_scripts_parse(self, response.content.decode())

    def test_the_page_without_a_place_asks_for_one_and_stays_by_sight(self):
        response = self.client.get(reverse("birds:sight_quiz"))
        self.assertContains(response, 'id="place-input"')
        self.assertContains(response, f'window.location.href = "{reverse("birds:sight_quiz")}?"')
        self.assertNotContains(response, "js/quiz-memory.js")
        assert_inline_scripts_parse(self, response.content.decode())

    def test_each_quiz_links_to_the_other_for_the_same_birds(self):
        for page, other in (("ear_training", "sight_quiz"), ("sight_quiz", "ear_training")):
            for params in ({}, SEARCH, {**SEARCH, "from": "learn"}):
                with self.subTest(page=page, params=params):
                    url = urlsplit(self.client.get(reverse(f"birds:{page}"), params).context["other_url"])
                    self.assertEqual(url.path, reverse(f"birds:{other}"))
                    self.assertEqual({k: v[0] for k, v in parse_qs(url.query).items() if k != "target_date"},
                                     {k: v for k, v in params.items() if k != "target_date"})


class TripQuizTests(StubbedSourcesMixin, TestCase):
    """Either quiz on the birds of a trip's shoots."""
    inat_all = EarTrainingTests.inat_all
    inat_season = inat_all

    def setUp(self):
        super().setUp()
        self.mocks["get_sounds"].side_effect = sounds_for
        self.user = get_user_model().objects.create_user("birder", password="x")
        day = timezone.localdate() + timedelta(days=30)
        self.trip = Trip.objects.plan(self.user, "Cape May, New Jersey", 38.935, -74.906, 10, day)
        self.client.force_login(self.user)

    def test_quizzes_on_the_birds_of_every_shoot(self):
        Shoot.objects.create(trip=self.trip, place_name="Brigantine", lat=39.46, lon=-74.45, radius=5,
                             date=self.trip.date + timedelta(days=1))
        response = self.client.get(reverse("birds:ear_training_data"), {"trip": self.trip.pk})
        birds = response.json()["birds"]
        self.assertEqual(len(birds), len({b["scientific_name"] for b in birds}))   # a bird of both comes once
        self.assertEqual(len(birds), len(COMMON))
        asked = {call.args[:2] for call in self.mocks["fetch_species_counts"].call_args_list}
        self.assertEqual(asked, {(38.935, -74.906), (39.46, -74.45)})
        # Its page is for a shoot of the trip
        self.assertIn(parse_qs(urlsplit(birds[0]["detail_url"]).query)["display_name"][0], {"Cape May, New Jersey", "Brigantine"})

    def test_the_pages_say_whose_birds_and_lead_back_to_the_trip(self):
        for page, title in (("ear_training", "Learn the sounds of your trip to Cape May, New Jersey"),
                            ("sight_quiz", "Learn the birds of your trip to Cape May, New Jersey by sight")):
            with self.subTest(page):
                response = self.client.get(reverse(f"birds:{page}"), {"trip": self.trip.pk})
                self.assertContains(response, title)
                self.assertContains(response, f'href="{self.trip.url}">Back to your trip</a>')
                self.assertNotContains(response, 'id="place-picker"')
                self.assertTrue(response.context["birds_url"].endswith(f"/birds/?trip={self.trip.pk}"))
                assert_inline_scripts_parse(self, response.content.decode())

    def test_only_its_owner_can_be_quizzed_on_a_trip(self):
        self.client.force_login(get_user_model().objects.create_user("another", password="x"))
        for name in ("ear_training", "ear_training_data", "sight_quiz", "sight_quiz_data"):
            for trip in (self.trip.pk, 987654, "x", "²"):
                with self.subTest(name=name, trip=trip):
                    self.assertEqual(self.client.get(reverse(f"birds:{name}"), {"trip": trip}).status_code, 404)

    def test_signed_out_the_page_asks_to_sign_in_and_comes_back(self):
        self.client.logout()
        url = f"{reverse('birds:sight_quiz')}?trip={self.trip.pk}"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(parse_qs(urlsplit(response["Location"]).query)["next"], [url])
        self.assertEqual(self.client.get(reverse("birds:sight_quiz_data"), {"trip": self.trip.pk}).status_code, 404)

    def test_the_trips_page_links_to_both_until_its_over(self):
        page = self.client.get(self.trip.url)
        for name in ("ear_training", "sight_quiz"):
            self.assertContains(page, f'href="{reverse(f"birds:{name}")}?trip={self.trip.pk}"')
        over = Trip.objects.plan(self.user, "Cape May", 38.935, -74.906, 10, timezone.localdate() - timedelta(days=9))
        self.assertNotContains(self.client.get(over.url), "Learn your trip's birds")


class TakeTurnsTests(SimpleTestCase):
    def test_the_first_of_each_place_then_the_second_each_bird_once(self):
        first, second, third = ([{"scientific_name": sci, "at": at} for sci in birds]
                                for at, birds in (("a", "PQR"), ("b", "SPT"), ("c", "")))
        turns = learn.take_turns([first, second, third])
        self.assertEqual([(c["scientific_name"], c["at"]) for c in turns],
                         [("P", "a"), ("S", "b"), ("Q", "a"), ("R", "a"), ("T", "b")])
        self.assertEqual(learn.take_turns([]), [])


class QuizMemoryTests(SimpleTestCase):
    """Which bird a quiz asks about next, and what it remembers (js/quiz-memory.js)."""

    def run_js(self, scenario):
        source = Path(finders.find("js/quiz-memory.js")).read_text(encoding="utf-8")
        return run_node(self, """
            const window = {};
            function Storage(kept) { return { kept: kept || {}, getItem(k) { return k in this.kept ? this.kept[k] : null; },
                setItem(k, v) { this.kept[k] = String(v); }, removeItem(k) { delete this.kept[k]; } }; }
            """ + source + """
            const Quiz = window.LeBirdQuiz, NOW = 1.8e12, WEEK = 7 * 24 * 3600 * 1000;
            const bird = (name, pool) => ({ scientific_name: name, pool: pool || "likely" });
            let seed = 7;
            const random = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
            """ + f"console.log(JSON.stringify((() => {{ {scenario} }})()));")

    def test_a_right_answer_raises_a_birds_level_and_a_wrong_one_starts_it_again(self):
        levels = self.run_js("""
            const steps = [[false, 0], [true, 0], [true, 0], [true, 0], [true, 0], [true, 0], [true, 0], [false, 0]];
            let e; const first = Quiz.after(undefined, true, NOW)[0];
            return [first, steps.map(s => (e = Quiz.after(e, s[0], NOW))[0])];""")
        self.assertEqual(levels, [2, [0, 1, 2, 3, 4, 5, 5, 0]])

    def test_a_known_bird_drops_a_level_every_two_weeks_but_never_to_a_miss(self):
        levels = self.run_js("""
            const at = (level, weeks) => Quiz.level([level, NOW - weeks * WEEK], NOW);
            return [at(4, 1.9), at(4, 2), at(4, 5), at(5, 52), at(1, 52), at(0, 52), Quiz.level([4, NOW + WEEK], NOW)];""")
        self.assertEqual(levels, [4, 3, 2, 1, 1, 0, 4])

    def test_birds_come_up_by_how_well_they_are_known_and_where(self):
        weights = self.run_js("""
            const w = (level, pool) => Quiz.weight(bird("a", pool), level === null ? {} : { a: [level, NOW] }, NOW);
            return [[0, 1, 2, 3, 4, 5, null].map(l => w(l, "likely")), [0, 1, 2, null].map(l => w(l, "seen"))];""")
        # One still being learned counts in full, wherever it's from
        self.assertEqual(weights, [[6, 3, 1.5, .75, .4, .4, 3], [6, 3, .75, 1.5]])

    def test_a_first_round_is_two_thirds_the_likeliest_birds(self):
        share = self.run_js("""
            const birds = [];
            for (let i = 0; i < 12; i++) birds.push(bird("l" + i), bird("s" + i, "seen"));
            let likely = 0;
            for (let i = 0; i < 20000; i++) likely += Quiz.pick(birds, {}, [], NOW, random).bird.pool === "likely";
            return likely / 20000;""")
        self.assertAlmostEqual(share, 2 / 3, delta=.02)

    def test_a_missed_bird_is_asked_far_more_than_a_known_one(self):
        missed, known = self.run_js("""
            const birds = [..."abcdefgh"].map(n => bird(n)), memory = { a: [0, NOW], b: [4, NOW] };
            let a = 0, b = 0;
            for (let i = 0; i < 20000; i++) {
                const got = Quiz.pick(birds, memory, [], NOW, random).bird.scientific_name;
                a += got === "a"; b += got === "b";
            }
            return [a, b];""")
        self.assertGreater(missed, 10 * known)

    def test_a_miss_comes_back_after_three_others_until_right(self):
        rounds = self.run_js("""
            const birds = [..."abcdefgh"].map(n => bird(n));
            const [a, b, c, d, e] = birds, q = (x, ok, back) => ({ bird: x, ok: ok, back: !!back });
            const next = asked => { const p = Quiz.pick(birds, {}, asked, NOW, random); return [p.bird.scientific_name, p.back]; };
            return {
                due: next([q(a, false), q(b, true), q(c, true), q(d, true)]),
                early: next([q(a, false), q(b, true), q(c, true)]),
                again: next([q(a, false), q(b, true), q(c, true), q(d, true), q(a, false, true), q(b, true), q(c, true), q(d, true)]),
                learnt: next([q(a, false), q(b, true), q(c, true), q(d, true), q(a, true, true), q(b, true), q(c, true), q(d, true)])[1],
                twice: next([q(a, false), q(b, false), q(c, true), q(d, true), q(a, true, true)])[1],
                then: next([q(a, false), q(b, false), q(c, true), q(d, true), q(a, true, true), q(e, true)]),
            };""")
        self.assertEqual(rounds["due"], ["a", True])
        self.assertNotIn(rounds["early"][0], "abc")
        self.assertFalse(rounds["early"][1])
        self.assertEqual(rounds["again"], ["a", True])
        self.assertFalse(rounds["learnt"])
        self.assertFalse(rounds["twice"])   # never two returning birds running
        self.assertEqual(rounds["then"], ["b", True])

    def test_the_last_three_birds_wait_as_far_as_there_are_birds_for_it(self):
        self.assertEqual(self.run_js("""
            const closest = n => {
                const birds = [..."abcdefgh"].slice(0, n).map(x => bird(x)), asked = [], last = {};
                let least = 99;
                for (let i = 0; i < 400; i++) {
                    const b = Quiz.pick(birds, {}, asked, NOW, random).bird, name = b.scientific_name;
                    if (name in last) least = Math.min(least, i - last[name] - 1);
                    last[name] = i;
                    asked.push({ bird: b, ok: true, back: false });
                }
                return least;
            };
            return [closest(8), closest(4), closest(3), closest(1)];"""), [3, 3, 2, 0])

    def test_remembers_the_latest_300_birds_and_starts_from_the_old_missed_list(self):
        kept = self.run_js("""
            const old = Storage({ "old": JSON.stringify({ "Genus a": NOW - 5, "Genus b": NOW - 1 }) });
            const memory = Quiz.Memory(old, "new", "old");
            const carried = memory.learning(20, NOW);
            memory.answered("Genus a", true, NOW);
            const full = Storage({}), many = Quiz.Memory(full, "new", "");
            for (let i = 0; i < 305; i++) many.answered("Genus " + i, i % 2 === 0, NOW + i);
            const names = Object.keys(many.all());
            return { carried, after: JSON.parse(old.kept.new), gone: !("old" in old.kept), count: names.length,
                     oldest: names.includes("Genus 4"), latest: names.includes("Genus 304"),
                     asks: many.learning(3, NOW + 400) };""")
        self.assertEqual(kept["carried"], ["Genus b", "Genus a"])
        self.assertEqual({name: level for name, (level, _) in kept["after"].items()}, {"Genus a": 1, "Genus b": 0})
        self.assertTrue(kept["gone"])
        self.assertEqual((kept["count"], kept["oldest"], kept["latest"]), (300, False, True))
        self.assertEqual(kept["asks"], ["Genus 303", "Genus 301", "Genus 299"])   # only those missed, the latest first

    def test_damaged_or_refused_storage_counts_as_none(self):
        self.assertEqual(self.run_js("""
            const of = value => Quiz.Memory(Storage({ m: value }), "m", "").all();
            const refused = { getItem() { throw new Error(); }, setItem() { throw new Error(); }, removeItem() { throw new Error(); } };
            const none = Quiz.Memory(refused, "m", "old");
            none.answered("a", true, NOW);
            return [of("nonsense"), of("[1]"), of('{"a": 3, "b": [9, 1], "c": [1, 5], "d": [null, 5]}'), none.all()];"""),
            [{}, {}, {"c": [1, 5]}, {}])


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
        self.assertIn('href="/learn/sight/?lat=', html)

    def test_learn_offers_both_quizzes(self):
        page = self.client.get(reverse("birds:learn"))
        for name in ("ear_training", "sight_quiz"):
            self.assertContains(page, f'href="{reverse(f"birds:{name}")}"')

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
