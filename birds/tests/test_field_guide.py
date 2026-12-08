"""The species page's field guide: the season chart and its words, and the
BirdLens field notes for each family."""
import json
from datetime import date

from django.test import SimpleTestCase

from birds.field_guide import (
    FIELD_NOTES_PATH,
    GROUP_NAMES,
    NOTE_FIELDS,
    get_field_notes,
    season_chart,
)
from birds.utils import US_BIRDS_PATH

TRIP = date(2026, 5, 12)  # ISO week 20


def year(rates, checklists=100):
    """52 weeks of get_local_year rows. rates: {week: share} (others 0);
    checklists: a number for every week, or {week: number} (others 100)."""
    rows = []
    for wk in range(1, 53):
        total = checklists.get(wk, 100) if isinstance(checklists, dict) else checklists
        rows.append({"wk": wk, "checklists": total, "detections": round(rates.get(wk, 0) * total)})
    return rows


def weeks(first, last, share):
    """{week: share} for weeks first..last, running past week 52 into January."""
    span = range(first, last + 1) if first <= last else [*range(first, 53), *range(1, last + 1)]
    return {wk: share for wk in span}


class SeasonChartTests(SimpleTestCase):
    def test_bars_carry_the_share_of_checklists(self):
        chart = season_chart(year({20: 0.25}), TRIP)
        bar = chart["weeks"][19]
        self.assertEqual(len(chart["weeks"]), 52)
        self.assertEqual(bar["rate"], 0.25)
        self.assertEqual(bar["label"], "May 11")
        self.assertEqual(chart["peak"], 0.25)
        self.assertEqual(chart["trip_week"], 20)

    def test_weeks_with_few_checklists_are_marked_thin(self):
        chart = season_chart(year({}, checklists={3: 4, 4: 0}), TRIP)
        self.assertTrue(chart["weeks"][2]["thin"])
        self.assertEqual(chart["weeks"][2]["rate"], 0.0)
        self.assertIsNone(chart["weeks"][3]["rate"])
        self.assertFalse(chart["weeks"][4]["thin"])

    def test_a_thin_week_is_never_the_peak(self):
        # 3 of 4 checklists is 75%, but says little
        chart = season_chart(year({**weeks(18, 22, 0.4), 30: 0.75}, checklists={30: 4}), TRIP)
        self.assertEqual(chart["peak"], 0.4)

    def test_month_labels_follow_the_weeks_thursday(self):
        # Week 1 of 2026 starts on Monday 29 December 2025, but is January's,
        # and is named from January 1 rather than a date in the year before
        chart = season_chart(year({}), TRIP)
        self.assertEqual(chart["weeks"][0]["label"], "January 1")
        self.assertEqual(chart["weeks"][1]["label"], "January 5")
        self.assertEqual(chart["weeks"][0]["month"], 1)
        self.assertEqual(chart["weeks"][51]["month"], 12)

    def test_a_trip_in_week_53_reads_week_52(self):
        self.assertEqual(season_chart(year({}), date(2026, 12, 31))["trip_week"], 52)

    def test_summer_visitor(self):
        chart = season_chart(year({**weeks(1, 52, 0.02), **weeks(18, 22, 0.4)}), TRIP)
        self.assertEqual(
            chart["summary"],
            "Best here from late April to late May; peaks at 40% of checklists the week of April 27.",
        )

    def test_winter_visitor_season_runs_across_the_new_year(self):
        chart = season_chart(year(weeks(44, 15, 0.5)), date(2026, 12, 8))
        self.assertTrue(chart["summary"].startswith("Best here from late October to mid-April;"),
                        chart["summary"])

    def test_spring_and_fall_migrant_has_two_seasons(self):
        chart = season_chart(year({**weeks(17, 20, 0.2), **weeks(36, 40, 0.3)}), TRIP)
        self.assertTrue(
            chart["summary"].startswith("Best here from mid-April to mid-May and from late August to early October;"),
            chart["summary"],
        )

    def test_resident(self):
        chart = season_chart(year({**weeks(1, 52, 0.3), **weeks(25, 30, 0.2)}), TRIP)
        self.assertEqual(chart["summary"], "Here all year, reported on 20% to 30% of checklists each week.")

    def test_never_reported(self):
        chart = season_chart(year({}), TRIP)
        self.assertEqual(chart["summary"], "Not reported on eBird checklists here from 2013 to 2023.")
        self.assertEqual(chart["trip_note"], "")

    def test_too_few_checklists_to_say(self):
        quiet = {wk: 2 for wk in range(1, 53) if wk > 10}
        chart = season_chart(year({1: 0.5}, checklists=quiet), TRIP)
        self.assertEqual(chart["summary"], "Too few eBird checklists here to show when it's around.")
        self.assertEqual(chart["trip_note"],
                         "Too few checklists here in your trip's week to say how likely it is.")

    def test_small_shares_read_as_under_one_percent(self):
        chart = season_chart(year({**weeks(1, 52, 0.005), **weeks(18, 22, 0.4)}, checklists=1000), TRIP)
        self.assertEqual(chart["weeks"][0]["rate"], 0.005)
        self.assertEqual(season_chart(year({**weeks(1, 52, 0.005), **weeks(18, 22, 0.4)}, checklists=1000),
                                      date(2026, 1, 5))["trip_note"],
                         "In your trip's week it's reported on under 1% of checklists, below its peak of 40% here.")

    def test_trip_in_the_best_season(self):
        chart = season_chart(year(weeks(18, 22, 0.4)), TRIP)
        self.assertEqual(chart["trip_note"],
                         "Your trip is in its best season here: reported on 40% of checklists that week.")

    def test_trip_outside_the_season(self):
        chart = season_chart(year(weeks(30, 34, 0.4)), TRIP)
        self.assertEqual(chart["trip_note"], "Not reported here in your trip's week in past years.")


class FieldNotesTests(SimpleTestCase):
    def test_a_family_with_notes_gets_its_own(self):
        notes = get_field_notes("Red-tailed Hawk", "Buteo jamaicensis")
        self.assertEqual(notes["family"], "Accipitridae")
        self.assertEqual(notes["about"], "Hawks, Eagles, and Kites")
        for field in NOTE_FIELDS:
            self.assertTrue(notes[field], field)

    def test_other_birds_get_their_groups_notes(self):
        notes = get_field_notes("Yellow-billed Cuckoo", "Coccyzus americanus")
        self.assertIsNone(notes["family"])
        self.assertIn(notes["about"], GROUP_NAMES.values())
        for field in NOTE_FIELDS:
            self.assertTrue(notes[field], field)

    def test_unknown_birds_still_get_notes(self):
        notes = get_field_notes("", "")
        self.assertIsNone(notes["family"])
        self.assertTrue(notes["approach"])

    def test_notes_file_is_complete(self):
        notes = json.loads(FIELD_NOTES_PATH.read_text(encoding="utf-8"))
        families = json.loads(US_BIRDS_PATH.read_text(encoding="utf-8"))["families"]
        self.assertEqual(set(notes["groups"]), set(GROUP_NAMES))
        for name, entry in [*notes["families"].items(), *notes["groups"].items()]:
            with self.subTest(name):
                self.assertEqual(set(entry), set(NOTE_FIELDS))
                self.assertTrue(all(isinstance(entry[f], str) and entry[f].strip() for f in NOTE_FIELDS))
        unknown = set(notes["families"]) - set(families)
        self.assertFalse(unknown, f"Not eBird families in us_birds.json: {unknown}")
