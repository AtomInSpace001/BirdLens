"""How many eBird checklists people submitted inside each park in the four weeks
around a date, every year from 2010 to 2025.

Reads checklist_points.parquet, built by scripts/build_ebird_extras.py from the
same filtered checklists as rates20 and denom20: checklists per place (to a
thousandth of a degree) per ISO week. Each checklist sits in its own week once;
the four weeks are summed here, the same window rates20 uses.

A park is its PAD-US outline: one or more parcels, each a list of rings. A place
counts if it falls inside any of the park's parcels. Rings are read with the
even-odd rule, so a hole (often private land a park surrounds) is left out, and
two parcels that overlap don't count a place twice.

Data covers the lower 48 only; callers leave parks elsewhere without a count.
"""
import math
from datetime import date
from pathlib import Path

import duckdb
import numpy as np
from django.conf import settings

POINTS_FILE = "checklist_points.parquet"
SCALE = 1000                # places are stored as whole thousandths of a degree
WINDOW = (-2, -1, 0, 1)     # weeks around the target, as rates20's windows
WEEKS = 52
CHUNK = 1_000_000           # points x edges compared at once, to bound memory


def points_file() -> Path:
    return Path(settings.BIRDLENS_DATA_DIR) / POINTS_FILE


def available() -> bool:
    return points_file().exists()


def window_weeks(day: date) -> list[int]:
    """The four ISO weeks counted for a day (53 folds into 52, wrapping at the
    year's ends): week n-2 to n+1, as rates20's rolling windows."""
    week = min(day.isocalendar().week, WEEKS)
    return sorted((week - 1 + offset) % WEEKS + 1 for offset in WINDOW)


def _thousandths(degrees: float) -> int:
    """A coordinate as the file stores it: DuckDB's round(), halves away from zero."""
    return int(math.copysign(math.floor(abs(degrees) * SCALE + 0.5), degrees))


def count_at_places(places: list[tuple[float, float]], day: date) -> list[int] | None:
    """Checklists at each (lat, lon), to the thousandth of a degree, in the four
    weeks around a day. An eBird hotspot's checklists all carry its own point,
    so this is how much it's birded. None when the data file is missing."""
    path = points_file()
    if not path.exists():
        return None
    if not places:
        return []
    keys = [(_thousandths(lat), _thousandths(lon)) for lat, lon in places]
    weeks = ", ".join(str(w) for w in window_weeks(day))
    con = duckdb.connect()
    try:
        rows = con.execute(f"""
            SELECT lat_e3, lon_e3, sum(checklists)::BIGINT
            FROM read_parquet(?)
            WHERE wk IN ({weeks})
              AND lat_e3 BETWEEN ? AND ? AND lon_e3 BETWEEN ? AND ?
            GROUP BY lat_e3, lon_e3
        """, [str(path), min(k[0] for k in keys), max(k[0] for k in keys),
              min(k[1] for k in keys), max(k[1] for k in keys)]).fetchall()
    finally:
        con.close()
    counts = {(la, lo): n for la, lo, n in rows}
    return [int(counts.get(key, 0)) for key in keys]


def count_checklists(parks: dict, day: date) -> dict[str, int] | None:
    """{park: checklists} for each park with a usable outline. `parks` maps a
    name to its parcels, each a list of rings of [lon, lat] points. None when
    the data file is missing."""
    path = points_file()
    if not path.exists():
        return None
    parcels_of = {}
    for name, parcels in parks.items():
        usable = [rings for rings in ([r for r in map(_ring_array, parcel) if r is not None] for parcel in parcels)
                  if rings]
        if usable:
            parcels_of[name] = usable
    if not parcels_of:
        return {}
    rings = [ring for parcels in parcels_of.values() for parcel in parcels for ring in parcel]
    low = np.floor(np.min([ring.min(axis=0) for ring in rings], axis=0)).astype(int)
    high = np.ceil(np.max([ring.max(axis=0) for ring in rings], axis=0)).astype(int)

    weeks = ", ".join(str(w) for w in window_weeks(day))
    con = duckdb.connect()
    try:
        rows = con.execute(f"""
            SELECT lon_e3, lat_e3, sum(checklists)::BIGINT
            FROM read_parquet(?)
            WHERE wk IN ({weeks})
              AND lat_e3 BETWEEN ? AND ? AND lon_e3 BETWEEN ? AND ?
            GROUP BY lon_e3, lat_e3
        """, [str(path), int(low[1]), int(high[1]), int(low[0]), int(high[0])]).fetchall()
    finally:
        con.close()
    if rows:
        table = np.array(rows, dtype=np.float64)
        px, py, counts = table[:, 0], table[:, 1], table[:, 2]
    else:
        px = py = counts = np.empty(0)

    out = {}
    for name, parcels in parcels_of.items():
        inside = np.zeros(len(px), dtype=bool)
        for parcel in parcels:
            inside |= _inside_parcel(px, py, parcel)
        out[name] = int(counts[inside].sum())
    return out


def _ring_array(ring):
    """A ring of [lon, lat] points as a closed array in thousandths of a degree,
    or None if it isn't a usable ring."""
    try:
        points = np.array([[float(p[0]), float(p[1])] for p in ring], dtype=np.float64)
    except (TypeError, ValueError, IndexError, KeyError):
        return None
    if points.ndim != 2 or len(points) < 3 or not np.isfinite(points).all():
        return None
    if (points[0] != points[-1]).any():
        points = np.vstack([points, points[:1]])
    return points * SCALE


def _inside_parcel(px, py, rings):
    """Which points are inside a parcel: an odd number of its ring edges lie to
    their right (the even-odd rule, so holes are left out)."""
    inside = np.zeros(len(px), dtype=bool)
    for ring in rings:
        (x_min, y_min), (x_max, y_max) = ring.min(axis=0), ring.max(axis=0)
        # A point outside a ring's box crosses it an even number of times
        near = np.flatnonzero((px >= x_min) & (px <= x_max) & (py >= y_min) & (py <= y_max))
        if near.size:
            inside[near] ^= _odd_crossings(px[near], py[near], ring)
    return inside


def _odd_crossings(px, py, ring):
    x0, y0, x1, y1 = ring[:-1, 0], ring[:-1, 1], ring[1:, 0], ring[1:, 1]
    step = max(1, CHUNK // len(x0))
    odd = np.empty(len(px), dtype=bool)
    with np.errstate(divide="ignore", invalid="ignore"):
        for start in range(0, len(px), step):
            x, y = px[start:start + step, None], py[start:start + step, None]
            spans = (y0 > y) != (y1 > y)
            cross_x = x0 + (y - y0) * (x1 - x0) / (y1 - y0)
            odd[start:start + step] = (spans & (x < cross_x)).sum(axis=1) % 2 == 1
    return odd
