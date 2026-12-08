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
# Weeks at or above this fraction of the peak count as the bird's best season
BEST_SHARE = 0.5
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


def _best_runs(bars: list[dict], threshold: float) -> list[list[dict]]:
    """Runs of consecutive weeks at or above threshold, joined across the new
    year (a winter bird's December and January are one season)."""
    good = [b["rate"] is not None and not b["thin"] and b["rate"] >= threshold for b in bars]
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


def season_chart(weeks: list[dict], target_date: date) -> dict:
    """Chart data and a plain summary of a bird's year at a place.

    weeks: get_local_year's 52 weeks. Each bar gets its share of checklists
    (rate), the Monday it starts in the trip's year, and whether it rests on
    too few checklists to show (thin).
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
    return {
        "weeks": bars,
        "trip_week": trip_wk,
        "peak": peak["rate"] if peak else None,
        "summary": _summary(bars, usable, peak, year),
        "trip_note": _trip_note(bars[trip_wk - 1], peak),
    }


def _summary(bars, usable, peak, year) -> str:
    if len(usable) < MIN_USABLE_WEEKS:
        return "Too few eBird checklists here to show when it's around."
    if peak["rate"] == 0:
        return "Not reported on eBird checklists here from 2013 to 2023."
    low = min(b["rate"] for b in usable)
    if low >= BEST_SHARE * peak["rate"]:
        return (f"Here all year, reported on {_percent(low)} to {_percent(peak['rate'])} "
                "of checklists each week.")
    runs = _best_runs(bars, BEST_SHARE * peak["rate"])
    # The two strongest seasons, in calendar order from the year's start
    strongest = sorted(runs, key=lambda run: -sum(b["rate"] for b in run))[:2]
    strongest.sort(key=lambda run: run[0]["wk"])
    spans = []
    for run in strongest:
        first = _week_first_day(year, run[0]["wk"])
        end_year = year + 1 if run[-1]["wk"] < run[0]["wk"] else year  # crosses the new year
        last = _week_start(end_year, run[-1]["wk"]) + timedelta(days=6)  # that week's Sunday
        spans.append(_span_words(first, last))
    return (f"Best here {' and '.join(spans)}; peaks at {_percent(peak['rate'])} "
            f"of checklists the week of {peak['label']}.")


def _trip_note(trip_bar: dict, peak: dict | None) -> str:
    if trip_bar["thin"]:
        return "Too few checklists here in your trip's week to say how likely it is."
    if not peak or not peak["rate"]:
        return ""
    rate = trip_bar["rate"]
    if rate >= BEST_SHARE * peak["rate"]:
        return f"Your trip is in its best season here: reported on {_percent(rate)} of checklists that week."
    if rate > 0:
        return (f"In your trip's week it's reported on {_percent(rate)} of checklists, "
                f"below its peak of {_percent(peak['rate'])} here.")
    return "Not reported here in your trip's week in past years."
