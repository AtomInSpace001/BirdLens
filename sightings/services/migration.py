"""A bird's year across the lower 48, for its migration map.

From the same local eBird data as the rest of BirdLens (rates20 and
denom20: 20 km cells, ISO weeks, 2010-2025), pooled into 60 km blocks of
3 x 3 cells so that each block rests on enough checklists:

- the range, week by week: the share of checklists in each block that
  reported the bird;
- spring and fall arrows, one path per flyway: where the centre of the
  bird's reports sits every two weeks, drawn only where it moves far.

One centre for the whole country would mislead: a bird with eastern and
western populations (Swainson's Thrush) would get a centre between them,
in places it never goes. So each flyway gets its own path. The flyways
here are longitude bands, a rough stand-in for the US Fish and Wildlife
Service's four flyways.

The arrows follow where birders report the bird, not individual birds,
and the data covers the lower 48 states only: birds that winter further
south seem to vanish in winter.
"""
import hashlib
import math
import os
import string
import threading
from datetime import date
from pathlib import Path

import duckdb

from sightings.services import local_rates
from sightings.services.local_rates import CELL_M, NOT_COVERED

BLOCK_CELLS = 3                       # a block is 3 x 3 cells: 60 km across
BLOCK_M = BLOCK_CELLS * CELL_M
MIN_BLOCK_CHECKLISTS = 20             # fewer, and a block's share says little
# One-off reports are mostly strays (a Broad-winged Hawk in Nevada): a block
# counts only when the bird is on at least this many of its checklists, and
# at least this share of them
MIN_BLOCK_REPORTS = 2
MIN_BLOCK_SHARE = 0.005

# West-to-east longitude bands standing in for the four flyways
FLYWAYS = (
    ("Pacific", -180.0, -112.0),
    ("Central", -112.0, -95.0),
    ("Mississippi", -95.0, -84.0),
    ("Atlantic", -84.0, 0.0),
)
# The part of the country each flyway band covers, as the Migration page names it
FLYWAY_REGIONS = {
    "Pacific": "the Far West",
    "Central": "the Rockies and Great Plains",
    "Mississippi": "the Midwest and Mississippi Valley",
    "Atlantic": "the East",
}
SEASONS = (
    ("spring", range(8, 25, 2)),      # late February to mid-June, every two weeks
    ("fall", range(30, 49, 2)),       # late July to early December
)
# A flyway gets arrows only if it holds a fair part of the bird (strays in a
# flyway, a few percent of its reports, would draw arrows that mean nothing)
MIN_FLYWAY_SHARE = 0.15
# A point on a path counts only in weeks when the flyway holds a fair part of
# its own peak (a handful of early arrivals moves the centre around)
MIN_POINT_SHARE = 0.2
MIN_POINT_BLOCKS = 5
MIN_MOVE_KM = 250                     # shorter shifts aren't drawn
# A path keeps only the stretch where the bird moves: weeks within this of
# where it starts, or of the farthest it gets, are trimmed off its ends
TRIM_KM = 50
KM_PER_MILE = 1.60934
# Present this many weeks of the year, and no arrows: it stays put
RESIDENT_WEEKS = 40
# Birds on fewer checklists than this across the lower 48 (1 in 50,000) are
# strays with a report or two, whose maps would be all but empty. Every bird
# above it has squares to show.
MIN_MAP_SHARE = 0.00002

COMPASS = ("north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest")
# Most migration runs north in spring and south in fall. A path the other way
# mostly shows where and when birders look rather than birds moving (many
# are owls, found mostly when they call), though some birds do wander north
# after nesting. A bird's own map marks such paths; the
# Migration page's list leaves them out.
AGAINST_SEASON = {"spring": "south", "fall": "north"}

# Each week goes to the page as one character per block (a widespread bird is
# reported in over 2,000 blocks, and 52 weeks of numbers would be half a
# megabyte): "0" = not reported, "1" = under 1%, then 1% steps up to the
# last character, which means 60% or more.
CODES = string.digits + string.ascii_uppercase + string.ascii_lowercase

_inverse = None
_block_totals = None
_cache: dict = {}
_CACHE_SIZE = 32
# Every bird's flyway sums (see _flyway_sums), read once per process, and
# the paths drawn from them for the last year asked about
_all_sums: dict | None = None
_all_paths: dict = {}
_all_lock = threading.Lock()


def _to_lonlat(x: float, y: float) -> tuple[float, float]:
    global _inverse
    if _inverse is None:
        from pyproj import Transformer
        _inverse = Transformer.from_crs("EPSG:5070", "EPSG:4326", always_xy=True)
    return _inverse.transform(x, y)


def _checklists_by_block() -> dict:
    """{(wk, bx, by): checklists}, for the whole country (read once per process)."""
    global _block_totals
    if _block_totals is None:
        con = duckdb.connect()
        try:
            rows = con.execute(
                f"""SELECT wk, floor(cx / {BLOCK_CELLS})::INT, floor(cy / {BLOCK_CELLS})::INT,
                           SUM(checklists)::BIGINT
                    FROM read_parquet(?) GROUP BY ALL""",
                [local_rates._denom_file()],
            ).fetchall()
        finally:
            con.close()
        _block_totals = {(wk, bx, by): n for wk, bx, by, n in rows}
    return _block_totals


def _reports_by_block(names: list[str]) -> dict:
    """{(wk, bx, by): checklists reporting the bird}."""
    con = duckdb.connect()
    try:
        rows = con.execute(
            f"""SELECT wk, floor(cx / {BLOCK_CELLS})::INT, floor(cy / {BLOCK_CELLS})::INT,
                       SUM(detections)::BIGINT
                FROM read_parquet(?)
                WHERE species IN ({", ".join("?" * len(names))})
                GROUP BY ALL""",
            [local_rates._rates_file(), *names],
        ).fetchall()
    finally:
        con.close()
    return {(wk, bx, by): n for wk, bx, by, n in rows}


def get_migration(names, year: int | None = None) -> dict | None:
    """The bird's year across the lower 48, or None when the data files are
    missing or the bird isn't in them.

    names: the bird's names in the dataset (its eBird name and any older
    one; see local_rates.RENAMED).

    Returns {
      "blocks": [[lon, lat] x 4 corners, flattened], one per block it was ever reported in
      "weeks": 52 strings, one character per block (see CODES): the share
               of checklists reporting it; "0" = not reported, too few
               checklists, or only a stray report or two
      "labels": ["January 5", ...],                 each week's Monday, in `year`
      "paths": [{"flyway", "season", "points": [[lon, lat, wk], ...],
                 "miles", "direction", "against_season", "summary"}],   spring first, west to east
      "note": "" or why there are no arrows,
    }
    Failures aren't cached.
    """
    names = sorted({n for n in names if n and n not in NOT_COVERED})
    if not names:
        return None
    year = year or date.today().year
    key = (tuple(names), year)
    if key in _cache:
        return _cache[key]
    try:
        checklists = _checklists_by_block()
        reports = _reports_by_block(names)
    except Exception:
        return None
    result = _build(reports, checklists, year) if reports else None
    if len(_cache) >= _CACHE_SIZE:
        _cache.pop(next(iter(_cache)))
    _cache[key] = result
    return result


def _build(reports: dict, checklists: dict, year: int) -> dict:
    # Shares per block and week, where there were enough checklists to say
    shares = {}
    for (wk, bx, by), n in reports.items():
        total = checklists.get((wk, bx, by), 0)
        if n >= MIN_BLOCK_REPORTS and total >= MIN_BLOCK_CHECKLISTS and n / total >= MIN_BLOCK_SHARE:
            shares[(wk, bx, by)] = n / total
    blocks = sorted({(bx, by) for _, bx, by in shares})
    index = {block: i for i, block in enumerate(blocks)}
    centres = {block: _block_centre(*block) for block in blocks}

    weeks = [[CODES[0]] * len(blocks) for _ in range(52)]
    for (wk, bx, by), share in shares.items():
        if 1 <= wk <= 52:
            weeks[wk - 1][index[(bx, by)]] = _code(share)

    paths = _paths_from_sums(_flyway_sums(shares, centres), year)
    weeks_present = sum(1 for row in weeks if len(row) - row.count(CODES[0]) >= MIN_POINT_BLOCKS)
    if paths:
        note = ""
    elif weeks_present >= RESIDENT_WEEKS:
        note = "It stays in much the same places all year in the lower 48, so there are no arrows to draw."
    else:
        note = "Its reports don't shift far enough, often enough, to draw its migration."
    return {
        "blocks": [_block_corners(*block) for block in blocks],
        "weeks": ["".join(row) for row in weeks],
        "labels": [_week_label(year, wk) for wk in range(1, 53)],
        "paths": paths,
        "note": note,
    }


def _code(share: float) -> str:
    if share < 0.01:
        return CODES[1]
    return CODES[min(round(share * 100) + 1, len(CODES) - 1)]


def _block_centre(bx: int, by: int) -> tuple[float, float, float, float]:
    """(x, y) in Albers metres and (lon, lat) of a block's middle."""
    x, y = (bx + 0.5) * BLOCK_M, (by + 0.5) * BLOCK_M
    return (x, y, *_to_lonlat(x, y))


def _block_corners(bx: int, by: int) -> list[float]:
    """The block's corners as lon, lat, lon, lat, ... (to about a kilometre:
    neighbouring blocks round a shared corner the same way, so no gaps)."""
    corners = []
    for dx, dy in ((0, 0), (1, 0), (1, 1), (0, 1)):
        lon, lat = _to_lonlat((bx + dx) * BLOCK_M, (by + dy) * BLOCK_M)
        corners += [round(lon, 2), round(lat, 2)]
    return corners


def _flyway(lon: float) -> str:
    return next(name for name, west, east in FLYWAYS if west <= lon < east)


def _flyway_sums(shares: dict, centres: dict) -> dict:
    """What each flyway's weighted centre per week is worked out from:
    {(flyway, wk): [sum of share * x, sum of share * y, sum of shares, blocks]},
    where share is a block's share of checklists reporting the bird."""
    sums: dict = {}
    for (wk, bx, by), share in shares.items():
        x, y, lon, _ = centres[(bx, by)]
        s = sums.setdefault((_flyway(lon), wk), [0.0, 0.0, 0.0, 0])
        s[0] += share * x
        s[1] += share * y
        s[2] += share
        s[3] += 1
    return sums


def _paths_from_sums(sums: dict, year: int) -> list[dict]:
    peaks = {name: max((s[2] for (fly, _), s in sums.items() if fly == name), default=0.0)
             for name, _, _ in FLYWAYS}
    top = max(peaks.values(), default=0.0)
    paths = []
    for season, season_weeks in SEASONS:
        for name, _, _ in FLYWAYS:
            if not top or peaks[name] < MIN_FLYWAY_SHARE * top:
                continue
            points = []
            for wk in season_weeks:
                s = sums.get((name, wk))
                if s and s[2] >= MIN_POINT_SHARE * peaks[name] and s[3] >= MIN_POINT_BLOCKS:
                    points.append((wk, s[0] / s[2], s[1] / s[2]))
            points = _moving_stretch(points)
            if len(points) < 2:
                continue
            (w0, x0, y0), (w1, x1, y1) = points[0], points[-1]
            km = math.hypot(x1 - x0, y1 - y0) / 1000
            if km < MIN_MOVE_KM:
                continue
            miles = round(km / KM_PER_MILE / 10) * 10
            lonlats = [_to_lonlat(x, y) for _, x, y in points]
            direction = _direction(lonlats[0], lonlats[-1])
            paths.append({
                "flyway": name,
                "season": season,
                "points": [[round(lon, 3), round(lat, 3), wk] for (lon, lat), (wk, _, _) in zip(lonlats, points)],
                "miles": miles,
                "direction": direction,
                "against_season": against_season(season, direction),
                "summary": (f"{name} flyway: its reports shift about {miles:,} miles {direction} "
                            f"from {_week_words(year, w0)} to {_week_words(year, w1)}."),
            })
    return paths


def _moving_stretch(points: list) -> list:
    """The part of a season's path where the bird moves.

    Reports often sit still for weeks before a bird leaves or after it
    arrives, and the centre can drift back a little at the end, which would
    turn the arrowhead around. Measured along the season's overall line, the
    path runs from the last point near its start to the first point near
    the farthest it gets."""
    if len(points) < 2:
        return points
    (_, x0, y0), (_, x1, y1) = points[0], points[-1]
    length = math.hypot(x1 - x0, y1 - y0)
    if not length:
        return []
    along = [((x - x0) * (x1 - x0) + (y - y0) * (y1 - y0)) / length for _, x, y in points]
    slack = TRIM_KM * 1000
    end = next(i for i, a in enumerate(along) if a >= max(along) - slack)
    low = min(along[:end + 1])
    start = max(i for i in range(end + 1) if along[i] <= low + slack)
    return points[start:end + 1]


def against_season(season: str, direction: str) -> bool:
    """Whether a path heads the opposite way to most migration that season:
    south, southeast or southwest in spring; north, northeast or northwest
    in fall. East and west are against neither."""
    return direction.startswith(AGAINST_SEASON[season])


def _direction(start, end) -> str:
    """Compass word from one (lon, lat) to another. Worked out from longitude
    and latitude, not the Albers grid, whose north leans up to 20 degrees
    from true north at the country's edges."""
    (lon0, lat0), (lon1, lat1) = start, end
    east = (lon1 - lon0) * math.cos(math.radians((lat0 + lat1) / 2))
    bearing = math.degrees(math.atan2(east, lat1 - lat0)) % 360
    return COMPASS[round(bearing / 45) % 8]


def _week_start(year: int, wk: int) -> date:
    """The day a week is named by: its Monday, or January 1 when week 1
    starts in late December (as on the species page's season chart)."""
    return max(date.fromisocalendar(year, min(wk, 52), 1), date(year, 1, 1))


def _week_label(year: int, wk: int) -> str:
    d = _week_start(year, wk)
    return f"{d.strftime('%B')} {d.day}"


def _week_words(year: int, wk: int) -> str:
    d = _week_start(year, wk)
    part = "early" if d.day <= 10 else "mid-" if d.day <= 20 else "late"
    month = d.strftime("%B")
    return f"mid-{month}" if part == "mid-" else f"{part} {month}"


def _sums_file() -> Path:
    """Where every bird's flyway sums are kept between runs: beside the data,
    named for the data files and the settings that shape the sums, so new
    data or a change here starts afresh."""
    sources = [Path(local_rates._rates_file()), Path(local_rates._denom_file())]
    key = repr((
        [(f.stat().st_size, f.stat().st_mtime_ns) for f in sources],
        BLOCK_CELLS, MIN_BLOCK_CHECKLISTS, MIN_BLOCK_REPORTS, MIN_BLOCK_SHARE, FLYWAYS,
    ))
    return sources[0].with_name(f"migration-sums-{hashlib.sha1(key.encode()).hexdigest()[:12]}.parquet")


def _sums_for_every_bird() -> dict:
    """{dataset name: its flyway sums}, for every bird in the data at once.

    The same blocks, filters and sums as one bird's map (_build and
    _flyway_sums), worked out by DuckDB in one pass over the files rather
    than a query per bird. That pass takes 10 to 20 seconds, so its result
    is kept in a file beside the data (_sums_file) and read from there
    afterwards; where the folder can't be written to, it's worked out again
    in each new process."""
    saved = _sums_file()
    con = duckdb.connect()
    try:
        if saved.exists():
            found = con.execute("SELECT * FROM read_parquet(?)", [str(saved)]).fetchall()
        else:
            found = _work_out_sums(con, saved)
    finally:
        con.close()
    sums: dict = {}
    for species, flyway, wk, sx, sy, total, count in found:
        if species and species not in NOT_COVERED:
            sums.setdefault(species, {})[(flyway, wk)] = [sx, sy, total, count]
    return sums


def _work_out_sums(con, saved: Path) -> list[tuple]:
    blocks = sorted({(bx, by) for _, bx, by in _checklists_by_block()})
    # Each block's flyway, by the longitude of its middle; the values are
    # numbers and flyway names made here, so they're written into the SQL
    rows = ", ".join(f"({bx}, {by}, '{_flyway(_block_centre(bx, by)[2])}')" for bx, by in blocks)
    con.execute(f"CREATE TEMP TABLE blocks AS SELECT * FROM (VALUES {rows}) b(bx, by_, flyway)")
    con.execute(
        f"""
        CREATE TEMP TABLE sums AS
            WITH reports AS (
                SELECT species, wk, floor(cx / {BLOCK_CELLS})::INT AS bx, floor(cy / {BLOCK_CELLS})::INT AS by_,
                       SUM(detections)::BIGINT AS n
                FROM read_parquet(?) GROUP BY ALL
            ), totals AS (
                SELECT wk, floor(cx / {BLOCK_CELLS})::INT AS bx, floor(cy / {BLOCK_CELLS})::INT AS by_,
                       SUM(checklists)::BIGINT AS total
                FROM read_parquet(?) GROUP BY ALL
            ), shares AS (
                SELECT species, wk, bx, by_, n::DOUBLE / total AS share
                FROM reports JOIN totals USING (wk, bx, by_)
                WHERE n >= {MIN_BLOCK_REPORTS} AND total >= {MIN_BLOCK_CHECKLISTS}
                  AND n::DOUBLE / total >= {MIN_BLOCK_SHARE}
            )
            SELECT species, flyway, wk,
                   SUM(share * ((bx + 0.5) * {BLOCK_M})) AS sx, SUM(share * ((by_ + 0.5) * {BLOCK_M})) AS sy,
                   SUM(share) AS total, COUNT(*) AS n_blocks
            FROM shares JOIN blocks USING (bx, by_)
            GROUP BY ALL
        """,
        [local_rates._rates_file(), local_rates._denom_file()],
    )
    # Keep it for next time, replacing sums from older data or settings.
    # Written under a name of its own first, so a reader never sees half a file.
    part = saved.with_name(f"{saved.stem}-{os.getpid()}-{threading.get_ident()}.part")
    try:
        quoted = part.as_posix().replace("'", "''")
        con.execute(f"COPY sums TO '{quoted}' (FORMAT PARQUET)")
        os.replace(part, saved)
        for old in saved.parent.glob("migration-sums-*.parquet"):
            if old != saved:
                old.unlink(missing_ok=True)
    except Exception:
        part.unlink(missing_ok=True)
    return con.execute("SELECT * FROM sums").fetchall()


def get_all_paths(year: int | None = None) -> dict[str, list[dict]] | None:
    """{dataset name: its spring and fall paths} for every bird in the data,
    the same paths its own map draws (get_migration). Birds that don't move
    far enough get an empty list. None when the data files are missing or
    unreadable, which isn't cached.

    The first call ever reads the whole dataset, which takes 10 to 20
    seconds (see _sums_for_every_bird); callers wait on one another rather
    than read it twice. Each
    name in the data is one bird: the data predates the renames in
    local_rates.RENAMED, so no bird is in it under two names."""
    year = year or date.today().year
    global _all_sums
    with _all_lock:
        if year in _all_paths:
            return _all_paths[year]
        if _all_sums is None:
            try:
                _all_sums = _sums_for_every_bird()
            except Exception:
                return None
        paths = {species: _paths_from_sums(sums, year) for species, sums in _all_sums.items()}
        _all_paths.clear()
        _all_paths[year] = paths
        return paths


_season_cache: dict[tuple, list[dict] | None] = {}


def get_national_season(names) -> list[dict] | None:
    """The bird's year across its lower-48 range, for a bird page with no
    place: 52 weeks of {"wk", "checklists", "detections"}, as get_local_year
    gives for a place, so field_guide.season_chart can draw and describe it.

    Its range is every 60 km block that ever reported it. Each week counts only
    those blocks with at least MIN_BLOCK_CHECKLISTS checklists that week: fewer
    blocks are birded in winter, and counting the empty ones would invent a
    winter dip for a bird that stays all year. None when the data files are
    missing or the bird isn't in them; failures aren't cached."""
    names = sorted({n for n in names if n and n not in NOT_COVERED})
    if not names:
        return None
    key = tuple(names)
    if key in _season_cache:
        return _season_cache[key]
    try:
        checklists = _checklists_by_block()
        reports = _reports_by_block(names)
    except Exception:
        return None
    result = None
    if reports:
        blocks = {(bx, by) for _, bx, by in reports}
        totals = {wk: [0, 0] for wk in range(1, 53)}
        for (wk, bx, by), n in checklists.items():
            if (bx, by) in blocks and n >= MIN_BLOCK_CHECKLISTS and wk in totals:
                totals[wk][0] += n
                totals[wk][1] += reports.get((wk, bx, by), 0)
        result = [{"wk": wk, "checklists": c, "detections": d} for wk, (c, d) in sorted(totals.items())]
    if len(_season_cache) >= _CACHE_SIZE:
        _season_cache.pop(next(iter(_season_cache)))
    _season_cache[key] = result
    return result


def has_migration_data(names) -> bool:
    """Whether the local data has enough of the bird to map, so a map is
    worth linking: see MIN_MAP_SHARE."""
    shares = local_rates.get_national_shares()
    return sum(shares.get(n, 0.0) for n in set(names) if n not in NOT_COVERED) >= MIN_MAP_SHARE
