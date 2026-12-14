"""Scoring: how baseline, recent sightings and local encounter rates combine."""
from django.test import SimpleTestCase

from sightings.services.scorer import BASELINE_WEIGHT as B
from sightings.services.scorer import INAT_MIN_WEIGHT as I
from sightings.services.scorer import RECENT_WEIGHT as R
from sightings.services.scorer import _percentile_ranks, compute_expected_scores


def local(rate, checklists):
    return {"rate": rate, "checklists": checklists}


class PercentileRankTests(SimpleTestCase):
    def test_edge_cases(self):
        self.assertEqual(_percentile_ranks({}), {})
        self.assertEqual(_percentile_ranks({"a": 3.0}), {"a": 1.0})

    def test_ranks_spread_from_zero_to_one(self):
        self.assertEqual(_percentile_ranks({"a": 1.0, "b": 9.0, "c": 4.0}), {"a": 0.0, "c": 0.5, "b": 1.0})


class ExpectedScoreTests(SimpleTestCase):
    baseline = {"common": 5.0, "middling": 3.0, "scarce": 1.0}

    def test_includes_species_from_every_source(self):
        scores = compute_expected_scores({"a": 1.0}, {"b": 0.5}, {"c": local(0.3, 60)})
        self.assertEqual(set(scores), {"a", "b", "c"})

    def test_without_local_data_uses_inaturalist_rank(self):
        s = compute_expected_scores(self.baseline, {"common": 0.8})["common"]
        self.assertEqual(s["data_source"], "inat")
        self.assertAlmostEqual(s["expected"], B * 1.0 + R * 0.8)

    def test_strong_local_data_is_used_directly(self):
        s = compute_expected_scores(self.baseline, {}, {"scarce": local(0.4, 50)})["scarce"]
        self.assertEqual(s["data_source"], "local")
        # "scarce" ranks last on iNaturalist here, so its 10% adds nothing
        self.assertAlmostEqual(s["expected"], (B - I) * 0.4)
        self.assertEqual(s["confidence"], "High")

    def test_rates_borrowed_from_around_score_the_same_but_are_not_high_confidence(self):
        own, borrowed = (compute_expected_scores(self.baseline, {}, {"scarce": rate})["scarce"]
                         for rate in (local(0.4, 60), {**local(0.4, 60), "borrowed": True}))
        self.assertEqual(borrowed["expected"], own["expected"])
        self.assertEqual((own["confidence"], borrowed["confidence"]), ("High", "Medium"))

    def test_thin_local_data_is_blended_with_inaturalist(self):
        # 30 checklists: halfway between 10 (all iNat) and 50 (all local)
        s = compute_expected_scores(self.baseline, {}, {"middling": local(0.9, 30)})["middling"]
        self.assertEqual(s["data_source"], "blended")
        self.assertAlmostEqual(s["expected"], B * (0.5 * 0.9 + 0.5 * 0.5))

    def test_very_thin_local_data_is_ignored(self):
        s = compute_expected_scores(self.baseline, {}, {"common": local(0.05, 9)})["common"]
        self.assertEqual(s["data_source"], "inat")

    def test_birds_without_local_data_are_ranked_on_the_local_scale(self):
        # The hybrid ranks a third of the way up iNaturalist's list, so it gets
        # the local rate of the bird ranked there: the middle of 0.1, 0.3, 0.5
        s = compute_expected_scores(
            {"x": 1.0, "hybrid": 2.0, "z": 2.5, "y": 3.0}, {},
            {"x": local(0.1, 200), "y": local(0.5, 200), "z": local(0.3, 200)},
        )["hybrid"]
        self.assertEqual(s["data_source"], "inat")
        self.assertTrue(s["inat_on_local_scale"])
        self.assertAlmostEqual(s["expected"], (B - I) * 0.3 + I * (1 / 3))

    def test_local_scale_ignores_birds_inaturalist_does_not_rank(self):
        # Rarities reported only in the wider area mustn't drag the scale down
        baseline = {"x": 1.0, "hybrid": 2.0, "z": 2.5, "y": 3.0}
        rates = {"x": local(0.1, 200), "y": local(0.5, 200), "z": local(0.3, 200)}
        rarities = {f"rare{i}": local(0.001, 200) for i in range(20)}
        plain = compute_expected_scores(baseline, {}, rates)["hybrid"]["expected"]
        self.assertEqual(compute_expected_scores(baseline, {}, {**rates, **rarities})["hybrid"]["expected"], plain)

    def test_bird_without_local_data_scores_like_a_local_bird_at_its_rank(self):
        # The pigeon tops iNaturalist's ranks, so it gets the top local rate and
        # the full iNat share: what a local bird ranked first would get
        scores = compute_expected_scores(
            {"pigeon": 50.0, "gull": 40.0, "tern": 1.0}, {},
            {"gull": local(0.4, 500), "tern": local(0.2, 500)},
        )
        self.assertAlmostEqual(scores["pigeon"]["expected"], (B - I) * 0.4 + I * 1.0)
        self.assertAlmostEqual(scores["gull"]["expected"], (B - I) * 0.4 + I * 0.5)

    def test_past_years_weigh_three_quarters_and_recent_sightings_one(self):
        s = compute_expected_scores({"a": 2.0, "b": 1.0}, {"a": 1.0}, {"a": local(0.4, 100)})["a"]
        self.assertEqual((B, I, R), (0.75, 0.10, 0.25))
        for part, weight in {"local": 0.65, "inat": 0.10, "recent": 0.25}.items():
            self.assertAlmostEqual(s["weights"][part], weight, msg=part)
        self.assertAlmostEqual(s["expected"], 0.65 * 0.4 + 0.10 * 1.0 + 0.25 * 1.0)

    def test_inaturalist_gives_well_photographed_birds_a_small_boost(self):
        rates = {"often-photographed": local(0.3, 200), "rarely-photographed": local(0.3, 200)}
        scores = compute_expected_scores({"often-photographed": 9.0, "rarely-photographed": 1.0}, {}, rates)
        boost = scores["often-photographed"]["expected"] - scores["rarely-photographed"]["expected"]
        self.assertAlmostEqual(boost, I)

    def test_no_boost_for_birds_no_local_checklist_reported(self):
        s = compute_expected_scores({"out-of-season": 9.0, "b": 1.0}, {}, {"out-of-season": local(0.0, 200)})
        self.assertEqual(s["out-of-season"]["expected"], 0.0)
        self.assertEqual(s["out-of-season"]["weights"]["inat"], 0.0)

    def test_parts_add_up_to_the_score(self):
        scores = compute_expected_scores(
            {"x": 1.0, "y": 3.0, "hybrid": 2.0}, {"x": 0.7, "vagrant": 0.9},
            {"x": local(0.1, 30), "y": local(0.5, 30)}, recency_weight=0.4,
        )
        for name, s in scores.items():
            w = s["weights"]
            self.assertAlmostEqual(sum(w.values()), 1.0, msg=name)
            parts = w["local"] * s["local_rate"] + w["inat"] * s["inat_signal"] + w["recent"] * s["recent_signal"]
            self.assertAlmostEqual(parts, s["expected"], msg=name)

    def test_recent_bird_with_no_history_is_a_rarity_and_dampened(self):
        s = compute_expected_scores(self.baseline, {"vagrant": 1.0})["vagrant"]
        self.assertTrue(s["rarity_event"])
        self.assertAlmostEqual(s["expected"], R * 0.5)
        self.assertEqual(s["recent"], 1.0)  # the raw signal is still reported

    def test_scarce_bird_suddenly_reported_is_a_rarity(self):
        s = compute_expected_scores(self.baseline, {"scarce": 0.9})["scarce"]
        self.assertTrue(s["rarity_event"])
        self.assertAlmostEqual(s["expected"], R * 0.9 * 0.65)  # rarity dampening

    def test_regular_local_bird_is_never_a_rarity(self):
        s = compute_expected_scores({}, {"resident": 1.0}, {"resident": local(0.3, 80)})["resident"]
        self.assertFalse(s["rarity_event"])

    def test_confidence_levels(self):
        scores = compute_expected_scores(
            self.baseline,
            {"common": 0.5, "recent-only": 0.5},
            {"no-detections": local(0.0, 20)},
        )
        self.assertEqual(scores["common"]["confidence"], "High")       # history + recent
        self.assertEqual(scores["middling"]["confidence"], "Medium")   # history only
        self.assertEqual(scores["recent-only"]["confidence"], "Medium")
        self.assertEqual(scores["no-detections"]["confidence"], "Low")

    def test_zero_recency_weight_ignores_recent_sightings(self):
        scores = compute_expected_scores(self.baseline, {"common": 0.2, "vagrant": 1.0}, recency_weight=0)
        self.assertNotIn("vagrant", scores)                      # known only from recent sightings
        self.assertAlmostEqual(scores["common"]["expected"], 1.0)  # baseline signal alone
        self.assertEqual(scores["common"]["confidence"], "Medium")
        self.assertFalse(any(s["rarity_event"] for s in scores.values()))

    def test_partial_recency_weight_blends_and_stays_in_range(self):
        s = compute_expected_scores(self.baseline, {"middling": 1.0}, recency_weight=0.5)["middling"]
        self.assertAlmostEqual(s["expected"], (B * 0.5 + R * 0.5 * 1.0) / (B + R * 0.5))

    def test_full_recency_weight_is_the_original_formula(self):
        a = compute_expected_scores(self.baseline, {"common": 0.4})
        b = compute_expected_scores(self.baseline, {"common": 0.4}, recency_weight=1.0)
        self.assertEqual(a, b)

    def test_scores_stay_between_zero_and_one(self):
        scores = compute_expected_scores(
            {"a": 100.0, "b": 0.1}, {"a": 1.0, "c": 1.0}, {"a": local(1.0, 500), "d": local(0.0, 500)},
        )
        for s in scores.values():
            self.assertGreaterEqual(s["expected"], 0.0)
            self.assertLessEqual(s["expected"], 1.0 + 1e-9)
