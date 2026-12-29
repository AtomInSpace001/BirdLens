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
from functools import lru_cache
from pathlib import Path

import duckdb
from django.conf import settings

from core.dates import iso_week
from core.geo import KM_PER_MILE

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

CELL_M = 20_000  # grid cells are 20 km squares
BLOCK_CELLS = 3  # the migration map and the times of day pool blocks of 3 x 3 cells: 60 km across

# (cx, cy, cell radius, week) -> (total checklists, {species: detections})
_cache: dict[tuple, tuple[int, dict[str, int]]] = {}
# (cells, the bird's dataset names) -> its 52 weeks there (get_local_year)
_year_cache: dict[tuple, list[dict] | None] = {}
_species: frozenset[str] | None = None  # every species rates20 tracks
_national: dict[str, float] | None = None  # get_national_shares, read once


def covered_names(names) -> list[str]:
    """Of a bird's names in the dataset, those it can measure (not NOT_COVERED), sorted."""
    return sorted({name for name in names if name and name not in NOT_COVERED})


def keep(cache: dict, key, value, limit: int):
    """Put an answer in a cache of at most limit answers, dropping the oldest; returns it."""
    if len(cache) >= limit:
        cache.pop(next(iter(cache)))
    cache[key] = value
    return value


def data_file(name: str, by: str = "") -> str:
    """The path of one of the local eBird data files.

    by: "birds" or "places", for the file's copy sorted that way (manage.py
    sort_data). A page finds its rows there in a few MB, where the file itself
    takes up to 300 MB of reading. It's the file itself where there's no copy, or
    only one made from an older file."""
    file = Path(settings.BIRDLENS_DATA_DIR) / name
    if by:
        copy = file.with_stem(f"{file.stem}_{by}")
        made = _last_changed(copy)
        if made and made >= _last_changed(file):
            return str(copy)
    return str(file)


def _last_changed(file: Path) -> int:
    try:
        return file.stat().st_mtime_ns
    except OSError:
        return 0


def _rates_file(by: str) -> str:
    return data_file("rates20.parquet", by)


def _denom_file() -> str:
    return data_file("denom20.parquet")


@lru_cache(maxsize=None)
def _transformer(source: str, target: str):
    from pyproj import Transformer
    return Transformer.from_crs(source, target, always_xy=True)


def _to_albers(lat: float, lon: float) -> tuple[float, float]:
    """WGS84 lat/lon to EPSG:5070 Albers Equal Area metres (x, y)."""
    return _transformer("EPSG:4326", "EPSG:5070").transform(lon, lat)


def to_lonlat(x: float, y: float) -> tuple[float, float]:
    """EPSG:5070 Albers metres back to (lon, lat)."""
    return _transformer("EPSG:5070", "EPSG:4326").transform(x, y)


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


def _local_survey(
    lat: float, lon: float, radius_km: float, target_date: date,
) -> tuple[int, dict[str, int]] | None:
    """(checklists in the area that week, {common name: checklists reporting it}).

    Pools the cells the search circle touches (searched_cells). None on any
    error (missing files, projection failure, query error); errors aren't
    cached.
    """
    wk = iso_week(target_date)
    try:
        cells = searched_cells(lat, lon, radius_km)
    except Exception:
        return None

    cache_key = (tuple(sorted(cells)), wk)
    if cache_key in _cache:
        return _cache[cache_key]

    each_cell = " OR ".join(["(cx = ? AND cy = ?)"] * len(cells))
    where = f"wk = ? AND cx BETWEEN ? AND ? AND cy BETWEEN ? AND ? AND ({each_cell})"
    bounds = [wk, *_bounds(cells), *(n for cell in cells for n in cell)]
    try:
        with duckdb.connect() as con:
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
                [_rates_file("places"), *bounds],
            ).fetchall()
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
    names = covered_names(names)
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
        with duckdb.connect() as con:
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
                [_rates_file("birds"), *names, *_bounds(cells)],
            ).fetchall()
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
        with duckdb.connect() as con:
            rows = con.execute(
                """SELECT cx, cy, wk, SUM(checklists)::BIGINT FROM read_parquet(?)
                   WHERE cx BETWEEN ? AND ? AND cy BETWEEN ? AND ? GROUP BY cx, cy, wk""",
                [_denom_file(), *_bounds(distance)],
            ).fetchall()
    except Exception:
        return None
    result = WIDE_MILES[-1]
    for miles in WIDE_MILES:
        reach = miles * KM_PER_MILE * 1000
        weeks = _by_week(rows, [cell for cell, d in distance.items() if d <= reach])
        if min(weeks.get(wk, 0) for wk in range(1, 53)) >= WIDE_MIN_CHECKLISTS:
            result = miles
            break
    return keep(_wide_cache, key, result, 1024)


# Where nearby: the squares around a place, wider than any search radius so
# there are enough of them to compare (eBird's nearby limit is the same 50 km)
NEARBY_KM = 50
# A square with fewer checklists in the weeks asked about is shown as thin, never as 0%
MIN_SQUARE_CHECKLISTS = 20
_squares_cache: dict[tuple, list[dict] | None] = {}


def get_local_squares(lat: float, lon: float, names, wk: int, extent_km: float = NEARBY_KM) -> list[dict] | None:
    """How often the bird is reported in each 20 km square within extent_km
    of the place, in week wk (a 4-week window, as everywhere in the data).

    Returns [{"corners": [[lat, lon] x 4], "checklists", "detections",
    "rate", "thin", "here"}] for squares with any checklists, "here" marking
    the place's own square; None without the data files, for birds the data
    can't measure, or where nobody birded at all. Failures aren't cached."""
    names = covered_names(names)
    if not names:
        return None
    try:
        cells = searched_cells(lat, lon, extent_km)
    except Exception:
        return None
    key = (tuple(sorted(cells)), tuple(names), wk)
    if key in _squares_cache:
        return _squares_cache[key]
    box = [*_bounds(cells), wk]
    where = "cx BETWEEN ? AND ? AND cy BETWEEN ? AND ? AND wk = ?"
    try:
        with duckdb.connect() as con:
            totals = {(cx, cy): n for cx, cy, n in con.execute(
                f"SELECT cx, cy, SUM(checklists)::BIGINT FROM read_parquet(?) WHERE {where} GROUP BY cx, cy",
                [_denom_file(), *box]).fetchall()}
            found = {(cx, cy): n for cx, cy, n in con.execute(
                f"""SELECT cx, cy, SUM(detections)::BIGINT FROM read_parquet(?)
                    WHERE species IN ({", ".join("?" * len(names))}) AND {where} GROUP BY cx, cy""",
                [_rates_file("birds"), *names, *box]).fetchall()}
    except Exception:
        return None
    squares = []
    for cell in cells:
        checklists = int(totals.get(cell) or 0)
        if not checklists:
            continue
        detections = int(found.get(cell) or 0)
        cx, cy = cell
        corners = [to_lonlat(x * CELL_M, y * CELL_M) for x, y in ((cx, cy), (cx + 1, cy), (cx + 1, cy + 1), (cx, cy + 1))]
        squares.append({
            "corners": [[round(lat, 5), round(lon, 5)] for lon, lat in corners],
            "checklists": checklists,
            "detections": detections,
            "rate": round(detections / checklists, 4),
            "thin": checklists < MIN_SQUARE_CHECKLISTS,
            "here": cell == cells[0],
        })
    return keep(_squares_cache, key, squares or None, 256)


def _tracked_species() -> frozenset[str]:
    """Every species in rates20, anywhere and any week (read once per process)."""
    global _species
    if _species is None:
        with duckdb.connect() as con:
            rows = con.execute("SELECT DISTINCT species FROM read_parquet(?)", [_rates_file("birds")]).fetchall()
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
            with duckdb.connect() as con:
                total = con.execute(
                    "SELECT COALESCE(SUM(checklists), 0)::BIGINT FROM read_parquet(?)", [_denom_file()],
                ).fetchone()[0]
                rows = con.execute(
                    "SELECT species, SUM(detections)::BIGINT FROM read_parquet(?) GROUP BY species",
                    [_rates_file("birds")],
                ).fetchall()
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


# A place with fewer checklists than this in a week also counts those around it,
# out to the first radius in WIDE_MILES with enough, as if they were AREA_WEIGHT
# checklists of its own. Tried on 60 well-covered places cut down to 15 checklists
# each: 7.5 of the true top 10 birds right in December, against 6.8 from the area
# alone and 4.2 from blending their own with iNaturalist's records.
MIN_WEEK_CHECKLISTS = 50
AREA_WEIGHT = 10
_area_cache: dict[tuple, tuple] = {}


def get_area_rates(
    lat: float, lon: float, radius_km: float, target_date: date,
) -> tuple[int, dict[str, dict], frozenset[str]] | None:
    """Encounter rates for a place with too few checklists of its own in the
    target week, helped by the smallest area around it with MIN_WEEK_CHECKLISTS.

    Returns (miles, rates, here). rates has get_local_rates' shape, "checklists"
    being the area's, and adds what each "rate" is made of: "own_detections" and
    "own_checklists" here, "area_rate" in the area (which holds them). here is the
    birds ever reported, in any week, in the squares the search itself touches:
    the wider area says how often a bird is about at this time of year, not that
    it lives at this place (a reservoir's ducks, 50 miles off). None when even
    the widest area has too few, or on an error; errors aren't cached.
    """
    wk = iso_week(target_date)
    try:
        own = searched_cells(lat, lon, radius_km)
        key = (own[0], round(lat, 3), round(lon, 3), round(radius_km), wk)
        if key in _area_cache:
            return _area_cache[key]
        distance = dict(_cells_within(lat, lon, WIDE_MILES[-1] * KM_PER_MILE))
        box = "cx BETWEEN ? AND ? AND cy BETWEEN ? AND ?"
        with duckdb.connect() as con:
            checklists = {(cx, cy): int(n) for cx, cy, n in con.execute(
                f"SELECT cx, cy, SUM(checklists)::BIGINT FROM read_parquet(?) WHERE wk = ? AND {box} GROUP BY cx, cy",
                [_denom_file(), wk, *_bounds(distance)]).fetchall()}
            for miles in WIDE_MILES:
                cells = {cell for cell, d in distance.items() if d <= miles * KM_PER_MILE * 1000} | set(own)
                total = sum(checklists.get(cell, 0) for cell in cells)
                if total >= MIN_WEEK_CHECKLISTS:
                    break
            else:
                return None
            detections = con.execute(
                f"""SELECT cx, cy, species, SUM(detections)::BIGINT FROM read_parquet(?)
                    WHERE wk = ? AND {box} GROUP BY cx, cy, species""",
                [_rates_file("places"), wk, *_bounds(cells)]).fetchall()
            ever = con.execute(
                f"SELECT DISTINCT cx, cy, species FROM read_parquet(?) WHERE {box} AND detections > 0",
                [_rates_file("places"), *_bounds(own)]).fetchall()
        found: dict[str, int] = {}
        found_here: dict[str, int] = {}
        for cx, cy, species, n in detections:
            for counts, where in ((found, cells), (found_here, own)):
                if (cx, cy) in where:
                    counts[species] = counts.get(species, 0) + int(n or 0)
        own_total = sum(checklists.get(cell, 0) for cell in own)
        rates = {}
        for species in _tracked_species() - NOT_COVERED:
            area, mine = min(found.get(species, 0) / total, 1.0), found_here.get(species, 0)
            rates[species] = {
                "rate": min((mine + AREA_WEIGHT * area) / (own_total + AREA_WEIGHT), 1.0), "checklists": total,
                "own_detections": mine, "own_checklists": own_total, "area_rate": area,
            }
    except Exception:
        return None
    here = frozenset(species for cx, cy, species in ever if (cx, cy) in own)
    return keep(_area_cache, key, (miles, rates, here), 256)
