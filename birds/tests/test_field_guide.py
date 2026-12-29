"""The species page's field guide: the season chart and its words, and the
BirdLens field notes for each family."""
import json
from datetime import date

from django.test import SimpleTestCase

from birds.directory import missing_weeks
from birds.field_guide import (
    FIELD_NOTES_PATH,
    GROUP_NAMES,
    NOTE_FIELDS,
    best_weeks_words,
    get_field_notes,
    season_chart,
    time_of_day_headline,
    time_of_day_reported,
    time_of_day_summary,
)
from birds.utils import US_BIRDS_PATH
from sightings.services.time_of_day import PARTS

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

    def test_around_most_of_the_year_with_a_clearer_season(self):
        # A Sandhill Crane's year: over half its peak in all but a few weeks, so
        # its best weeks are those near the peak, not "mid-July to late June"
        crane = year({**weeks(1, 52, 0.022), **weeks(9, 20, 0.036), **weeks(26, 29, 0.017)}, checklists=1000)
        chart = season_chart(crane, TRIP, where="range")
        self.assertEqual(chart["headline"], "Most of the year, especially late February to mid-May")
        self.assertEqual(
            chart["summary"],
            "Most of the year across its US range, especially from late February to mid-May; "
            "peaks at 4% of checklists the week of February 23.",
        )
        self.assertEqual(chart["peak_label"], "February 23")
        here = season_chart(crane, TRIP)
        self.assertTrue(here["summary"].startswith("Here most of the year, especially from"), here["summary"])

    def test_a_trip_is_judged_by_the_clearer_season(self):
        crane = year({**weeks(1, 52, 0.22), **weeks(9, 20, 0.36), **weeks(26, 29, 0.17)})
        in_spring = season_chart(crane, date(2026, 4, 8))["trip_note"]
        in_fall = season_chart(crane, date(2026, 10, 7))["trip_note"]
        self.assertTrue(in_spring.startswith("Your trip is in its best season here"), in_spring)
        self.assertEqual(in_fall, "In your trip's week it's reported on 22% of checklists, below its peak of 36% here.")

    def test_a_long_season_is_most_of_the_year_only_if_the_bird_stays(self):
        # 38 good weeks either way: an eagle that thins out in late summer, and
        # a Surfbird that's gone by then
        season = {**weeks(40, 25, 0.16), **weeks(48, 14, 0.26)}
        stays = season_chart(year({**weeks(1, 52, 0.05), **season}), TRIP)
        leaves = season_chart(year({**weeks(1, 52, 0.01), **season}), TRIP)
        self.assertEqual(stays["headline"], "Most of the year, especially late November to mid-April")
        self.assertEqual(leaves["headline"], "Late September to late June")

    def test_a_short_dip_doesnt_split_a_season(self):
        dip = season_chart(year({**weeks(17, 35, 0.4), **weeks(24, 25, 0.1)}), TRIP)
        split = season_chart(year({**weeks(17, 35, 0.4), **weeks(24, 26, 0.1)}), TRIP)
        new_year = season_chart(year({**weeks(44, 10, 0.4), 52: 0.1, 1: 0.1}), TRIP)
        self.assertEqual(dip["headline"], "Mid-April to late August")
        self.assertEqual(split["headline"], "Mid-April to early June and late June to late August")
        self.assertEqual(new_year["headline"], "Late October to mid-March")

    def test_around_most_of_the_year_without_one(self):
        chart = season_chart(year({**weeks(1, 52, 0.3), **weeks(24, 30, 0.1)}), TRIP)
        self.assertEqual(chart["headline"], "Most of the year")
        self.assertEqual(chart["summary"],
                         "Here most of the year; peaks at 30% of checklists the week of January 1.")

    def test_never_reported(self):
        chart = season_chart(year({}), TRIP)
        self.assertEqual(chart["summary"], "Not reported on eBird checklists here from 2010 to 2025.")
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

    def test_weeks_the_data_leaves_a_bird_out_of_arent_zeros(self):
        grouse = year({**weeks(23, 4, 0.04), 22: 0.01})
        missing = missing_weeks({"Greater Sage-Grouse"})
        april, july = (season_chart(grouse, day, missing=missing) for day in (date(2027, 4, 15), date(2027, 7, 15)))
        self.assertEqual([b["wk"] for b in april["weeks"] if b["missing"]], list(range(5, 23)))
        self.assertTrue(all(b["thin"] for b in april["weeks"] if b["missing"]))
        self.assertIn("no reports of it from February to May", april["missing_note"])
        self.assertEqual(april["headline"], "All year")   # by the weeks there are
        self.assertEqual(april["trip_note"],
                         "Your trip falls in those weeks, so past years can't say how likely it is.")
        self.assertTrue(july["trip_note"].startswith("Your trip is in its best season here"))
        # Every other bird's year is whole
        self.assertIsNone(missing_weeks({"Sharp-tailed Grouse"}))
        self.assertEqual(season_chart(grouse, TRIP)["missing_note"], "")
        self.assertFalse(any(b["missing"] for b in season_chart(grouse, TRIP)["weeks"]))


    def test_across_the_range_names_no_place_and_no_trip(self):
        chart = season_chart(year(weeks(18, 22, 0.4)), TRIP, where="range")
        self.assertEqual(chart["summary"], "Best across its US range from late April to late May; "
                                           "peaks at 40% of checklists the week of April 27.")
        self.assertEqual(chart["trip_note"], "")

    def test_a_resident_across_the_range(self):
        chart = season_chart(year({**weeks(1, 52, 0.3), **weeks(25, 30, 0.2)}), TRIP, where="range")
        self.assertEqual(chart["summary"],
                         "All year across its US range, reported on 20% to 30% of checklists each week.")


    def test_headlines_say_the_best_weeks_in_a_few_words(self):
        self.assertEqual(season_chart(year({**weeks(1, 52, 0.02), **weeks(18, 22, 0.4)}), TRIP)["headline"],
                         "Late April to late May")
        self.assertEqual(season_chart(year({**weeks(17, 20, 0.2), **weeks(36, 40, 0.3)}), TRIP)["headline"],
                         "Mid-April to mid-May and late August to early October")
        self.assertEqual(season_chart(year(weeks(1, 52, 0.3)), TRIP)["headline"], "All year")
        self.assertEqual(season_chart(year({}), TRIP)["headline"], "Not reported")

    def test_the_peak_week_is_given_for_the_time_of_day_to_use(self):
        self.assertEqual(season_chart(year({**weeks(1, 52, 0.02), 38: 0.5}), TRIP)["peak_week"], 38)
        self.assertIsNone(season_chart(year({}), TRIP)["peak_week"])

    def test_the_single_best_week_is_named_when_it_has_a_season(self):
        chart = season_chart(year({**weeks(1, 52, 0.02), 38: 0.5}), TRIP)
        self.assertEqual(chart["peak_label"], chart["weeks"][37]["label"])
        self.assertTrue(chart["peak_label"])
        self.assertEqual(season_chart(year({}), TRIP)["peak_label"], "")
        self.assertEqual(season_chart(year(weeks(1, 52, 0.3), checklists=5), TRIP)["peak_label"], "")


def day_parts(rates, area="here", season="spring", checklists=100):
    """time_of_day's answer: rates for its six parts (None for no checklists)."""
    counts = checklists if isinstance(checklists, (list, tuple)) else [checklists] * 6
    return {"season": season, "area": area, "parts": [
        {"key": key, "label": label, "checklists": n, "detections": 0, "rate": r, "thin": n < 30}
        for (key, label), r, n in zip(PARTS, rates, counts)]}


class BestWeeksWordsTests(SimpleTestCase):
    """A hotspot's best weeks, as the bird page's places to go say them."""

    def test_a_winter_run_reads_into_the_next_year(self):
        # 2026-W47 is 19 November; 2027-W7 is 18 February; 2026-W52 is 24 December
        self.assertEqual(best_weeks_words((47, 7), 52, 2026),
                         {"when": "from mid-November to mid-February", "peak": "late December"})

    def test_a_short_run_reads_as_one_part_of_a_month(self):
        self.assertEqual(best_weeks_words((20, 20), 20, 2026), {"when": "in mid-May", "peak": "mid-May"})

    def test_the_whole_year(self):
        self.assertEqual(best_weeks_words(None, 2, 2026)["when"], "all year")

    def test_forty_weeks_or_more_is_most_of_the_year(self):
        self.assertEqual(best_weeks_words((10, 49), 30, 2026)["when"], "most of the year")
        self.assertEqual(best_weeks_words((45, 32), 1, 2026)["when"], "most of the year")
        self.assertTrue(best_weeks_words((10, 48), 30, 2026)["when"].startswith("from early March to "))


class TimeOfDaySummaryTests(SimpleTestCase):
    def test_a_dawn_bird_is_compared_with_the_rest_of_the_daylight(self):
        summary = time_of_day_summary(day_parts([0.05, 0.41, 0.3, 0.17, 0.25, 0.0]))
        self.assertEqual(summary, "Best in the first 2 hours after sunrise here in spring: reported on 41% "
                                  "of checklists made then, against 17% at midday.")

    def test_a_night_bird_is_compared_with_the_whole_day(self):
        summary = time_of_day_summary(day_parts([0.1, 0.03, 0.01, 0.02, 0.04, 0.4], season="winter"))
        self.assertEqual(summary, "Best after sunset here in winter: reported on 40% of checklists made then, "
                                  "against 1% in mid-morning.")

    def test_a_bird_found_all_day(self):
        summary = time_of_day_summary(day_parts([0.0, 0.32, 0.3, 0.3, 0.31, 0.0], area="nearby"))
        self.assertEqual(summary, "About as likely at any time of daylight around here in spring: "
                                  "reported on 30% to 32% of checklists.")

    def test_names_the_range_when_it_reads_the_range(self):
        summary = time_of_day_summary(day_parts([0.0, 0.4, 0.2, 0.1, 0.2, 0.0], area="range"))
        self.assertTrue(summary.startswith("Best in the first 2 hours after sunrise across its US range in spring"),
                        summary)

    def test_small_shares_keep_a_tenth_of_a_percent(self):
        summary = time_of_day_summary(day_parts([0.001, 0.003, 0.009, 0.006, 0.002, 0.0005], area="range"))
        self.assertEqual(summary, "Best in mid-morning across its US range in spring: reported on 0.9% of checklists "
                                  "made then, against 0.2% in the last 2 hours before sunset.")
        summary = time_of_day_summary(day_parts([0.0005, 0.001, 0.2, 0.001, 0.0002, 0.0]))
        self.assertTrue(summary.endswith("against under 0.1% in the last 2 hours before sunset."), summary)

    def test_thin_parts_are_left_out(self):
        # 3 of 4 checklists before sunrise is 75%, but says little
        summary = time_of_day_summary(day_parts([0.75, 0.4, 0.2, 0.1, 0.2, 0.0], checklists=[4] + [100] * 5))
        self.assertTrue(summary.startswith("Best in the first 2 hours after sunrise"), summary)

    def test_too_few_checklists_to_say(self):
        summary = time_of_day_summary(day_parts([0.5, 0.4, 0.2, 0.1, 0.2, 0.0], checklists=[4, 4, 4, 4, 100, 100]))
        self.assertEqual(summary, "Too few eBird checklists here in spring to say what time of day is best.")

    def test_never_reported(self):
        self.assertEqual(time_of_day_summary(day_parts([0.0] * 6)), "Not reported on eBird checklists here in spring.")
        self.assertFalse(time_of_day_reported(day_parts([0.0] * 6)))

    def test_says_when_the_parts_are_from_its_best_season(self):
        tod = {**day_parts([0.0, 0.1, 0.3, 0.1, 0.05, 0.0], area="range", season="fall"), "best_season": True}
        self.assertTrue(time_of_day_summary(tod).startswith(
            "Best in mid-morning across its US range in fall, its best season: reported on 30%"))

    def test_headlines(self):
        self.assertEqual(time_of_day_headline(day_parts([0.05, 0.41, 0.3, 0.17, 0.25, 0.0])),
                         "First 2 hours after sunrise")
        self.assertEqual(time_of_day_headline(day_parts([0.0, 0.32, 0.3, 0.3, 0.31, 0.0])), "Any time of daylight")
        self.assertEqual(time_of_day_headline(day_parts([0.0] * 6)), "Not reported")
        self.assertEqual(time_of_day_headline(day_parts([0.1] * 6, checklists=4)), "Too few checklists to say")
        self.assertTrue(time_of_day_reported(day_parts([0.0, 0.32, 0.3, 0.3, 0.31, 0.0])))
        self.assertFalse(time_of_day_reported(None))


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
