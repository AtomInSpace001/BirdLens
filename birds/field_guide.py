"""The species page's field guide: when a bird is around at a place, and
BirdLens field notes on where to look and how to photograph it.

Sounds and Wikipedia sections come from birds/services; the weekly counts
from sightings/services/local_rates.get_local_year.
"""
import json
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

from birds.utils import US_BIRDS_PATH, _family, get_species_category

FIELD_NOTES_PATH = Path(__file__).resolve().parent / "data" / "family_guides.json"

# A week with fewer checklists than this says too little to show a share
THIN_WEEK = 10
# Weeks at or above this fraction of the peak count as the bird's best season...
BEST_SHARE = 0.5
# ...or at this one, for a bird the first would call best most of the year: a
# Sandhill Crane's "mid-July to late June" is no season, its spring peak is
NARROW_SHARE = 0.75
# This many good weeks or more is "most of the year", for a bird or a hotspot
MOST_OF_THE_YEAR = 40
# So is a season this long (two thirds of the year) for a bird that never really
# leaves: one whose quietest week keeps this fraction of its peak. A visitor
# that does leave keeps its long season, which says when it's gone.
LONG_SEASON = 35
STAYS_SHARE = 0.1
# A dip this short doesn't split a season in two
SHORT_DIP = 2
# Fewer usable weeks than this and the year can't be described
MIN_USABLE_WEEKS = 13

NOTE_FIELDS = ("where_to_look", "watch_for", "best_time", "approach", "settings", "ethics")

GROUP_NAMES = {
    "raptor": "birds of prey",
    "waterbird": "waterbirds",
    "shorebird": "shorebirds",
    "warbler": "warblers",
    "hummingbird": "hummingbirds",
    "songbird": "songbirds",
    "other": "birds like this one",
}


# ── Field notes ──────────────────────────────────────────────────────────────

@lru_cache(maxsize=1)
def _notes() -> dict:
    return json.loads(FIELD_NOTES_PATH.read_text(encoding="utf-8"))


def get_field_notes(common_name: str, scientific_name: str) -> dict:
    """BirdLens field notes for the bird's family, or for its group (raptor,
    waterbird, ...) when the family has none. Every bird gets notes.

    Returns {"about": "Hawks, Eagles, and Kites", "family": "Accipitridae" or
    None, plus each of NOTE_FIELDS}.
    """
    notes = _notes()
    family = _family(common_name or "", scientific_name or "")
    if family in notes["families"]:
        return {"about": _family_names().get(family, family), "family": family, **notes["families"][family]}
    group = get_species_category(common_name or "", scientific_name or "")
    return {"about": GROUP_NAMES[group], "family": None, **notes["groups"][group]}


@lru_cache(maxsize=1)
def _family_names() -> dict[str, str]:
    """{family: English family name}, e.g. Accipitridae: Hawks, Eagles, and Kites."""
    families = json.loads(US_BIRDS_PATH.read_text(encoding="utf-8"))["families"]
    return {family: info["name"] for family, info in families.items()}


# ── When to see it here ──────────────────────────────────────────────────────

def _week_start(year: int, wk: int) -> date:
    """Monday of ISO week wk (the data's weeks are ISO weeks; 53 folds into 52)."""
    return date.fromisocalendar(year, min(wk, 52), 1)


def _week_first_day(year: int, wk: int) -> date:
    """The day a week is named by: its Monday, or January 1 when week 1
    starts in late December (2026's week 1 starts December 29, 2025)."""
    return max(_week_start(year, wk), date(year, 1, 1))


def _day_label(d: date) -> str:
    return f"{d.strftime('%B')} {d.day}"


def _percent(rate: float) -> str:
    if rate <= 0:
        return "0%"
    if rate < 0.01:
        return "under 1%"
    return f"{round(rate * 100)}%"


def _fine_percent(rate: float) -> str:
    """As _percent, but a tenth of a percent under 1%, so two small parts of
    the day can still be told apart ("0.9%" against "0.2%")."""
    if 0 < rate < 0.01:
        return "under 0.1%" if rate < 0.001 else f"{rate * 100:.1f}%"
    return _percent(rate)


def _part_of_month(d: date) -> str:
    month = d.strftime("%B")
    if d.day <= 10:
        return f"early {month}"
    if d.day <= 20:
        return f"mid-{month}"
    return f"late {month}"


def _span_words(first: date, last: date) -> str:
    """'in mid-May', 'from mid-April to late May'."""
    if (first.year, first.month) == (last.year, last.month):
        if first.day <= 10 and last.day > 20:
            return f"in {first.strftime('%B')}"
        start, end = _part_of_month(first), _part_of_month(last)
        if start == end:
            return f"in {start}"
        return f"from {start} to {end}"
    return f"from {_part_of_month(first)} to {_part_of_month(last)}"


def best_weeks_words(weeks: tuple[int, int] | None, peak: int, year: int) -> dict:
    """A hotspot's best weeks in words, for the bird page's places to go:
    {"when": "from late November to mid-February", "in mid-May", "most of
    the year" or "all year"; "peak": "early January"}. weeks: (first, last)
    ISO weeks, the last maybe in the next year, or None for the whole year."""
    peak_day = date.fromisocalendar(year, peak, 4)
    if weeks is None:
        when = "all year"
    elif (weeks[1] - weeks[0]) % 52 + 1 >= MOST_OF_THE_YEAR:
        when = "most of the year"
    else:
        first, last = weeks
        when = _span_words(date.fromisocalendar(year, first, 4),
                           date.fromisocalendar(year + (last < first), last, 4))
    return {"when": when, "peak": _part_of_month(peak_day)}


def _best_runs(bars: list[dict], threshold: float, dip: int = 0) -> list[list[dict]]:
    """Runs of consecutive weeks at or above threshold, joined across the new
    year (a winter bird's December and January are one season) and, for words,
    across dips of up to dip weeks."""
    good = [b["rate"] is not None and not b["thin"] and b["rate"] >= threshold for b in bars]
    for start in [i for i in range(len(good)) if not good[i] and good[i - 1]]:   # good[-1]: the year goes round
        gap = [(start + n) % len(good) for n in range(dip + 1)]
        end = next((n for n, i in enumerate(gap) if good[i]), None)
        for i in gap[:end or 0]:
            good[i] = True
    runs, current = [], []
    for bar, ok in zip(bars, good):
        if ok:
            current.append(bar)
        elif current:
            runs.append(current)
            current = []
    if current:
        runs.append(current)
    if len(runs) > 1 and good[0] and good[-1]:
        runs[0] = runs.pop() + runs[0]
    return runs


# How a summary names where its weeks come from: a place, or (with no place)
# the bird's range across the lower 48
WHERE_WORDS = {
    "here": {"in": "here", "all_year": "Here all year", "most_year": "Here most of the year",
             "best": "Best here"},
    "range": {"in": "across its US range", "all_year": "All year across its US range",
              "most_year": "Most of the year across its US range", "best": "Best across its US range"},
}


def season_chart(weeks: list[dict], target_date: date, where: str = "here") -> dict:
    """Chart data and a plain summary of a bird's year at a place, or (where
    "range") across its lower-48 range.

    weeks: get_local_year's or get_national_season's 52 weeks. Each bar gets
    its share of checklists (rate), the Monday it starts in the trip's year,
    and whether it rests on too few checklists to show (thin).
    """
    year = target_date.year
    bars = []
    for w in weeks:
        start = _week_start(year, w["wk"])
        checklists = w["checklists"]
        bars.append({
            "wk": w["wk"],
            "label": _day_label(_week_first_day(year, w["wk"])),
            # A week belongs to the month its Thursday is in, as ISO weeks do,
            # so week 1 is always January and week 52 December.
            "month": (start + timedelta(days=3)).month,
            "checklists": checklists,
            "detections": w["detections"],
            "rate": round(w["detections"] / checklists, 4) if checklists else None,
            "thin": checklists < THIN_WEEK,
        })
    trip_wk = min(target_date.isocalendar()[1], 52)
    usable = [b for b in bars if not b["thin"]]
    peak = max(usable, key=lambda b: b["rate"], default=None)
    shape, share = _shape(bars, usable, peak)
    return {
        "weeks": bars,
        "trip_week": trip_wk,
        "peak": peak["rate"] if peak else None,
        "peak_week": peak["wk"] if peak and peak["rate"] else None,
        "summary": _summary(shape, share, bars, usable, peak, year, WHERE_WORDS[where]),
        "headline": _headline(shape, share, bars, peak, year),
        # Its single best week, when it has a season to have one in
        "peak_label": peak["label"] if shape not in ("few", "never") else "",
        # A trip is to a place: across the range there's no trip week to judge
        "trip_note": _trip_note(bars[trip_wk - 1], peak, share) if where == "here" else "",
    }


def _shape(bars, usable, peak) -> tuple[str, float]:
    """What a bird's year looks like, and the fraction of its peak that marks
    its best weeks: "few", "never", "all_year", "seasonal", "narrowed" (around
    most of the year, with a clearer season at NARROW_SHARE) or "most_year"
    (without one)."""
    if len(usable) < MIN_USABLE_WEEKS:
        return "few", BEST_SHARE
    if peak["rate"] == 0:
        return "never", BEST_SHARE
    if min(b["rate"] for b in usable) >= BEST_SHARE * peak["rate"]:
        return "all_year", BEST_SHARE

    def good_weeks(share):
        return sum(len(run) for run in _best_runs(bars, share * peak["rate"]))

    stays = min(b["rate"] for b in usable) >= STAYS_SHARE * peak["rate"]
    if good_weeks(BEST_SHARE) < (LONG_SEASON if stays else MOST_OF_THE_YEAR):
        return "seasonal", BEST_SHARE
    if good_weeks(NARROW_SHARE) < MOST_OF_THE_YEAR:
        return "narrowed", NARROW_SHARE
    return "most_year", BEST_SHARE


def _best_spans(bars, peak, year, share) -> list[str]:
    """The bird's two strongest seasons as words, in calendar order from the
    year's start: ["from late April to late May", "in October"]."""
    runs = _best_runs(bars, share * peak["rate"], dip=SHORT_DIP)
    strongest = sorted(runs, key=lambda run: -sum(b["rate"] or 0 for b in run))[:2]
    strongest.sort(key=lambda run: run[0]["wk"])
    spans = []
    for run in strongest:
        first = _week_first_day(year, run[0]["wk"])
        end_year = year + 1 if run[-1]["wk"] < run[0]["wk"] else year  # crosses the new year
        last = _week_start(end_year, run[-1]["wk"]) + timedelta(days=6)  # that week's Sunday
        spans.append(_span_words(first, last))
    return spans


def _summary(shape, share, bars, usable, peak, year, words) -> str:
    if shape == "few":
        return f"Too few eBird checklists {words['in']} to show when it's around."
    if shape == "never":
        return f"Not reported on eBird checklists {words['in']} from 2010 to 2025."
    if shape == "all_year":
        low = min(b["rate"] for b in usable)
        return (f"{words['all_year']}, reported on {_percent(low)} to {_percent(peak['rate'])} "
                "of checklists each week.")
    peaks = f"peaks at {_percent(peak['rate'])} of checklists the week of {peak['label']}."
    if shape == "most_year":
        return f"{words['most_year']}; {peaks}"
    spans = " and ".join(_best_spans(bars, peak, year, share))
    if shape == "narrowed":
        return f"{words['most_year']}, especially {spans}; {peaks}"
    return f"{words['best']} {spans}; {peaks}"


def _headline(shape, share, bars, peak, year) -> str:
    """The best weeks in a few words, for the top of the bird page: "Late April
    to late May", "All year", "Most of the year, especially late February to
    late May"."""
    fixed = {"few": "Too few checklists to say", "never": "Not reported", "all_year": "All year",
             "most_year": "Most of the year"}
    if shape in fixed:
        return fixed[shape]
    spans = [span.removeprefix("from ").removeprefix("in ") for span in _best_spans(bars, peak, year, share)]
    words = " and ".join(spans)
    if shape == "narrowed":
        return f"{fixed['most_year']}, especially {words}"
    return words[0].upper() + words[1:]


def _trip_note(trip_bar: dict, peak: dict | None, share: float) -> str:
    if trip_bar["thin"]:
        return "Too few checklists here in your trip's week to say how likely it is."
    if not peak or not peak["rate"]:
        return ""
    rate = trip_bar["rate"]
    if rate >= share * peak["rate"]:
        return f"Your trip is in its best season here: reported on {_percent(rate)} of checklists that week."
    if rate > 0:
        return (f"In your trip's week it's reported on {_percent(rate)} of checklists, "
                f"below its peak of {_percent(peak['rate'])} here.")
    return "Not reported here in your trip's week in past years."


# ── What time of day ─────────────────────────────────────────────────────────

# Each part of the day as it reads after "Best" or "against 17%"
PART_PHRASES = {
    "before_sunrise": "before sunrise",
    "early": "in the first 2 hours after sunrise",
    "mid_morning": "in mid-morning",
    "midday": "at midday",
    "late": "in the last 2 hours before sunset",
    "after_sunset": "after sunset",
}
AREA_WORDS = {"here": "here", "nearby": "around here", "range": "across its US range"}
DAYLIGHT = ("early", "mid_morning", "midday", "late")
# A best part less than this many times the weakest one is no real best
CLEAR_BEST = 1.25
MIN_USABLE_PARTS = 3


def _time_verdict(tod: dict):
    """(shape, best, low, by_day): shape is "few", "never", "flat" or "best"."""
    usable = [p for p in tod["parts"] if not p["thin"] and p["rate"] is not None]
    if len(usable) < MIN_USABLE_PARTS:
        return "few", None, None, False
    best = max(usable, key=lambda p: p["rate"])
    if best["rate"] == 0:
        return "never", best, None, False
    daylight = [p for p in usable if p["key"] in DAYLIGHT]
    by_day = best["key"] in DAYLIGHT and len(daylight) >= 2
    low = min(daylight if by_day else usable, key=lambda p: p["rate"])
    if best["rate"] < CLEAR_BEST * low["rate"]:
        return "flat", best, low, by_day
    return "best", best, low, by_day


def time_of_day_where(tod: dict) -> str:
    """Where and when the parts come from: "around here in fall, its best season"."""
    words = f"{AREA_WORDS[tod['area']]} in {tod['season']}"
    return words + (", its best season" if tod.get("best_season") else "")


def time_of_day_summary(tod: dict) -> str:
    """The bird's best part of the day in plain words, from time_of_day's parts.

    A daytime bird is compared within daylight ("against 17% at midday"),
    which says how much going early matters; that it's rarely reported in the
    dark says nothing. A bird best in the dark is compared with the whole day.
    tod["best_season"]: the parts are from the bird's best season, not the trip's."""
    shape, best, low, by_day = _time_verdict(tod)
    where = time_of_day_where(tod)
    if shape == "few":
        return f"Too few eBird checklists {where} to say what time of day is best."
    if shape == "never":
        return f"Not reported on eBird checklists {where}."
    if shape == "flat":
        span = "time of daylight" if by_day else "time of day"
        return (f"About as likely at any {span} {where}: reported on {_fine_percent(low['rate'])} "
                f"to {_fine_percent(best['rate'])} of checklists.")
    return (f"Best {PART_PHRASES[best['key']]} {where}: reported on {_fine_percent(best['rate'])} of checklists "
            f"made then, against {_fine_percent(low['rate'])} {PART_PHRASES[low['key']]}.")


def time_of_day_headline(tod: dict) -> str:
    """The best part of the day in a few words: "First 2 hours after sunrise"."""
    shape, best, _, by_day = _time_verdict(tod)
    if shape == "few":
        return "Too few checklists to say"
    if shape == "never":
        return "Not reported"
    if shape == "flat":
        return "Any time of daylight" if by_day else "Any time of day"
    return best["label"]


def time_of_day_reported(tod: dict | None) -> bool:
    """Whether the parts say anything: enough checklists, and some reports."""
    return tod is not None and _time_verdict(tod)[0] in ("flat", "best")
