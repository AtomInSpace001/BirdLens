"""Photo ID's answer from a photo's summary: the model's scores, the gentle
nudge from where and when the photo was taken, the sure / unsure / none
verdict, look-alikes worth comparing, and whether each bird is expected there."""
from datetime import date
from unittest import mock

import numpy as np
from django.test import SimpleTestCase

from birds.directory import all_birds
from photo_id.services import model, ranking

from .helpers import BIRDS, DOWNY, GENERIC_AXES, HAIRY, OWL, PIGEON, ROBIN, axis, summary

DAY = date(2026, 12, 7)
PLACE = (47.7, -122.0)


def fake_models(labels=BIRDS):
    return model.Models(
        version="t", vision=None, detector=None, labels=labels,
        text=np.stack([axis(i) for i in range(len(labels))]),
        generic=np.stack([axis(i) for i in GENERIC_AXES]),
        generic_birds=2, scale=1.0,
    )


def local(rates: dict, checklists: int = 400) -> dict:
    """get_local_rates's answer: {common name: {"rate", "checklists"}}."""
    return {name: {"rate": rate, "checklists": checklists} for name, rate in rates.items()}


class RankingTestCase(SimpleTestCase):
    def setUp(self):
        ranking.clear_caches()
        self.models = fake_models()

    def tearDown(self):
        ranking.clear_caches()

    def identify(self, probs, rates=None, checklists=400, box=0.9, bird_photo=True, place=PLACE, day=DAY):
        answer = local(rates, checklists) if rates is not None else {}
        with mock.patch.object(ranking, "get_local_rates", return_value=answer) as lookup:
            result = ranking.identify(self.models, summary(probs, bird_photo), *(place or (None, None)), day, box)
        self.lookups = lookup.call_count
        return result

    def first(self, result):
        return result["guesses"][0]["common"]


class ScoresAndVerdictTests(RankingTestCase):
    def test_without_a_place_the_model_alone_ranks_the_birds(self):
        result = self.identify([0.6, 0.3, 0.05, 0.03, 0.02], place=None)
        self.assertEqual([g["common"] for g in result["guesses"]],
                         ["Downy Woodpecker", "Hairy Woodpecker", "American Robin", "Great Gray Owl", "Rock Pigeon"])
        self.assertAlmostEqual(result["guesses"][0]["score"], 0.6, places=3)
        self.assertEqual(result["place"], "none")
        self.assertNotIn("local", result["guesses"][0])
        self.assertEqual(self.lookups, 0)

    def test_sure_needs_a_bird_found_a_bird_photo_and_a_high_score(self):
        sure = [0.9, 0.05, 0.03, 0.01, 0.01]
        self.assertEqual(self.identify(sure)["verdict"], "sure")
        self.assertEqual(self.identify(sure, box=None)["verdict"], "unsure")       # the finder found no bird
        self.assertEqual(self.identify(sure, box=0.2)["verdict"], "unsure")        # nor sure enough of one
        self.assertEqual(self.identify(sure, bird_photo=False)["verdict"], "unsure")
        self.assertEqual(self.identify([0.6, 0.3, 0.05, 0.03, 0.02])["verdict"], "unsure")

    def test_neither_check_finding_a_bird_means_no_bird(self):
        result = self.identify([0.9, 0.05, 0.03, 0.01, 0.01], box=None, bird_photo=False)
        self.assertEqual(result["verdict"], "none")
        self.assertFalse(result["says_bird"])
        self.assertFalse(result["found_bird"])
        self.assertEqual(len(result["guesses"]), 5)   # still there, for the page to show on request

    def test_look_alikes_close_to_the_first_answer_are_a_close_call(self):
        self.assertEqual(self.identify([0.5, 0.3, 0.1, 0.05, 0.05])["close_call"],
                         ["Downy Woodpecker", "Hairy Woodpecker"])
        self.assertIsNone(self.identify([0.8, 0.1, 0.05, 0.03, 0.02])["close_call"])

    def test_confidence_words(self):
        self.assertEqual(ranking.confidence_words(0.95), "Very likely")
        self.assertEqual(ranking.confidence_words(0.75), "Likely")
        self.assertEqual(ranking.confidence_words(0.4), "Possible")
        self.assertEqual(ranking.confidence_words(0.1), "Less likely")


class PlaceAndDateTests(RankingTestCase):
    def test_the_place_nudges_an_unsure_answer_towards_the_bird_seen_there(self):
        # Hairy reported on 20% of checklists, Downy on none: Hairy goes first
        result = self.identify([0.5, 0.45, 0.03, 0.01, 0.01], rates={"Hairy Woodpecker": 0.2, "American Robin": 0.4})
        self.assertEqual(self.first(result), "Hairy Woodpecker")
        self.assertEqual(result["place"], "used")
        self.assertEqual(result["checklists"], 400)
        self.assertEqual(result["guesses"][0]["local"]["kind"], "common")

    def test_a_confident_answer_is_never_overturned(self):
        # Downy at 85%, never reported here: a rarity worth naming, not a mistake to fix
        result = self.identify([0.85, 0.1, 0.03, 0.01, 0.01], rates={"Hairy Woodpecker": 0.3})
        self.assertEqual(self.first(result), "Downy Woodpecker")
        note = result["guesses"][0]["local"]
        self.assertEqual(note["kind"], "unreported")
        self.assertIn("in 400 eBird checklists from 2010 to 2025", note["text"])
        self.assertIn("worth reporting to eBird", note["text"])

    def test_a_bird_nobody_reported_keeps_a_floor_not_zero(self):
        weights = ranking.prior(BIRDS, {"rates": np.array([0.0, 0.2, 1e-5, 0.0, 0.0]), "checklists": 400})
        self.assertEqual(weights[DOWNY], ranking.FLOOR)
        self.assertEqual(weights[HAIRY], 0.2)
        self.assertEqual(weights[ROBIN], ranking.FLOOR)   # below the floor

    def test_birds_ebird_hides_or_leaves_out_are_neither_expected_nor_unexpected(self):
        weights = ranking.prior(BIRDS, {"rates": np.zeros(5), "checklists": 400})
        self.assertEqual(weights[OWL], ranking.NEUTRAL)
        self.assertEqual(weights[PIGEON], ranking.NEUTRAL)
        result = self.identify([0.3, 0.06, 0.02, 0.32, 0.3], rates={"American Robin": 0.4})
        notes = {g["common"]: g["local"]["kind"] for g in result["guesses"]}
        self.assertEqual(notes["Great Gray Owl"], "hidden")
        self.assertEqual(notes["Rock Pigeon"], "unknown")
        # Unreported Downy falls below them; the hidden birds aren't pushed down
        self.assertEqual([g["common"] for g in result["guesses"][:2]], ["Great Gray Owl", "Rock Pigeon"])

    def test_too_few_checklists_around_the_place_means_no_nudge(self):
        result = self.identify([0.5, 0.45, 0.03, 0.01, 0.01], rates={"Hairy Woodpecker": 0.2}, checklists=20)
        self.assertEqual(self.first(result), "Downy Woodpecker")
        self.assertEqual(result["place"], "thin")
        self.assertNotIn("local", result["guesses"][0])

    def test_a_place_the_data_doesnt_cover(self):
        result = self.identify([0.5, 0.45, 0.03, 0.01, 0.01], rates=None)
        self.assertEqual(result["place"], "no data")
        self.assertIsNone(result["checklists"])

    def test_a_place_and_day_are_looked_up_once(self):
        self.identify([0.5, 0.45, 0.03, 0.01, 0.01], rates={"Hairy Woodpecker": 0.2})
        with mock.patch.object(ranking, "get_local_rates") as lookup:
            ranking.identify(self.models, summary([0.5, 0.45, 0.03, 0.01, 0.01]), *PLACE, DAY, 0.9)
        lookup.assert_not_called()

    def test_a_bird_is_matched_under_its_older_name_in_the_data(self):
        renamed = next((b for b in all_birds() if b.old_names), None)
        if renamed is None:
            self.skipTest("No bird on the list has an older eBird name")
        self.models = fake_models([{"sci": renamed.scientific_name, "common": renamed.common_name}, BIRDS[DOWNY]])
        result = self.identify([0.5, 0.5], rates={renamed.old_names[0]: 0.3})
        self.assertEqual(self.first(result), renamed.common_name)
        self.assertEqual(result["guesses"][0]["local"]["kind"], "common")


class WordingTests(SimpleTestCase):
    def test_percent(self):
        self.assertEqual(ranking.percent(0.123), "12%")
        self.assertEqual(ranking.percent(0.045), "4.5%")
        self.assertEqual(ranking.percent(0.05), "5%")
        self.assertEqual(ranking.percent(0.001), "0.1%")
        self.assertEqual(ranking.percent(0.0004), "under 0.1%")

    def test_how_often_a_bird_is_reported_here(self):
        where = "within 10 miles at this time of year"
        self.assertEqual(ranking.local_note(0.12, 500, "")["text"], f"On 12% of eBird checklists {where}.")
        self.assertEqual(ranking.local_note(0.02, 500, ""),
                         {"kind": "uncommon", "text": f"Uncommon here: on 2% of eBird checklists {where}."})
        self.assertEqual(ranking.local_note(0.001, 500, "")["kind"], "rare")
        self.assertEqual(ranking.local_note(0.0, 1234, "")["kind"], "unreported")
        self.assertIn("1,234 eBird checklists", ranking.local_note(0.0, 1234, "")["text"])
        self.assertEqual(ranking.local_note(0.3, 500, "sensitive")["kind"], "hidden")
        self.assertEqual(ranking.local_note(0.3, 500, "not covered")["kind"], "unknown")
