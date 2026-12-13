"""US places suggested as someone types: the states, counties and towns in
locations/data/us_places.tsv (scripts/build_us_places.py makes it) and, where
the local eBird data is installed, its hotspots, so parks and refuges too.

Nothing is asked of anyone while typing. Addresses, and anything else not
here, are looked up by geocoder once someone presses Search.
"""
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from core.geo import STATES
from sightings.services.best_places import CLOSED, hotspot_names

PLACES_FILE = Path(__file__).resolve().parent.parent / "data" / "us_places.tsv"
PLACES_SHOWN = 5
HOTSPOTS_SHOWN = 3
# One spelling for words that names write either way
SAME = {"saint": "st", "mount": "mt", "fort": "ft"}


@dataclass(frozen=True, slots=True)
class Place:
    kind: str       # "state", "county", "city" or "hotspot"
    title: str      # as shown: "Duvall, Washington"
    lat: float
    lon: float
    size: int       # people, or thereabouts
    name: str       # its folded words, each after a space: " duvall"
    state: str      # " wa washington"

    def answer(self) -> dict:
        return {"display_name": self.title, "lat": self.lat, "lon": self.lon, "kind": self.kind}


def words(text: str) -> list[str]:
    """Lowercase words without accents or punctuation, in one spelling."""
    plain = unicodedata.normalize("NFD", text.lower().replace("'", "").replace("’", ""))
    found = re.findall(r"[a-z0-9]+", "".join(c for c in plain if not unicodedata.combining(c)))
    return [SAME.get(w, w) for w in found]


def _spaced(text: str) -> str:
    return "".join(" " + w for w in words(text))


def _place(kind, name, code, lat, lon, size=0, county="") -> Place:
    state = STATES.get(code, "")
    title = ", ".join(part for part in (name, county and f"{county} County", state) if part)
    return Place(kind, title, float(lat), float(lon), int(size), _spaced(name or state), _spaced(f"{code} {state}"))


@lru_cache(maxsize=1)
def us_places() -> list[Place]:
    """Every state, county and town, the biggest first."""
    lines = PLACES_FILE.read_text(encoding="utf-8").splitlines()
    return sorted((_place(*line.split("\t")) for line in lines if line and line[0] != "#"),
                  key=lambda p: -p.size)


_hotspots: list[Place] = []
_hotspots_from = None


def hotspots() -> list[Place]:
    """The hotspots the public can visit, by name; [] without the local data."""
    global _hotspots, _hotspots_from
    named = hotspot_names()
    if named is not _hotspots_from:
        _hotspots = sorted(
            (_place("hotspot", h["name"], h["state_code"].removeprefix("US-"), h["lat"], h["lon"])
             for h in (named or {}).values() if not CLOSED.search(h["name"])),
            key=lambda p: (len(p.name), p.title))
        _hotspots_from = named
    return _hotspots


def suggest(query: str) -> list[dict]:
    """Places whose name has a word starting with the first word typed, and
    the rest of the words in its name or state ("duvall wa"). Towns, counties
    and states first, the biggest first, then hotspots; names that start as
    typed come before others."""
    typed = words(query)
    if not typed:
        return []
    starts = [" " + w for w in typed]
    whole = "".join(starts)

    def matching(places, most):
        first, others = [], []
        for p in places:
            if starts[0] not in p.name:
                continue
            text = p.name + p.state
            if not all(w in text for w in starts[1:]):
                continue
            (first if text.startswith(whole) else others).append(p)
            if len(first) == most:
                break
        return (first + others)[:most]

    return [p.answer() for p in matching(us_places(), PLACES_SHOWN) + matching(hotspots(), HOTSPOTS_SHOWN)]


def named_exactly(query: str) -> dict | None:
    """The one place with exactly this name and state ("Duvall, WA"), so it
    needn't be looked up; None when there's none, or more than one."""
    typed = "".join(" " + w for w in words(query))
    if not typed:
        return None
    found = [p for p in (*us_places(), *hotspots())
             if typed.startswith(p.name) and typed[len(p.name):] in _ways_to_say(p.state)]
    return found[0].answer() if len(found) == 1 else None


def _ways_to_say(state: str) -> tuple[str, str]:
    """" wa washington" as someone might end a place's name: " wa" or " washington"."""
    code, _, name = state[1:].partition(" ")
    return f" {code}", f" {name}"
