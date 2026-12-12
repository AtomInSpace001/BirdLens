"""Write hotspot_names.parquet into the LeBird data folder: the name, state and
place of every eBird hotspot in the hotspot files (denom_hs.parquet), so a
bird's page can name the best places to see it.

The hotspot files hold only eBird's ids. This asks the eBird API once for
every US hotspot (about 160,000, a 16 MB download), keeps the ones in the
data and writes:

  hotspot_names.parquet   loc_id, name, state_code (US-NY), lat, lon

Usage:

  EBIRD_API_KEY=<your key> python scripts/build_hotspot_names.py [--out <LeBird data folder>]

Run it again after new hotspot files, or now and then: eBird renames
hotspots and merges some into others. The file stays out of the repo, like
the rest of the eBird data.
"""
import argparse
import csv
import io
import os
import sys
from pathlib import Path

import duckdb
import requests

URL = "https://api.ebird.org/v2/ref/hotspot/US"
USER_AGENT = "BirdLens/1.0 (+https://github.com/AtomInSpace001/BirdLens)"
DENOM_FILE = "denom_hs.parquet"
NAMES_FILE = "hotspot_names.parquet"


def fetch(key: str) -> str:
    """Every US hotspot, as eBird's CSV (no header): locId, country, state,
    county, latitude, longitude, name, latest report, species, checklists."""
    response = requests.get(URL, params={"fmt": "csv"}, timeout=180,
                            headers={"X-eBirdApiToken": key, "User-Agent": USER_AGENT})
    response.raise_for_status()
    return response.text


def parse(text: str) -> dict[str, tuple]:
    """{loc_id: (name, state_code, lat, lon)}; rows without a place are skipped."""
    hotspots = {}
    for row in csv.reader(io.StringIO(text)):
        if len(row) < 7:
            continue
        loc, _country, state, _county, lat, lon, name = row[:7]
        try:
            hotspots[loc] = (name.strip() or "Unnamed hotspot", state, float(lat), float(lon))
        except ValueError:
            continue
    return hotspots


def build(out: Path, text: str) -> dict:
    """Writes the names of the data's hotspots into out; returns counts."""
    con = duckdb.connect()
    try:
        wanted = [loc for (loc,) in con.execute(
            'SELECT DISTINCT "LOCALITY ID" FROM read_parquet(?)', [str(out / DENOM_FILE)]).fetchall()]
        hotspots = parse(text)
        rows = [(loc, *hotspots[loc]) for loc in sorted(wanted) if loc in hotspots]
        con.execute("CREATE TABLE names (loc_id VARCHAR, name VARCHAR, state_code VARCHAR, lat DOUBLE, lon DOUBLE)")
        if rows:
            con.executemany("INSERT INTO names VALUES (?, ?, ?, ?, ?)", rows)
        # Written under a name of its own first, so the app never reads half a file
        partial = out / (NAMES_FILE + ".part")
        quoted = partial.as_posix().replace("'", "''")
        con.execute(f"COPY names TO '{quoted}' (FORMAT parquet)")
        os.replace(partial, out / NAMES_FILE)
    finally:
        con.close()
    return {"in_data": len(wanted), "named": len(rows), "us_hotspots": len(hotspots)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path,
                        default=Path(os.environ.get("BIRDLENS_DATA_DIR") or Path.home() / "BirdLensData"),
                        help="the LeBird data folder, with denom_hs.parquet (default: BIRDLENS_DATA_DIR or ~/BirdLensData)")
    args = parser.parse_args(argv)
    key = os.environ.get("EBIRD_API_KEY", "")
    if not key:
        sys.exit("Set EBIRD_API_KEY to your eBird API key.")
    if not (args.out / DENOM_FILE).exists():
        sys.exit(f"No {DENOM_FILE} in {args.out}.")
    counts = build(args.out, fetch(key))
    print(f"Named {counts['named']:,} of the data's {counts['in_data']:,} hotspots "
          f"(eBird lists {counts['us_hotspots']:,} in the US) in {args.out / NAMES_FILE}")
    missing = counts["in_data"] - counts["named"]
    if missing:
        print(f"{missing:,} are no longer listed by eBird (merged or removed); their pages won't name them.")


if __name__ == "__main__":
    main()
