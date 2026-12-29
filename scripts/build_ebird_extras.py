"""Build BirdLens's extra eBird data files from the pipeline's filtered copies of
the eBird Basic Dataset.

The pipeline that made rates20.parquet and denom20.parquet (see the data
folder's README) leaves two intermediate files behind:

  sed_filtered.parquet   one row per checklist: where, when, effort, group
  ebd_filtered.parquet   one row per bird reported on a checklist

(and its pairs_*.parquet: each checklist's birds, one row per bird). This
script reads them and writes into the BirdLens data folder:

  points  checklist_points.parquet: checklists per place (to about 100 m) per
          week, so the results page can say how many checklists each nearby
          park gets
  hours   hours60.parquet and hours60_denom.parquet: for each 60 km block,
          season and part of the day (by the sun), how many checklists there
          were and how many reported each bird, for a bird's best time of day

Usage:

  python scripts/build_ebird_extras.py points|hours --source "<folder with sed_filtered.parquet>"
                                                    [--out <BirdLens data folder>]

The data stays out of the repo: eBird's terms restrict sharing it.
"""
import argparse
import csv
import os
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb
import numpy as np

# The same checklist filters as the pipeline that built rates20 and denom20,
# so counts here line up with the shares BirdLens shows
MAX_MINUTES = 6 * 60
MAX_KM = 10
MAX_KMPH = 100
MAX_OBSERVERS = 10
OUTSIDE_THE_GRID = ("US-AK", "US-HI")  # the data covers the lower 48 only

POINTS_FILE = "checklist_points.parquet"
# Places are kept to a thousandth of a degree (about 110 m north-south)
SCALE = 1000
# Rows are sorted into half-degree bands of latitude, then by longitude, and
# written in small row groups, so a query for one area reads only that area
BAND = SCALE // 2
ROW_GROUP = 16384
# The pipeline drops a few hundred checklists that fall outside its grid
TOLERANCE = 0.0001

HOURS_FILE = "hours60.parquet"
HOURS_DENOM_FILE = "hours60_denom.parquet"
HOURS_README = "README_hours60.md"
# Only checklists this short fit in one part of the day; each is placed by its midpoint
MAX_HOURS_MINUTES = 120
# 60 km blocks of the 20 km EPSG:5070 grid, as the migration map's
CELL_M = 20_000
BLOCK_CELLS = 3
# Seasons as BirdLens names them: 1 winter (Dec-Feb), 2 spring, 3 summer, 4 fall
SEASON_OF_MONTH = {12: 1, 1: 1, 2: 1, 3: 2, 4: 2, 5: 2, 6: 3, 7: 3, 8: 3, 9: 4, 10: 4, 11: 4}
# Parts of the day, numbered 1 to 6, by the sun rather than the clock: 7 AM is
# full daylight in June and dawn in December
PARTS_OF_DAY = (
    "before sunrise",
    "first 2 hours after sunrise",
    "mid-morning",                  # to an hour before solar noon
    "midday",                       # to 2 hours before sunset
    "last 2 hours before sunset",
    "after sunset",
)


def connect(temp_dir: Path, memory: str) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    temp_dir.mkdir(parents=True, exist_ok=True)
    con.execute(f"SET temp_directory = '{_sql_path(temp_dir)}'")
    # DuckDB can report far more memory than the machine has and then fail
    # instead of spilling to disk, so the limit is always set
    con.execute(f"SET memory_limit = '{memory}'")
    con.execute("SET preserve_insertion_order = false")
    return con


def create_checklists_view(con, source: Path) -> None:
    """`checklists`: complete stationary and traveling checklists that pass the
    pipeline's effort limits, one per shared group, in the lower 48."""
    sed = _sql_path(source / "sed_filtered.parquet")
    distance = """CASE WHEN "OBSERVATION TYPE" = 'Stationary' THEN 0 ELSE "EFFORT DISTANCE KM" END"""
    con.execute(f"""
        CREATE OR REPLACE VIEW checklists AS
        SELECT * EXCLUDE (rn) FROM (
            SELECT *, ROW_NUMBER() OVER (
                PARTITION BY COALESCE("GROUP IDENTIFIER", "SAMPLING EVENT IDENTIFIER")
                ORDER BY "SAMPLING EVENT IDENTIFIER") AS rn
            FROM read_parquet('{sed}')
            WHERE "ALL SPECIES REPORTED" = 1
              AND "PROTOCOL CODE" IN ('P21', 'P22')
              AND "DURATION MINUTES" > 0
              AND "DURATION MINUTES" <= {MAX_MINUTES}
              AND "NUMBER OBSERVERS" <= {MAX_OBSERVERS}
              AND {distance} <= {MAX_KM}
              AND {distance} / ("DURATION MINUTES" / 60.0) <= {MAX_KMPH}
              AND "STATE CODE" NOT IN {OUTSIDE_THE_GRID}
        )
        WHERE rn = 1
    """)


def build_points(source: Path, out: Path, temp_dir: Path, memory: str = "6GB") -> dict:
    """Write checklist_points.parquet: lat_e3, lon_e3 (degrees x 1000, rounded),
    wk (ISO week, 53 folded into 52) and checklists. Each checklist is counted
    once, in its own week; a reader sums the weeks it wants."""
    con = connect(temp_dir, memory)
    create_checklists_view(con, source)
    out.mkdir(parents=True, exist_ok=True)
    final = out / POINTS_FILE
    # Written beside the old file and swapped in at the end, so the app never
    # reads half a file
    fd, partial = tempfile.mkstemp(prefix=".checklist_points-", suffix=".parquet", dir=out)
    os.close(fd)
    try:
        con.execute(f"""
            COPY (
                SELECT lat_e3, lon_e3, wk, CAST(count(*) AS UINTEGER) AS checklists
                FROM (
                    SELECT CAST(round("LATITUDE" * {SCALE}) AS INTEGER) AS lat_e3,
                           CAST(round("LONGITUDE" * {SCALE}) AS INTEGER) AS lon_e3,
                           CAST(least(week("OBSERVATION DATE"), 52) AS UTINYINT) AS wk
                    FROM checklists
                )
                GROUP BY lat_e3, lon_e3, wk
                ORDER BY floor(lat_e3 / {BAND}), lon_e3, lat_e3, wk
            ) TO '{_sql_path(Path(partial))}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE {ROW_GROUP})
        """)
        rows, total = con.execute(
            f"SELECT count(*), sum(checklists) FROM read_parquet('{_sql_path(Path(partial))}')").fetchone()
        expected = _denominator_total(con, out)
        if expected is not None and abs(total - expected) > TOLERANCE * expected:
            raise SystemExit(
                f"checklist_points has {total:,} checklists but denom20 has {expected:,.0f}: "
                "the filters no longer match the pipeline's. Nothing was replaced.")
        os.replace(partial, final)
    finally:
        _remove_partial(Path(partial))
    return {"file": final, "rows": rows, "checklists": total, "denom20": expected}


def build_hours(source: Path, out: Path, temp_dir: Path, memory: str = "5GB", threads: int = 8) -> dict:
    """Write hours60_denom.parquet (bx, by_, season, part, checklists) and
    hours60.parquet (species, bx, by_, season, part, detections): checklists of
    2 hours or less, each placed in a part of the day by its midpoint against
    that day's sunrise, solar noon and sunset where it was made."""
    temp_dir.mkdir(parents=True, exist_ok=True)
    # On disk, so the big tables can outgrow memory
    db = temp_dir / "hours-build.duckdb"
    for leftover in (db, db.with_suffix(".duckdb.wal")):
        if leftover.exists():
            leftover.unlink()
    con = duckdb.connect(str(db))
    try:
        con.execute(f"SET temp_directory = '{_sql_path(temp_dir)}'")
        con.execute(f"SET memory_limit = '{memory}'")
        con.execute(f"SET threads = {threads}")
        con.execute("SET preserve_insertion_order = false")
        create_checklists_view(con, source)
        con.execute(f"""
            CREATE TABLE timed AS
            SELECT TRY_CAST(substr("SAMPLING EVENT IDENTIFIER", 2) AS BIGINT) AS sei,
                   "LATITUDE" AS lat, "LONGITUDE" AS lon, "OBSERVATION DATE" AS day,
                   (hour("TIME OBSERVATIONS STARTED") * 60 + minute("TIME OBSERVATIONS STARTED")
                    + "DURATION MINUTES" / 2.0) AS raw_mid
            FROM checklists
            WHERE "TIME OBSERVATIONS STARTED" IS NOT NULL AND "DURATION MINUTES" <= {MAX_HOURS_MINUTES}
        """)
        _place_cells(con, temp_dir)
        _day_offsets(con, temp_dir)
        con.execute(f"""
            CREATE TABLE placed AS
            WITH sun AS (
                SELECT t.sei, c.bx, c.by_, fmod(t.raw_mid, 1440) AS mid, month(t.day) AS mon,
                       -- A simpler sun than the pages' (birds/services/solar.py), within
                       -- about 5 minutes of it: plenty for parts of the day
                       radians(-23.45 * cos(radians(360 / 365 * (dayofyear(t.day) + 10)))) AS decl,
                       radians(360 / 365 * (dayofyear(t.day) - 81)) AS b,
                       radians(t.lat) AS lat_r, t.lon,
                       -- No time zone (a point offshore): the offset its longitude gives, without daylight saving
                       coalesce(o.offset_min, CAST(round(t.lon / 15) * 60 AS INTEGER)) AS offset_min
                FROM timed t
                JOIN cells c ON c.lat_e2 = CAST(round(t.lat * 100) AS INTEGER)
                            AND c.lon_e2 = CAST(round(t.lon * 100) AS INTEGER)
                LEFT JOIN offsets o ON o.tz = c.tz AND o.day = t.day
                WHERE t.sei IS NOT NULL
            ), times AS (
                SELECT *,
                       720 - 4 * lon - (9.87 * sin(2 * b) - 7.53 * cos(b) - 1.5 * sin(b)) + offset_min AS noon,
                       4 * degrees(acos(greatest(-1, least(1,
                           (sin(radians(-0.833)) - sin(lat_r) * sin(decl)) / (cos(lat_r) * cos(decl)))))) AS half_day
                FROM sun
            )
            SELECT sei, bx, by_, season, part,
                   -- One number for the block, season and part, so the join with
                   -- a billion checklist-bird rows carries 12 bytes a checklist
                   CAST(dense_rank() OVER (ORDER BY bx, by_, season, part) AS INTEGER) AS slot
            FROM (
                SELECT sei, bx, by_,
                       CAST(CASE {" ".join(f"WHEN mon = {m} THEN {s}" for m, s in SEASON_OF_MONTH.items())} END
                            AS UTINYINT) AS season,
                       CAST(CASE
                           WHEN mid < noon - half_day THEN 1
                           WHEN mid < noon - half_day + 120 THEN 2
                           WHEN mid < greatest(noon - 60, noon - half_day + 120) THEN 3
                           WHEN mid < noon + half_day - 120 THEN 4
                           WHEN mid < noon + half_day THEN 5
                           ELSE 6 END AS UTINYINT) AS part
                FROM times
            )
        """)
        timed, placed = con.execute("SELECT (SELECT count(*) FROM timed), (SELECT count(*) FROM placed)").fetchone()
        if placed < 0.99 * timed:
            raise SystemExit(f"Only {placed:,} of {timed:,} timed checklists found a place and time zone.")

        con.execute("CREATE TABLE slots AS SELECT DISTINCT slot, bx, by_, season, part FROM placed")
        con.execute("CREATE TABLE keyed AS SELECT sei, slot FROM placed")

        out.mkdir(parents=True, exist_ok=True)
        partial_denom = _partial(out, "hours60_denom")
        partial_hours = _partial(out, "hours60")
        try:
            con.execute(f"""
                COPY (SELECT bx, by_, season, part, CAST(count(*) AS UINTEGER) AS checklists
                      FROM placed GROUP BY ALL ORDER BY bx, by_, season, part)
                TO '{_sql_path(partial_denom)}' (FORMAT parquet, COMPRESSION zstd)
            """)
            con.execute("DROP TABLE placed")
            # A checklist's birds are all in one pairs file, so each file's
            # counts are counted on their own and added up at the end
            con.execute("CREATE TABLE counted (species VARCHAR, slot INTEGER, detections BIGINT)")
            for pairs in sorted(source.glob("pairs_*.parquet")):
                con.execute(f"""
                    INSERT INTO counted
                    SELECT pr.species, k.slot, count(*)
                    FROM (SELECT TRY_CAST(substr("SAMPLING EVENT IDENTIFIER", 2) AS BIGINT) AS sei,
                                 "COMMON NAME" AS species
                          FROM read_parquet('{_sql_path(pairs)}')) pr
                    JOIN keyed k ON k.sei = pr.sei
                    GROUP BY ALL
                """)
            con.execute(f"""
                COPY (
                    SELECT c.species, s.bx, s.by_, s.season, s.part, CAST(sum(c.detections) AS UINTEGER) AS detections
                    FROM counted c JOIN slots s USING (slot)
                    GROUP BY ALL
                    ORDER BY c.species, s.bx, s.by_, s.season, s.part
                ) TO '{_sql_path(partial_hours)}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE {ROW_GROUP * 4})
            """)
            rows, species, worst = con.execute(f"""
                SELECT count(*), count(DISTINCT species), max(CAST(h.detections AS BIGINT) - d.checklists)
                FROM read_parquet('{_sql_path(partial_hours)}') h
                JOIN read_parquet('{_sql_path(partial_denom)}') d USING (bx, by_, season, part)
            """).fetchone()
            if worst is not None and worst > 0:
                raise SystemExit("A bird was reported on more checklists than there were. Nothing was replaced.")
            os.replace(partial_denom, out / HOURS_DENOM_FILE)
            os.replace(partial_hours, out / HOURS_FILE)
            _write_hours_readme(out, placed, timed, rows, species)
        finally:
            for partial in (partial_denom, partial_hours):
                _remove_partial(partial)
    finally:
        con.close()
        for leftover in (db, db.with_suffix(".duckdb.wal")):
            if leftover.exists():
                leftover.unlink()
    return {"file": out / HOURS_FILE, "checklists": placed, "of_timed": timed, "rows": rows, "species": species}


def _write_hours_readme(out: Path, placed: int, timed: int, rows: int, species: int) -> None:
    parts = "\n".join(f"  {n}  {name}" for n, name in enumerate(PARTS_OF_DAY, start=1))
    (out / HOURS_README).write_text(f"""# hours60: when in the day birds are reported

Built {datetime.now():%Y-%m-%d} by BirdLens's scripts/build_ebird_extras.py hours, from the
eBird pipeline's sed_filtered.parquet and pairs_*.parquet (the same checklists
as rates20 and denom20). eBird Basic Dataset, 2010 to 2025, lower 48 only.
Not for sharing: eBird's terms restrict it.

hours60_denom.parquet  bx, by_, season, part, checklists
hours60.parquet        species, bx, by_, season, part, detections

- bx, by_: 60 km blocks, 3 x 3 of the 20 km EPSG:5070 cells (floor(x / 20000) // 3).
  by_ has an underscore because BY is a word in SQL.
- season: 1 winter (Dec-Feb), 2 spring (Mar-May), 3 summer (Jun-Aug), 4 fall (Sep-Nov).
- part of the day, by the sun on the checklist's day and place (sunrise, solar
  noon and sunset as BirdLens's light ribbon works them out, in that place's
  time zone with daylight saving):
{parts}
  Mid-morning runs to an hour before solar noon; midday to 2 hours before sunset.
- Only complete stationary or traveling checklists of {MAX_HOURS_MINUTES} minutes or less with a
  start time, each placed by its midpoint, so it sits in one part of the day.

{placed:,} of {timed:,} such checklists were placed. {rows:,} rows for {species:,} birds.
BirdLens treats a part of the day with under 30 checklists as too few to say,
and pools nearby blocks when a place has under 400 in the season.
""", encoding="utf-8")


def _place_cells(con, temp_dir: Path) -> None:
    """`cells`: for every hundredth-of-a-degree square with a timed checklist,
    its 60 km block and its time zone."""
    from pyproj import Transformer
    from timezonefinder import TimezoneFinder

    cells = con.execute("""
        SELECT DISTINCT CAST(round(lat * 100) AS INTEGER) AS lat_e2, CAST(round(lon * 100) AS INTEGER) AS lon_e2
        FROM timed
    """).fetchnumpy()
    lat, lon = cells["lat_e2"] / 100.0, cells["lon_e2"] / 100.0
    x, y = Transformer.from_crs("EPSG:4326", "EPSG:5070", always_xy=True).transform(lon, lat)
    bx = np.floor_divide(np.floor(np.asarray(x) / CELL_M).astype(np.int64), BLOCK_CELLS)
    by = np.floor_divide(np.floor(np.asarray(y) / CELL_M).astype(np.int64), BLOCK_CELLS)
    finder = TimezoneFinder(in_memory=True)
    path = temp_dir / "cells.csv"
    with open(path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["lat_e2", "lon_e2", "bx", "by_", "tz"])
        for i in range(len(lat)):
            tz = finder.timezone_at(lat=float(lat[i]), lng=float(lon[i])) or ""
            writer.writerow([int(cells["lat_e2"][i]), int(cells["lon_e2"][i]), int(bx[i]), int(by[i]), tz])
    con.execute(f"""CREATE TABLE cells AS SELECT * FROM read_csv('{_sql_path(path)}', header = true,
                    columns = {{'lat_e2': 'INTEGER', 'lon_e2': 'INTEGER', 'bx': 'INTEGER', 'by_': 'INTEGER',
                                'tz': 'VARCHAR'}})""")
    path.unlink()


def _day_offsets(con, temp_dir: Path) -> None:
    """`offsets`: each time zone's offset from UTC, in minutes, at noon on each
    day with a checklist, daylight saving included."""
    days = [row[0] for row in con.execute("SELECT DISTINCT day FROM timed").fetchall()]
    path = temp_dir / "offsets.csv"
    with open(path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["tz", "day", "offset_min"])
        for (tz,) in con.execute("SELECT DISTINCT tz FROM cells").fetchall():
            zone = ZoneInfo(tz) if tz else None
            for day in days:
                if zone is not None:
                    noon = datetime(day.year, day.month, day.day, 12, tzinfo=zone)
                    offset = int(noon.utcoffset().total_seconds() // 60)
                    writer.writerow([tz, day.isoformat(), offset])
    con.execute(f"""CREATE TABLE offsets AS SELECT * FROM read_csv('{_sql_path(path)}', header = true,
                    columns = {{'tz': 'VARCHAR', 'day': 'DATE', 'offset_min': 'INTEGER'}})""")
    path.unlink()


def _partial(out: Path, stem: str) -> Path:
    fd, partial = tempfile.mkstemp(prefix=f".{stem}-", suffix=".parquet", dir=out)
    os.close(fd)
    return Path(partial)


def _remove_partial(partial: Path) -> None:
    """A half-written file, and the tmp_ copy DuckDB writes first and leaves
    behind when a COPY fails."""
    for path in (partial, partial.with_name("tmp_" + partial.name)):
        if path.exists():
            path.unlink()


def _denominator_total(con, out: Path):
    """denom20's checklists, each counted once (its weeks are 4-week rolling
    windows, so every checklist sits in four of them). None without the file."""
    denom = out / "denom20.parquet"
    if not denom.exists():
        return None
    return con.execute(f"SELECT sum(checklists) / 4 FROM read_parquet('{_sql_path(denom)}')").fetchone()[0]


def _sql_path(path: Path) -> str:
    return str(path).replace("\\", "/").replace("'", "''")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=["points", "hours"], help="which files to build")
    parser.add_argument("--source", type=Path, required=True,
                        help="folder holding the pipeline's sed_filtered.parquet")
    parser.add_argument("--out", type=Path, default=Path(os.environ.get("BIRDLENS_DATA_DIR") or Path.home() / "BirdLensData"),
                        help="BirdLens data folder (default: BIRDLENS_DATA_DIR, else BirdLensData in your home folder)")
    parser.add_argument("--temp", type=Path, help="folder for DuckDB to spill to (default: duckdb_tmp in --source)")
    parser.add_argument("--memory", default="5GB", help="DuckDB memory limit (default 5GB)")
    args = parser.parse_args(argv)

    if not (args.source / "sed_filtered.parquet").exists():
        parser.error(f"no sed_filtered.parquet in {args.source}")
    started = time.monotonic()
    temp = args.temp or args.source / "duckdb_tmp"
    if args.what == "points":
        result = build_points(args.source, args.out, temp, args.memory)
        check = "" if result["denom20"] is None else f", matching denom20's {result['denom20']:,.0f}"
        print(f"Wrote {result['file']}: {result['rows']:,} rows, {result['checklists']:,} checklists{check}, "
              f"in {time.monotonic() - started:.0f} s")
    else:
        if not list(args.source.glob("pairs_*.parquet")):
            parser.error(f"no pairs_*.parquet in {args.source}")
        result = build_hours(args.source, args.out, temp, args.memory)
        print(f"Wrote {result['file']}: {result['rows']:,} rows for {result['species']:,} birds, from "
              f"{result['checklists']:,} of {result['of_timed']:,} timed checklists, in {time.monotonic() - started:.0f} s")


if __name__ == "__main__":
    sys.exit(main())
