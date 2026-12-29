"""Bird first, when it matters: what a bird needs of a photographer at a time of
year, from data/bird_ethics.json. A bird's page says it for its date, and the
results page and a trip's plan for the birds likely there.

What holds all year is in the field notes (data/family_guides.json, "ethics")
and in the guide templates/learn/ethics.html.
"""
import calendar
import json
from functools import lru_cache
from pathlib import Path

from birds.utils import _family

NAMES_SHOWN = 4
LEK_MONTHS = {"from": 3, "to": 5}

RARE = "A rare bird draws crowds: keep to paths and off private land, and give it room."
LEKS = ("Watch only from your car or a blind that's already there: arrive at least an hour before sunrise, "
        "and leave after the birds do.")
# What a bird's own page says once it has said when it nests, by how it nests
NESTS = {
    "beach": "It nests on open beaches, often inside roped-off areas: stay outside the ropes and signs.",
    "colonies": "It nests in colonies, where one scare can empty many nests: watch from a distance, outside any ropes and signs.",
    "": "If adults call, circle you or don't come back to the nest, you're too close.",
}
# What to say of several birds in season, by how they nest: (what to call them, what to do)
SEVERAL = {
    "leks": ("Grouse on their leks", LEKS),
    "beach": ("Beach nesters", "Their eggs lie on open sand, often inside roped-off areas: stay outside the ropes and signs."),
    "colonies": ("Colony nesters", "One scare can empty many nests. If you come across a colony, watch from a distance, "
                                   "outside any ropes and signs."),
    "": ("In nesting season", "Some may be nesting here. If adults call, circle you or don't come back to the nest, "
                              "you're too close."),
}


@lru_cache(maxsize=1)
def _data() -> dict:
    data = json.loads((Path(__file__).resolve().parent / "data" / "bird_ethics.json").read_text(encoding="utf-8"))
    # By either name: iNaturalist's scientific names aren't always eBird's
    ways = {way: {name for pair in data[way].items() for name in pair} for way in ("beach", "colonies", "leks")}
    own = {name: bird for sci, bird in data["nesting"]["birds"].items() for name in (sci, bird["name"])}
    return {"far_north": data["far_north"], "families": data["nesting"]["families"], "own": own, **ways}


def _nesting(common: str, sci: str) -> tuple[dict | None, bool]:
    """(when the bird nests, whether those are its own months and not its family's)."""
    data = _data()
    own = data["own"].get(sci) or data["own"].get(common)
    return (own, True) if own else (data["families"].get(_family(common, sci)), False)


def _way(common: str, sci: str) -> str:
    """How it nests: "beach", "colonies", or "" for any other way."""
    return next((way for way in ("beach", "colonies") if {common, sci} & _data()[way]), "")


def _in(months: dict | None, day) -> bool:
    if not months:
        return False
    first, last = months["from"], months["to"]
    return first <= day.month <= last if first <= last else day.month >= first or day.month <= last


def _on_a_lek(common: str, sci: str, day) -> bool:
    return bool({common, sci} & _data()["leks"]) and _in(LEK_MONTHS, day)


def nests_far_north(common: str, sci: str) -> bool:
    """A bird that nearly always nests in the Arctic: seen farther south in its
    nesting season, it's on its way."""
    months, _ = _nesting(common, sci)
    return bool(months) and months.get("where") == _data()["far_north"]


def needs_most_room(common: str, sci: str) -> bool:
    """A grouse that gathers on leks, or a bird that nests on open beaches: worth
    a word even where it isn't among the likeliest birds."""
    return any({common, sci} & _data()[way] for way in ("leks", "beach"))


def _span(months: dict) -> str:
    return f"from {calendar.month_name[months['from']]} to {calendar.month_name[months['to']]}"


def for_bird(common: str, sci: str, day, nests_here=None) -> list[str]:
    """What the bird needs of you on this day, for its own page: a line for its
    lek and one for its nest, each only in its season. nests_here(common, sci):
    whether it stays to nest at the page's place, when it has one."""
    lines = []
    if _on_a_lek(common, sci, day):
        lines.append(f"Lek season: males display together at dawn {_span(LEK_MONTHS)}. {LEKS}")
    months, own = _nesting(common, sci)
    if _in(months, day) and (nests_here is None or nests_here(common, sci)):
        who = f"the {common} nests" if own else f"birds in the {common}'s family nest"
        where = months.get("where", "across much of the US")
        lines.append(f"Nesting season: {who} {_span(months)} {where}. {NESTS[_way(common, sci)]}")
    return lines


def for_birds(birds: list[dict], days: list, nests_here) -> list[dict]:
    """The same for the birds likely on these days, {"sci", "common"} each, by how
    they nest: [{"about", "birds", "more", "say"}], [] out of season. A grouse
    on its lek comes once."""
    found: dict[str, list[str]] = {}
    for bird in birds:
        common, sci = bird["common"], bird["sci"]
        if any(_on_a_lek(common, sci, day) for day in days):
            found.setdefault("leks", []).append(common)
        elif any(_in(_nesting(common, sci)[0], day) for day in days) and nests_here(common, sci):
            found.setdefault(_way(common, sci), []).append(common)
    return [{"about": about, "say": say, "birds": found[way][:NAMES_SHOWN], "more": len(found[way]) - NAMES_SHOWN}
            for way, (about, say) in SEVERAL.items() if way in found]
