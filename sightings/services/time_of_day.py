"""What time of day a bird is most often reported: for a place and season, the
share of eBird checklists made in each part of the day that reported it.

Reads hours60.parquet and hours60_denom.parquet, built by
scripts/build_ebird_extras.py from the same filtered checklists as rates20:
checklists of 2 hours or less, each placed by its midpoint in one of six parts
of the day, set by that day's sun where it was made (7 AM is full daylight in
June and dawn in December). Counts are per 60 km block (the migration map's)
and season (columns bx and by_: BY is a word in SQL), 2010 to 2025,
lower 48 only.

A place reads its own block. When that has too few checklists in the season,
it pools the blocks around it, and failing that the bird's whole US range for
the season, and says which it used.
"""
from datetime import date
from pathlib import Path

import duckdb
from django.conf import settings

from sightings.services.local_rates import CELL_M, NOT_COVERED, _to_albers

HOURS_FILE = "hours60.parquet"
DENOM_FILE = "hours60_denom.parquet"
BLOCK_CELLS = 3
PARTS = (
    ("before_sunrise", "Before sunrise"),
    ("early", "First 2 hours after sunrise"),
    ("mid_morning", "Mid-morning"),
    ("midday", "Midday"),
    ("late", "Last 2 hours before sunset"),
    ("after_sunset", "After sunset"),
)
SEASONS = {1: "winter", 2: "spring", 3: "summer", 4: "fall"}
SEASON_OF_MONTH = {12: 1, 1: 1, 2: 1, 3: 2, 4: 2, 5: 2, 6: 3, 7: 3, 8: 3, 9: 4, 10: 4, 11: 4}
# A part of the day with fewer checklists than this says little on its own
MIN_PART_CHECKLISTS = 30
# An area needs this many checklists in the season, across the day, to stand alone
MIN_AREA_CHECKLISTS = 400
# Rings of blocks pooled around a thin place: its own, then 3 x 3, then 5 x 5
RINGS = (0, 1, 2)

_national_cache: dict[tuple, dict | None] = {}


def _files() -> tuple[Path, Path]:
    folder = Path(settings.BIRDLENS_DATA_DIR)
    return folder / HOURS_FILE, folder / DENOM_FILE


def available() -> bool:
    return all(path.exists() for path in _files())


def season_of(day: date) -> int:
    return SEASON_OF_MONTH[day.month]


def block_of(lat: float, lon: float) -> tuple[int, int]:
    x, y = _to_albers(lat, lon)
    return (int(x // CELL_M) // BLOCK_CELLS, int(y // CELL_M) // BLOCK_CELLS)


def get_time_of_day(lat: float | None, lon: float | None, names, day: date) -> dict | None:
    """The bird's six parts of the day in day's season: at the place (pooling
    nearby blocks when it's thin), or across its US range without a place or
    when even the pooled area is thin. None without the data files, for birds
    the data can't measure, or when nothing qualifies.

    Returns {"season", "area": "here" | "nearby" | "range", "parts": [...]},
    each part {"key", "label", "checklists", "detections", "rate", "thin"}."""
    names = sorted({n for n in names if n and n not in NOT_COVERED})
    if not names or not available():
        return None
    season = season_of(day)
    try:
        if lat is not None and lon is not None:
            bx, by = block_of(lat, lon)
            for ring, area in zip(RINGS, ("here", "nearby", "nearby")):
                blocks = [(bx + dx, by + dy) for dx in range(-ring, ring + 1) for dy in range(-ring, ring + 1)]
                parts = _parts(names, season, blocks)
                if sum(p["checklists"] for p in parts) >= MIN_AREA_CHECKLISTS:
                    return {"season": SEASONS[season], "area": area, "parts": parts}
        return _range(tuple(names), season)
    except duckdb.Error:
        return None


def _parts(names, season, blocks) -> list[dict]:
    hours, denom = _files()
    con = duckdb.connect()
    try:
        con.execute("CREATE TEMP TABLE wanted (bx INTEGER, by_ INTEGER)")
        con.executemany("INSERT INTO wanted VALUES (?, ?)", blocks)
        checklists = dict(con.execute("""
            SELECT part, sum(checklists)::BIGINT FROM read_parquet(?) d
            JOIN wanted USING (bx, by_) WHERE season = ? GROUP BY part
        """, [str(denom), season]).fetchall())
        detections = dict(con.execute(f"""
            SELECT part, sum(detections)::BIGINT FROM read_parquet(?) h
            JOIN wanted USING (bx, by_)
            WHERE season = ? AND species IN ({", ".join("?" * len(names))}) GROUP BY part
        """, [str(hours), season, *names]).fetchall())
    finally:
        con.close()
    return _as_parts(checklists, detections)


def _range(names: tuple, season: int) -> dict | None:
    """Across the blocks that reported the bird in the season: its range then,
    so a bird of one corner of the country isn't diluted by all the rest."""
    key = (names, season)
    if key in _national_cache:
        return _national_cache[key]
    hours, denom = _files()
    con = duckdb.connect()
    try:
        rows = con.execute(f"""
            WITH seen AS (
                SELECT bx, by_, part, sum(detections) AS detections FROM read_parquet(?)
                WHERE season = ? AND species IN ({", ".join("?" * len(names))})
                GROUP BY bx, by_, part
            ), blocks AS (SELECT DISTINCT bx, by_ FROM seen)
            SELECT d.part, sum(d.checklists)::BIGINT,
                   (SELECT sum(detections)::BIGINT FROM seen s WHERE s.part = d.part)
            FROM read_parquet(?) d JOIN blocks USING (bx, by_)
            WHERE d.season = ? GROUP BY d.part
        """, [str(hours), season, *names, str(denom), season]).fetchall()
    finally:
        con.close()
    if not rows:
        result = None
    else:
        result = {"season": SEASONS[season], "area": "range",
                  "parts": _as_parts({p: c for p, c, _ in rows}, {p: d or 0 for p, _, d in rows})}
    _national_cache[key] = result
    return result


def _as_parts(checklists: dict, detections: dict) -> list[dict]:
    parts = []
    for number, (key, label) in enumerate(PARTS, start=1):
        n = int(checklists.get(number) or 0)
        found = int(detections.get(number) or 0)
        parts.append({
            "key": key,
            "label": label,
            "checklists": n,
            "detections": found,
            "rate": round(found / n, 4) if n else None,
            "thin": n < MIN_PART_CHECKLISTS,
        })
    return parts
