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

Data source: eBird Basic Dataset (June 2026), 2013-2023, CONUS only.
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
_species: frozenset[str] | None = None  # every species rates20 tracks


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


CELL_KM = 20  # grid cells are 20 km squares


def _cell_radius(radius_km: float) -> int:
    """Cells searched in each direction from the place's own cell.

    At least 1, so a place near a cell edge still gets the cells beside it.
    """
    return max(1, math.ceil(radius_km / 10))


def searched_square_km(radius_km: float) -> int:
    """Side of the square of cells searched around a place for this radius."""
    return (2 * _cell_radius(radius_km) + 1) * CELL_KM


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
    x, y = _get_transformer().transform(lon, lat)
    cx = int(math.floor(x / 10000)) >> 1
    cy = int(math.floor(y / 10000)) >> 1
    return cx, cy


def _local_survey(
    lat: float, lon: float, radius_km: float, target_date: date,
) -> tuple[int, dict[str, int]] | None:
    """(checklists in the area that week, {common name: checklists reporting it}).

    Searches cells within ceil(radius_km / 10) cells in each direction, which
    gives a generous buffer at cell boundaries. None on any error (missing
    files, projection failure, query error); errors aren't cached.
    """
    wk = _date_to_week(target_date)
    try:
        cx, cy = _latlon_to_cell(lat, lon)
    except Exception:
        return None

    cell_r = _cell_radius(radius_km)
    cache_key = (cx, cy, cell_r, wk)
    if cache_key in _cache:
        return _cache[cache_key]

    where = "cx BETWEEN ? AND ? AND cy BETWEEN ? AND ? AND wk = ?"
    bounds = [cx - cell_r, cx + cell_r, cy - cell_r, cy + cell_r, wk]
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
