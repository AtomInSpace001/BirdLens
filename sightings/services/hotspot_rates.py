"""How often each eBird hotspot's checklists reported a bird, in the four weeks
around a date, every year from 2010 to 2025.

Reads rates_hs.parquet and denom_hs.parquet, built by the same eBird pipeline as
rates20 and denom20 (New Pipeline/06_numer.R and 07_rates.R), with the same
filters: one row per eBird hotspot (its LOCALITY ID, as eBird's API gives it)
and week n, which holds weeks n-2 to n+1 of every year. Only hotspots with at
least 520 checklists in all are in it. denom_hs has each one's checklists in
every week; rates_hs has the birds reported there.
"""
import duckdb

from .local_rates import covered_names, data_file, keep

RATES_FILE = "rates_hs.parquet"
DENOM_FILE = "denom_hs.parquet"
# The pipeline's own display minimum: fewer checklists in the weeks asked about
# and a hotspot's share says little, so it gets none
MIN_CHECKLISTS = 50
_cache: dict[tuple, dict] = {}
CACHE_SIZE = 64


def get_hotspot_rates(names, wk: int) -> dict[str, dict] | None:
    """{loc_id: {"checklists", "detections"}} for every hotspot in the data in
    week wk; a hotspot where the bird was never reported has 0 detections.

    names: the bird's names in the dataset (its current eBird name and any
    older one), summed. None without the files, for birds the data can't
    measure (NOT_COVERED), or on a read error. Failures aren't cached."""
    names = covered_names(names)
    if not names:
        return None
    key = (tuple(names), wk)
    if key in _cache:
        return _cache[key]
    try:
        with duckdb.connect() as con:
            totals = con.execute(
                'SELECT "LOCALITY ID", checklists FROM read_parquet(?) WHERE wk = ?',
                [data_file(DENOM_FILE), wk]).fetchall()
            found = dict(con.execute(
                f"""SELECT "LOCALITY ID", SUM(detections)::BIGINT FROM read_parquet(?)
                    WHERE wk = ? AND species IN ({", ".join("?" * len(names))}) GROUP BY 1""",
                [data_file(RATES_FILE), wk, *names]).fetchall())
    except Exception:
        return None
    result = {loc: {"checklists": int(n), "detections": int(found.get(loc) or 0)} for loc, n in totals}
    return keep(_cache, key, result, CACHE_SIZE)
