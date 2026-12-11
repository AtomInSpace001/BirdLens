"""Build BirdLens's extra eBird data files from the pipeline's filtered copies of
the eBird Basic Dataset.

The pipeline that made rates20.parquet and denom20.parquet (see the data
folder's README) leaves two intermediate files behind:

  sed_filtered.parquet   one row per checklist: where, when, effort, group
  ebd_filtered.parquet   one row per bird reported on a checklist

This script reads them and writes into the BirdLens data folder:

  checklist_points.parquet  checklists per place (to about 100 m) per week,
                            so the results page can say how many checklists
                            each nearby park gets

Usage:

  python scripts/build_ebird_extras.py points --source "<folder with sed_filtered.parquet>"
                                              [--out <BirdLens data folder>]

The data stays out of the repo: eBird's terms restrict sharing it.
"""
import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

import duckdb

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
        if os.path.exists(partial):
            os.remove(partial)
    return {"file": final, "rows": rows, "checklists": total, "denom20": expected}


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
    parser.add_argument("what", choices=["points"], help="which file to build")
    parser.add_argument("--source", type=Path, required=True,
                        help="folder holding the pipeline's sed_filtered.parquet")
    parser.add_argument("--out", type=Path, default=Path(os.environ.get("BIRDLENS_DATA_DIR") or Path.home() / "BirdLensData"),
                        help="BirdLens data folder (default: BIRDLENS_DATA_DIR, else BirdLensData in your home folder)")
    parser.add_argument("--temp", type=Path, help="folder for DuckDB to spill to (default: duckdb_tmp in --source)")
    parser.add_argument("--memory", default="6GB", help="DuckDB memory limit (default 6GB)")
    args = parser.parse_args(argv)

    if not (args.source / "sed_filtered.parquet").exists():
        parser.error(f"no sed_filtered.parquet in {args.source}")
    started = time.monotonic()
    result = build_points(args.source, args.out, args.temp or args.source / "duckdb_tmp", args.memory)
    check = "" if result["denom20"] is None else f", matching denom20's {result['denom20']:,.0f}"
    print(f"Wrote {result['file']}: {result['rows']:,} rows, {result['checklists']:,} checklists{check}, "
          f"in {time.monotonic() - started:.0f} s")


if __name__ == "__main__":
    sys.exit(main())
