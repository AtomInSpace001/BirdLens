"""
Query local eBird detectability data: rates20.parquet and denom20.parquet.

Converts lat/lon to an EPSG:5070 Albers Equal Area grid cell, then reads, for
the cells around it in the target ISO week:
  - denom20: how many checklists were submitted (the denominator)
  - rates20: how many of those reported each species (rows exist only for
    species with at least one report)
Both files are needed: without denom20, "nobody reported it" (0%) can't be
told apart from "nobody went birding here" (no data).

Results are keyed by the dataset's eBird common names; callers map them to
scientific names via the taxonomy cache, plus RENAMED for names eBird has
since changed.

Data source: eBird Basic Dataset (June 2026), 2010-2025, CONUS only.
Grid: 20 km cells; wk 1-52 with 4-week centered rolling window.
"""
import math
from datetime import date, timedelta
from pathlib import Path

import duckdb
from django.conf import settings

# Dataset names eBird has changed since (the dataset predates a taxonomy
# update), with the scientific name the old and new names share. The current
# eBird list doesn't know the old names, so callers match these instead.
RENAMED = {
    "Willet": "Tringa semipalmata",                    # now Saltmarsh Willet
    "Marsh Wren": "Cistothorus palustris",             # now Eastern Marsh Wren
    "Painted Redstart": "Myioborus pictus",            # now Painted Whitestart
    "Slate-throated Redstart": "Myioborus miniatus",   # now Slate-throated Whitestart
    "Tufted Flycatcher": "Mitrephanes phaeocercus",    # now Tawny Tufted-Flycatcher
    "Cut-throat": "Amadina fasciata",                  # now Cut-throat Finch
    "Red-browed Firetail": "Neochmia temporalis",      # now Red-browed Finch
}

# Birds the dataset can't measure. In the US nearly every report of these is
# eBird's domestic form (Feral Pigeon, Domestic type), which the dataset
# leaves out, so their rates read near 0% even where they're everywhere
# (Rock Pigeon has 616 reports in the whole dataset). They get no local
# rate, so scoring falls back to iNaturalist for them.
NOT_COVERED = frozenset({
    "Rock Pigeon", "Muscovy Duck", "Graylag Goose", "Swan Goose",
    "Helmeted Guineafowl", "Red Junglefowl",
})

_transformer = None
_rates_path: str | None = None
# (cx, cy, cell radius, week) -> (total checklists, {species: detections})
_cache: dict[tuple, tuple[int, dict[str, int]]] = {}
# (cells, the bird's dataset names) -> its 52 weeks there (get_local_year)
_year_cache: dict[tuple, list[dict] | None] = {}
_species: frozenset[str] | None = None  # every species rates20 tracks
_national: dict[str, float] | None = None  # get_national_shares, read once


def _get_transformer():
    global _transformer
    if _transformer is None:
        from pyproj import Transformer
        _transformer = Transformer.from_crs("EPSG:4326", "EPSG:5070", always_xy=True)
    return _transformer


def _rates_file() -> str:
    global _rates_path
    if _rates_path is None:
        _rates_path = str(Path(settings.BIRDLENS_DATA_DIR) / "rates20.parquet")
    return _rates_path


def _denom_file() -> str:
    return str(Path(_rates_file()).with_name("denom20.parquet"))


CELL_M = 20_000  # grid cells are 20 km squares


def _to_albers(lat: float, lon: float) -> tuple[float, float]:
    """WGS84 lat/lon to EPSG:5070 Albers Equal Area metres (x, y)."""
    return _get_transformer().transform(lon, lat)


def _cells_within(lat: float, lon: float, radius_km: float) -> list[tuple[tuple[int, int], float]]:
    """Each grid cell the circle touches with the distance in metres from the
    place to the cell's nearest point (0 for the place's own cell, first)."""
    x, y = _to_albers(lat, lon)
    r = radius_km * 1000
    own = (math.floor(x / CELL_M), math.floor(y / CELL_M))
    cells = [(own, 0.0)]
    for cx in range(math.floor((x - r) / CELL_M), math.floor((x + r) / CELL_M) + 1):
        for cy in range(math.floor((y - r) / CELL_M), math.floor((y + r) / CELL_M) + 1):
            dx = max(cx * CELL_M - x, 0.0, x - (cx + 1) * CELL_M)
            dy = max(cy * CELL_M - y, 0.0, y - (cy + 1) * CELL_M)
            d = math.hypot(dx, dy)
            if (cx, cy) != own and d <= r:
                cells.append(((cx, cy), d))
    return cells


def searched_cells(lat: float, lon: float, radius_km: float) -> list[tuple[int, int]]:
    """Grid cells the search circle touches, the place's own cell first.

    A cell counts if any part of it lies within radius_km of the place, so
    a small search near the middle of a cell reads just that cell, and one
    near an edge or corner adds the cells it reaches into.
    """
    return [cell for cell, _ in _cells_within(lat, lon, radius_km)]


def _bounds(cells) -> list[int]:
    """[min cx, max cx, min cy, max cy] of the cells. Queries read that box,
    which lets DuckDB skip most of the file, and keep the cells in Python: a
    list of hundreds of cells, a wide area's, is slow to bind in SQL."""
    xs, ys = [c[0] for c in cells], [c[1] for c in cells]
    return [min(xs), max(xs), min(ys), max(ys)]


def week_window(target_date: date) -> tuple[date, date]:
    """First and last day, in the target year, of the weeks the data pools.

    Each week in the data is a centered 4-week window: week n holds
    checklists from weeks n-2 through n+1 of every year.
    """
    monday = target_date - timedelta(days=target_date.weekday())
    return monday - timedelta(weeks=2), monday + timedelta(weeks=2, days=-1)


def _date_to_week(d: date) -> int:
    """ISO week 1-52; week 53 folded into 52 to match pipeline convention."""
    return min(d.isocalendar()[1], 52)


def _latlon_to_cell(lat: float, lon: float) -> tuple[int, int]:
    """
    Project WGS84 lat/lon to EPSG:5070 Albers Equal Area, then bin into
    the 20 km grid used by rates20.parquet.

    Cell formula (from README): FLOOR(coord / 10000) >> 1
    The bitshift is necessary because Albers y goes negative south of origin;
    integer division would misbin those cells (rounds toward zero, not -inf).
    """
    x, y = _to_albers(lat, lon)
    cx = int(math.floor(x / 10000)) >> 1
    cy = int(math.floor(y / 10000)) >> 1
    return cx, cy


def _local_survey(
    lat: float, lon: float, radius_km: float, target_date: date,
) -> tuple[int, dict[str, int]] | None:
    """(checklists in the area that week, {common name: checklists reporting it}).

    Pools the cells the search circle touches (searched_cells). None on any
    error (missing files, projection failure, query error); errors aren't
    cached.
    """
    wk = _date_to_week(target_date)
    try:
        cells = searched_cells(lat, lon, radius_km)
    except Exception:
        return None

    cache_key = (tuple(sorted(cells)), wk)
    if cache_key in _cache:
        return _cache[cache_key]

    xs, ys = [c[0] for c in cells], [c[1] for c in cells]
    each_cell = " OR ".join(["(cx = ? AND cy = ?)"] * len(cells))
    where = f"wk = ? AND cx BETWEEN ? AND ? AND cy BETWEEN ? AND ? AND ({each_cell})"
    bounds = [wk, min(xs), max(xs), min(ys), max(ys), *(n for cell in cells for n in cell)]
    try:
        con = duckdb.connect()
        try:
            total = con.execute(
                f"SELECT COALESCE(SUM(checklists), 0)::BIGINT FROM read_parquet(?) WHERE {where}",
                [_denom_file(), *bounds],
            ).fetchone()[0]
            rows = con.execute(
                f"""
                SELECT species, SUM(detections)::BIGINT
                FROM read_parquet(?)
                WHERE {where}
                GROUP BY species
                """,
                [_rates_file(), *bounds],
            ).fetchall()
        finally:
            con.close()
    except Exception:
        return None

    result = (int(total), {species: int(det) for species, det in rows if species and det})
    _cache[cache_key] = result
    return result


def get_local_checklists(lat: float, lon: float, radius_km: float, target_date: date) -> int | None:
    """Checklists submitted near the place in the target week, 2010-2025.

    0 where nobody birded (or outside the lower 48, which the data doesn't
    cover); None when the data files are missing or unreadable, so callers
    can't tell either way.
    """
    survey = _local_survey(lat, lon, radius_km, target_date)
    return survey[0] if survey else None


def get_local_year(lat: float, lon: float, radius_km: float, names) -> list[dict] | None:
    """One bird's year near the place: for each week, how many checklists
    were submitted in the searched cells (2010-2025) and how many reported it.

    names: the bird's names in the dataset, i.e. its current eBird name and
    any older name it has in RENAMED (the dataset predates some renames).
    Returns 52 dicts {"wk", "checklists", "detections"} in week order, or
    None when the files are missing or unreadable, the bird isn't covered
    (NOT_COVERED), or nobody birded the area in any week (outside the lower
    48, the data has no checklists at all). Failures aren't cached.
    """
    names = sorted({name for name in names if name and name not in NOT_COVERED})
    if not names:
        return None
    try:
        cells = searched_cells(lat, lon, radius_km)
    except Exception:
        return None
    cache_key = (tuple(sorted(cells)), tuple(names))
    if cache_key in _year_cache:
        return _year_cache[cache_key]

    where = "cx BETWEEN ? AND ? AND cy BETWEEN ? AND ?"
    try:
        con = duckdb.connect()
        try:
            checklist_rows = con.execute(
                f"SELECT cx, cy, wk, SUM(checklists)::BIGINT FROM read_parquet(?) WHERE {where} GROUP BY cx, cy, wk",
                [_denom_file(), *_bounds(cells)],
            ).fetchall()
            detection_rows = con.execute(
                f"""
                SELECT cx, cy, wk, SUM(detections)::BIGINT
                FROM read_parquet(?)
                WHERE species IN ({", ".join("?" * len(names))}) AND {where}
                GROUP BY cx, cy, wk
                """,
                [_rates_file(), *names, *_bounds(cells)],
            ).fetchall()
        finally:
            con.close()
    except Exception:
        return None
    totals, found = _by_week(checklist_rows, cells), _by_week(detection_rows, cells)

    if not any(totals.values()):
        result = None
    else:
        result = [
            {"wk": wk, "checklists": int(totals.get(wk) or 0), "detections": int(found.get(wk) or 0)}
            for wk in range(1, 53)
        ]
    _year_cache[cache_key] = result
    return result


def _by_week(rows, cells) -> dict[int, int]:
    """Sums of (cx, cy, wk, n) rows by week, over the given cells only."""
    keep, weeks = set(cells), {}
    for cx, cy, wk, n in rows:
        if (cx, cy) in keep:
            weeks[wk] = weeks.get(wk, 0) + n
    return weeks


# A wide area around a place (a state, a county, a park): the smallest of these
# radii whose thinnest week of the year has enough checklists to read a season
# from, so it stays small where people bird a lot and grows where they don't
WIDE_MILES = (30, 50, 75, 100, 150)
WIDE_MIN_CHECKLISTS = 1000
KM_PER_MILE = 1.609344
_wide_cache: dict[tuple[float, float], int] = {}


def wide_radius_miles(lat: float, lon: float) -> int | None:
    """Miles around the place for a wide area: the first radius in WIDE_MILES
    whose every week has at least WIDE_MIN_CHECKLISTS checklists (a week with
    none counts as 0), else the widest. The same for every bird, so a region
    means one area whichever bird is asked about. None without the data files.
    Failures aren't cached."""
    key = (round(lat, 3), round(lon, 3))
    if key in _wide_cache:
        return _wide_cache[key]
    try:
        distance = dict(_cells_within(lat, lon, WIDE_MILES[-1] * KM_PER_MILE))
        con = duckdb.connect()
        try:
            rows = con.execute(
                """SELECT cx, cy, wk, SUM(checklists)::BIGINT FROM read_parquet(?)
                   WHERE cx BETWEEN ? AND ? AND cy BETWEEN ? AND ? GROUP BY cx, cy, wk""",
                [_denom_file(), *_bounds(distance)],
            ).fetchall()
        finally:
            con.close()
    except Exception:
        return None
    result = WIDE_MILES[-1]
    for miles in WIDE_MILES:
        reach = miles * KM_PER_MILE * 1000
        weeks = _by_week(rows, [cell for cell, d in distance.items() if d <= reach])
        if min(weeks.get(wk, 0) for wk in range(1, 53)) >= WIDE_MIN_CHECKLISTS:
            result = miles
            break
    if len(_wide_cache) >= 1024:
        _wide_cache.pop(next(iter(_wide_cache)))
    _wide_cache[key] = result
    return result


# Where nearby: the squares around a place, wider than any search radius so
# there are enough of them to compare (eBird's nearby limit is the same 50 km)
NEARBY_KM = 50
# A square with fewer checklists in the weeks asked about is shown as thin, never as 0%
MIN_SQUARE_CHECKLISTS = 20
_squares_cache: dict[tuple, list[dict] | None] = {}
_inverse = None


def _to_latlon(x: float, y: float) -> tuple[float, float]:
    global _inverse
    if _inverse is None:
        from pyproj import Transformer
        _inverse = Transformer.from_crs("EPSG:5070", "EPSG:4326", always_xy=True)
    lon, lat = _inverse.transform(x, y)
    return lat, lon


def get_local_squares(lat: float, lon: float, names, wk: int, extent_km: float = NEARBY_KM) -> list[dict] | None:
    """How often the bird is reported in each 20 km square within extent_km
    of the place, in week wk (a 4-week window, as everywhere in the data).

    Returns [{"corners": [[lat, lon] x 4], "checklists", "detections",
    "rate", "thin", "here"}] for squares with any checklists, "here" marking
    the place's own square; None without the data files, for birds the data
    can't measure, or where nobody birded at all. Failures aren't cached."""
    names = sorted({name for name in names if name and name not in NOT_COVERED})
    if not names:
        return None
    try:
        cells = searched_cells(lat, lon, extent_km)
    except Exception:
        return None
    key = (tuple(sorted(cells)), tuple(names), wk)
    if key in _squares_cache:
        return _squares_cache[key]
    xs, ys = [c[0] for c in cells], [c[1] for c in cells]
    box = [min(xs), max(xs), min(ys), max(ys), wk]
    where = "cx BETWEEN ? AND ? AND cy BETWEEN ? AND ? AND wk = ?"
    try:
        con = duckdb.connect()
        try:
            totals = {(cx, cy): n for cx, cy, n in con.execute(
                f"SELECT cx, cy, SUM(checklists)::BIGINT FROM read_parquet(?) WHERE {where} GROUP BY cx, cy",
                [_denom_file(), *box]).fetchall()}
            found = {(cx, cy): n for cx, cy, n in con.execute(
                f"""SELECT cx, cy, SUM(detections)::BIGINT FROM read_parquet(?)
                    WHERE species IN ({", ".join("?" * len(names))}) AND {where} GROUP BY cx, cy""",
                [_rates_file(), *names, *box]).fetchall()}
        finally:
            con.close()
    except Exception:
        return None
    squares = []
    for cell in cells:
        checklists = int(totals.get(cell) or 0)
        if not checklists:
            continue
        detections = int(found.get(cell) or 0)
        cx, cy = cell
        corners = [_to_latlon(x * CELL_M, y * CELL_M) for x, y in ((cx, cy), (cx + 1, cy), (cx + 1, cy + 1), (cx, cy + 1))]
        squares.append({
            "corners": [[round(a, 5), round(b, 5)] for a, b in corners],
            "checklists": checklists,
            "detections": detections,
            "rate": round(detections / checklists, 4),
            "thin": checklists < MIN_SQUARE_CHECKLISTS,
            "here": cell == cells[0],
        })
    result = squares or None
    if len(_squares_cache) >= 256:
        _squares_cache.pop(next(iter(_squares_cache)))
    _squares_cache[key] = result
    return result


def _tracked_species() -> frozenset[str]:
    """Every species in rates20, anywhere and any week (read once per process)."""
    global _species
    if _species is None:
        con = duckdb.connect()
        try:
            rows = con.execute("SELECT DISTINCT species FROM read_parquet(?)", [_rates_file()]).fetchall()
        finally:
            con.close()
        _species = frozenset(species for (species,) in rows if species)
    return _species


def get_national_shares() -> dict[str, float]:
    """How commonly each bird is reported across the lower 48: the share of
    all checklists in the data (every cell and week, 2010-2025) that report it.

    Keyed by the dataset's common names (see RENAMED); birds in NOT_COVERED
    are left out. Read once per process; {} when the files are missing or
    unreadable, which isn't cached.
    """
    global _national
    if _national is None:
        try:
            con = duckdb.connect()
            try:
                total = con.execute(
                    "SELECT COALESCE(SUM(checklists), 0)::BIGINT FROM read_parquet(?)", [_denom_file()],
                ).fetchone()[0]
                rows = con.execute(
                    "SELECT species, SUM(detections)::BIGINT FROM read_parquet(?) GROUP BY species",
                    [_rates_file()],
                ).fetchall()
            finally:
                con.close()
        except Exception:
            return {}
        if not total:
            return {}
        _national = {
            species: min(det / total, 1.0)
            for species, det in rows
            if species and det and species not in NOT_COVERED
        }
    return _national


def get_local_rates(
    lat: float,
    lon: float,
    radius_km: float,
    target_date: date,
) -> dict[str, dict]:
    """
    Encounter rates near the location in the target week, for every species
    the dataset tracks.

    rate = checklists reporting the species / all checklists submitted in the
    searched cells that week. Species nobody reported get rate 0.0, so callers
    should keep those only for birds they already expect at the place (the
    list covers the whole country).

    Returns {common_name: {"rate": float [0-1], "checklists": int}}, where
    "checklists" is the same area total for every species. Common names are
    the dataset's; see RENAMED. Birds in NOT_COVERED are left out.
    Returns {} on any error or when no checklists were submitted.
    """
    survey = _local_survey(lat, lon, radius_km, target_date)
    if not survey or survey[0] <= 0:
        return {}
    total, detections = survey
    try:
        tracked = _tracked_species()
    except Exception:
        tracked = frozenset()
    rates = {species: {"rate": 0.0, "checklists": total} for species in tracked}
    rates.update(
        (species, {"rate": min(det / total, 1.0), "checklists": total})
        for species, det in detections.items()
    )
    for species in NOT_COVERED:
        rates.pop(species, None)
    return rates
