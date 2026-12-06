"""
Query local eBird detectability data from rates20.parquet.

Converts lat/lon to an EPSG:5070 Albers Equal Area grid cell, then reads
encounter rates for nearby cells in the target ISO week. Returns common-name
keyed results; callers must map to scientific names via the taxonomy cache.

Data source: eBird Basic Dataset (June 2026), 2013-2023, CONUS only.
Grid: 20 km cells; wk 1-52 with 4-week centered rolling window.
"""
import math
from datetime import date
from pathlib import Path

import duckdb
from django.conf import settings

_transformer = None
_rates_path: str | None = None
_cache: dict[tuple, dict[str, dict]] = {}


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


def get_local_rates(
    lat: float,
    lon: float,
    radius_km: float,
    target_date: date,
) -> dict[str, dict]:
    """
    Return encounter rates from rates20.parquet for the given location and week.

    Searches cells within ceil(radius_km / 10) cells in each direction, which
    gives a generous buffer at cell boundaries. Aggregates detections and
    checklists across all cells in the bounding box, then computes a pooled
    encounter rate for each species.

    Returns {common_name: {"rate": float [0-1], "checklists": int}}.
    Returns {} on any error (missing file, projection failure, query error).
    """
    wk = _date_to_week(target_date)

    try:
        cx, cy = _latlon_to_cell(lat, lon)
    except Exception:
        return {}

    # Expand 1 cell minimum; more for larger radii so we don't miss edge species
    cell_r = max(1, math.ceil(radius_km / 10))
    cache_key = (cx, cy, cell_r, wk)
    if cache_key in _cache:
        return _cache[cache_key]

    try:
        con = duckdb.connect()
        rows = con.execute(
            """
            SELECT
                species,
                SUM(detections)::BIGINT                                    AS total_det,
                SUM(checklists)::BIGINT                                    AS total_ck,
                SUM(detections)::DOUBLE / NULLIF(SUM(checklists), 0)       AS rate
            FROM read_parquet(?)
            WHERE cx BETWEEN ? AND ?
              AND cy BETWEEN ? AND ?
              AND wk = ?
            GROUP BY species
            HAVING SUM(checklists) > 0
            ORDER BY rate DESC
            """,
            [
                _rates_file(),
                cx - cell_r, cx + cell_r,
                cy - cell_r, cy + cell_r,
                wk,
            ],
        ).fetchall()
        con.close()
    except Exception:
        return {}

    result: dict[str, dict] = {
        row[0]: {"rate": float(row[3]), "checklists": int(row[2])}
        for row in rows
        if row[0] and row[3] is not None
    }
    _cache[cache_key] = result
    return result
