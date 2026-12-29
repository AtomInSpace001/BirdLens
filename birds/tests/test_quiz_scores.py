"""What the quizzes learn from everyone's answers: the totals, who may add to them,
and what the quizzes do with them."""
import json
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse

from birds import quiz_scores
from birds.models import QuizClue, QuizMixUp

from .helpers import run_node

DOWNY, HAIRY, FLICKER, ROBIN = "Dryobates pubescens", "Leuconotopicus villosus", "Colaptes auratus", "Turdus migratorius"
PAGE = "https://www.inaturalist.org/photos/1"


def clue(page=PAGE, **totals):
    return QuizClue.objects.create(kind="sight", scientific_name=DOWNY, page=page, **totals)


class AnswerTests(TestCase):
    def answer(self, client=None, **changes):
        sent = {"kind": "sight", "bird": DOWNY, "page": PAGE, "key": quiz_scores.key("sight", DOWNY, PAGE),
                "picked": HAIRY, "others": [HAIRY, FLICKER, ROBIN], **changes}
        return (client or self.client).post(reverse("birds:quiz_answer"), json.dumps(sent), content_type="application/json")

    def test_an_answer_adds_to_the_totals(self):
        self.assertEqual(self.answer().status_code, 204)
        self.assertEqual(self.answer(picked=DOWNY).status_code, 204)
        kept = QuizClue.objects.get()
        self.assertEqual((kept.kind, kept.scientific_name, kept.page, kept.asked, kept.right), ("sight", DOWNY, PAGE, 2, 1))
        self.assertEqual({m.other: (m.offered, m.picked) for m in QuizMixUp.objects.all()},
                         {HAIRY: (2, 1), FLICKER: (2, 0), ROBIN: (2, 0)})

    def test_nothing_says_who_answered(self):
        self.client.force_login(get_user_model().objects.create_user("ann", email="ann@example.com", password="x"))
        self.answer()
        for model in (QuizClue, QuizMixUp):
            self.assertFalse([f.name for f in model._meta.get_fields() if f.is_relation or "date" in f.name or f.name.endswith("_at")])

    def test_only_questions_lebird_asked_count(self):
        for changes in ({"key": "made-up"}, {"page": PAGE + "2"}, {"bird": HAIRY}, {"kind": "sounds"}, {"page": ""},
                        {"picked": "Corvus corax"}, {"others": [HAIRY, HAIRY]}, {"others": [DOWNY, HAIRY]},
                        {"others": [HAIRY, FLICKER, ROBIN, "Corvus corax"]}):
            with self.subTest(changes=changes):
                self.assertEqual(self.answer(**changes).status_code, 400)
        for body in ("", "[]", '{"kind": "sight"}', "null"):
            response = self.client.post(reverse("birds:quiz_answer"), body, content_type="application/json")
            self.assertEqual(response.status_code, 400, body)
        self.assertEqual(self.client.get(reverse("birds:quiz_answer")).status_code, 405)
        self.assertEqual((QuizClue.objects.count(), QuizMixUp.objects.count()), (0, 0))

    def test_a_name_off_the_us_list_isnt_kept(self):
        self.assertEqual(self.answer(others=[HAIRY, "Larus sp."], picked="Larus sp.").status_code, 204)
        self.assertEqual(list(QuizClue.objects.values_list("asked", "right")), [(1, 0)])
        self.assertEqual(list(QuizMixUp.objects.values_list("other", "picked")), [(HAIRY, 0)])
        self.assertEqual(self.answer(bird="Larus sp.", key=quiz_scores.key("sight", "Larus sp.", PAGE)).status_code, 204)
        self.assertEqual(QuizClue.objects.count(), 1)

    def test_another_site_cant_answer_for_someone(self):
        self.assertEqual(self.answer(Client(enforce_csrf_checks=True)).status_code, 403)

    def test_two_first_answers_at_once_both_count(self):
        # The other person's row arrives between looking for it and making it
        clue(asked=1, right=0)
        look = QuizClue.objects.filter
        with patch.object(QuizClue.objects, "filter", side_effect=[QuizClue.objects.none(), look(page=PAGE)]):
            quiz_scores.record("sight", DOWNY, PAGE, DOWNY, [])
        self.assertEqual(list(QuizClue.objects.values_list("asked", "right")), [(2, 1)])


class RatingTests(TestCase):
    def rate(self, *pages):
        return quiz_scores.rate("sight", {DOWNY: [{"page": page, "url": "u"} for page in pages]})[DOWNY]

    def test_ease_waits_for_enough_answers(self):
        clue("a", asked=4, right=1)
        clue("b", asked=10, right=7)
        self.assertEqual([(c["page"], c["ease"]) for c in self.rate("a", "b", "c")], [("a", None), ("b", .7), ("c", None)])
        self.assertTrue(quiz_scores.is_ours("sight", DOWNY, "b", self.rate("b")[0]["key"]))

    def test_one_most_people_get_wrong_is_left_out_unless_its_all_there_is(self):
        clue("bad", asked=30, right=7)
        clue("hard", asked=30, right=12)
        clue("early", asked=29, right=2)
        self.assertEqual([c["page"] for c in self.rate("bad", "hard", "early")], ["hard", "early"])
        self.assertEqual([c["page"] for c in self.rate("bad")], ["bad"])

    def test_each_quiz_has_its_own_totals(self):
        clue("a", asked=30, right=3)
        self.assertEqual([c["ease"] for c in quiz_scores.rate("sounds", {DOWNY: [{"page": "a"}]})[DOWNY]], [None])

    def test_the_birds_its_taken_for_the_most_picked_first(self):
        for other, offered, picked in ((HAIRY, 40, 16), (FLICKER, 20, 10), (ROBIN, 100, 5), ("Corvus corax", 9, 9)):
            QuizMixUp.objects.create(kind="sight", scientific_name=DOWNY, other=other, offered=offered, picked=picked)
        self.assertEqual(quiz_scores.taken_for("sight", [DOWNY, HAIRY]), {DOWNY: [FLICKER, HAIRY]})
        self.assertEqual(quiz_scores.taken_for("sounds", [DOWNY]), {})


class AdminTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("owner", email="owner@example.com", password="x"))

    def test_the_hardest_questions_and_the_mix_ups(self):
        clue("https://www.inaturalist.org/photos/7", asked=40, right=6)
        clue("https://www.inaturalist.org/photos/8", asked=40, right=30)
        QuizMixUp.objects.create(kind="sight", scientific_name=DOWNY, other=HAIRY, offered=40, picked=24)
        clues = reverse("admin:birds_quizclue_changelist")
        self.assertContains(self.client.get(clues), "Downy Woodpecker", count=2)
        unclear = self.client.get(clues, {"answers": "unclear", "o": "3"})
        self.assertContains(unclear, "15%")
        self.assertNotContains(unclear, "photos/8")
        mix_ups = self.client.get(reverse("admin:birds_quizmixup_changelist"))
        self.assertContains(mix_ups, "Hairy Woodpecker")
        self.assertContains(mix_ups, "60%")
        self.assertEqual(self.client.get(reverse("admin:birds_quizclue_add")).status_code, 403)


class ScriptTests(SimpleTestCase):
    def run_js(self, scenario):
        script = Path(finders.find("js/quiz-memory.js")).read_text(encoding="utf-8")
        return run_node(self, f"globalThis.window = globalThis;\n{script}\nprocess.stdout.write(JSON.stringify((() => {{ {scenario} }})()));")

    def test_easier_ones_while_learning_and_harder_ones_once_known(self):
        out = self.run_js("""
            const clues = [{id: "hard", ease: .4}, {id: "easy", ease: .9}, {id: "mid", ease: .7}, {id: "new", ease: null}, {id: "hardest", ease: .3}];
            const asked = (level) => [...new Set([...Array(20).keys()].map((i) => LeBirdQuiz.clue(clues, level, () => i / 20).id))].sort();
            return [asked(null), asked(0), asked(4), LeBirdQuiz.clue([{id: "only", ease: .1}], 0, () => .99).id];
        """)
        self.assertEqual(out, [["easy", "mid", "new"], ["easy", "mid", "new"], ["hard", "hardest", "new"], "only"])

    def test_only_the_first_answer_to_a_question_counts(self):
        out = self.run_js("""
            const kept = {}, storage = {getItem: (k) => kept[k] ?? null, setItem: (k, v) => { kept[k] = v; }};
            const first = (key, s) => LeBirdQuiz.firstTime(s || storage, "counted", key);
            const out = [first("abcdefghijkl"), first("abcdefghijkl"), first("zyxwvutsrqpo")];
            for (let i = 0; i < 1100; i++) first("k" + String(i).padStart(9, "0"));
            out.push(JSON.parse(kept.counted).length);
            // Storage refused: no way to tell, so it isn't counted
            out.push(first("abc", {getItem() { throw new Error(); }, setItem() { throw new Error(); }}));
            kept.counted = "damaged";
            return [...out, first("abcdefghijkl")];
        """)
        self.assertEqual(out, [True, False, True, 1000, False, True])
