"""Where and when a bird is likeliest anywhere in the US: the eBird hotspots
whose checklists report it most reliably, each in its own best four weeks,
from the hotspot file (rates_hs, 2010 to 2025; see hotspot_rates).

A plain share favours a quiet hotspot: 3 reports on 3 checklists is 100%.
So hotspots are ranked by the low end of a 99% Wilson interval around their
share, which asks more of a share the fewer checklists it rests on: 96% of
300 checklists ranks above 100% of 65. A hotspot close to a better one is
left out, so one park or valley doesn't fill the list, and so is one whose
eBird name says the public can't get in.

The hotspot files hold only eBird's ids; hotspot_names.parquet, made by
scripts/build_hotspot_names.py, gives each one's name, state and place.
"""
import math
import re
import threading
from pathlib import Path

import duckdb

from core.lookups import LookupCache

from .ebird import _distance_km
from .hotspot_rates import MIN_CHECKLISTS, RATES_FILE, _path
from .local_rates import NOT_COVERED

NAMES_FILE = "hotspot_names.parquet"
Z = 2.576              # the low end of a 99% interval
MIN_DETECTIONS = 3     # fewer reports in a hotspot's best weeks are likely strays
SHOWN = 6
MIN_APART_KM = 60      # a hotspot this close to a better one is the same trip
WINDOW_SHARE = 0.75    # a hotspot's best weeks: those around its peak at this share of it or more
# eBird's names mark hotspots the public can't simply visit: "(Limited access)",
# "(restricted access)", "Private property", "access by permit only"
CLOSED = re.compile(
    r"\b(limited|restricted|no public|no)\s+access\b|\baccess\s+(is\s+)?(limited|restricted|by permit)"
    r"|\bpermit\s+(only|required)\b|\bprivate\b|\bclosed to (the )?public\b",
    re.IGNORECASE,
)
STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts",
    "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
    "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico",
    "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}
# Each bird's answer, not its whole ranking: a common bird's runs to 10,000 hotspots
_best = LookupCache(ttl=24 * 3600)
_names: dict | None = None
_names_key = None
_names_lock = threading.Lock()


def wilson_low(detections: int, checklists: int, z: float = Z) -> float:
    """The low end of the Wilson interval around detections / checklists."""
    if checklists <= 0:
        return 0.0
    p = detections / checklists
    z2 = z * z
    centre = p + z2 / (2 * checklists)
    spread = z * math.sqrt(p * (1 - p) / checklists + z2 / (4 * checklists * checklists))
    return max(0.0, (centre - spread) / (1 + z2 / checklists))


def _wrap(wk: int) -> int:
    return (wk - 1) % 52 + 1


def best_weeks(weeks: dict[int, tuple[int, int]], peak: int) -> tuple[int, int] | None:
    """The run of weeks around peak where the share stays at WINDOW_SHARE of
    the peak's or more, joined across the new year: (first, last), or None
    when that's the whole year. A week without enough checklists ends it.

    weeks: {wk: (detections, checklists)}, the weeks with enough checklists."""
    d, n = weeks[peak]
    floor = WINDOW_SHARE * d / n

    def strong(wk):
        found = weeks.get(wk)
        return found is not None and found[0] / found[1] >= floor

    first = last = peak
    while _wrap(first - 1) != last and strong(_wrap(first - 1)):
        first = _wrap(first - 1)
    while _wrap(last + 1) != first and strong(_wrap(last + 1)):
        last = _wrap(last + 1)
    return None if _wrap(last + 1) == first else (first, last)


def rank_hotspots(names) -> list[dict] | None:
    """Every hotspot that reported the bird often enough, the likeliest first:
    [{"loc_id", "week" (its best), "detections", "checklists" (that week),
    "score" (wilson_low), "weeks" (best_weeks)}].

    names: the bird's names in the dataset, summed. None for birds the data
    can't measure (NOT_COVERED). Raises without the file or on a read error."""
    names = sorted({name for name in names if name and name not in NOT_COVERED})
    if not names:
        return None
    con = duckdb.connect()
    try:
        rows = con.execute(
            f"""SELECT "LOCALITY ID", wk, SUM(detections)::BIGINT, MAX(checklists)::BIGINT
                FROM read_parquet(?) WHERE species IN ({", ".join("?" * len(names))})
                GROUP BY 1, 2 HAVING MAX(checklists) >= ?""",
            [_path(RATES_FILE), *names, MIN_CHECKLISTS],
        ).fetchall()
    finally:
        con.close()
    by_hotspot: dict[str, dict[int, tuple[int, int]]] = {}
    for loc, wk, d, n in rows:
        by_hotspot.setdefault(loc, {})[int(wk)] = (int(d), int(n))
    ranked = []
    for loc, weeks in by_hotspot.items():
        wk, (d, n) = max(weeks.items(), key=lambda item: (wilson_low(*item[1]), -item[0]))
        if d < MIN_DETECTIONS:
            continue
        ranked.append({"loc_id": loc, "week": wk, "detections": d, "checklists": n,
                       "score": wilson_low(d, n), "weeks": best_weeks(weeks, wk)})
    ranked.sort(key=lambda h: (-h["score"], h["loc_id"]))
    return ranked


def hotspot_names() -> dict[str, dict] | None:
    """{loc_id: {"name", "lat", "lon", "state_code", "state"}} for every
    hotspot in the data, read once per process (again when the file changes).
    None without the file or on a read error."""
    global _names, _names_key
    path = Path(_path(NAMES_FILE))
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (stat.st_size, stat.st_mtime_ns)
    with _names_lock:
        if _names is None or _names_key != key:
            con = duckdb.connect()
            try:
                rows = con.execute("SELECT loc_id, name, state_code, lat, lon FROM read_parquet(?)",
                                   [str(path)]).fetchall()
            except duckdb.Error:
                return None
            finally:
                con.close()
            _names = {
                loc: {"name": name, "state_code": code, "state": STATES.get(code.removeprefix("US-"), ""),
                      "lat": lat, "lon": lon}
                for loc, name, code, lat, lon in rows
            }
            _names_key = key
        return _names


def places_available(names) -> bool:
    """Whether get_best_places can answer for the bird: one of its names is
    one the data measures, and the hotspot and names files are there. Only
    looks at the files, so a page can ask before offering the places."""
    if not any(name and name not in NOT_COVERED for name in names):
        return False
    return all(Path(_path(name)).is_file() for name in (RATES_FILE, NAMES_FILE))


def get_best_places(names, shown: int = SHOWN) -> dict | None:
    """The bird's best hotspots across the US, each at least MIN_APART_KM from
    a better one, leaving out those the public can't visit: {"places":
    [rank_hotspots' fields plus hotspot_names']}. None without the files, for
    birds the data can't measure, or on a read error. Kept a day per bird,
    and asked again as soon as the names file changes."""
    names = tuple(sorted({name for name in names if name}))
    try:
        stat = Path(_path(NAMES_FILE)).stat()
        stamp = (stat.st_size, stat.st_mtime_ns)
    except OSError:
        stamp = None
    return _best.lookup((names, shown, stamp), _find_best_places, names, shown)


def _find_best_places(names, shown: int) -> dict | None:
    ranked = rank_hotspots(names)
    named = hotspot_names() if ranked is not None else None
    if named is None:
        return None
    places = []
    for h in ranked:
        info = named.get(h["loc_id"])
        if not info or CLOSED.search(info["name"]):
            continue
        if any(_distance_km(info["lat"], info["lon"], p["lat"], p["lon"]) < MIN_APART_KM for p in places):
            continue
        places.append({**h, **info})
        if len(places) >= shown:
            break
    return {"places": places}
