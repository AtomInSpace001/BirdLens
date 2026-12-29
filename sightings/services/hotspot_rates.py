"""How often each eBird hotspot's checklists reported a bird, in the four weeks
around a date, every year from 2010 to 2025.

Reads rates_hs.parquet and denom_hs.parquet, built by the same eBird pipeline as
rates20 and denom20 (New Pipeline/06_numer.R and 07_rates.R), with the same
filters: one row per eBird hotspot (its LOCALITY ID, as eBird's API gives it)
and week n, which holds weeks n-2 to n+1 of every year. Only hotspots with at
least 520 checklists in all are in it. denom_hs has each one's checklists in
every week; rates_hs has the birds reported there.
"""
import logging
from collections import Counter, defaultdict

import duckdb

from .local_rates import covered_names, data_file, keep

RATES_FILE = "rates_hs.parquet"
DENOM_FILE = "denom_hs.parquet"
# The pipeline's own display minimum: fewer checklists in the weeks asked about
# and a hotspot's share says little, so it gets none
MIN_CHECKLISTS = 50
_cache: dict[tuple, dict] = {}
CACHE_SIZE = 64
logger = logging.getLogger(__name__)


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
                [data_file(RATES_FILE, "birds"), wk, *names]).fetchall())
    except Exception:
        return None
    result = {loc: {"checklists": int(n), "detections": int(found.get(loc) or 0)} for loc, n in totals}
    return keep(_cache, key, result, CACHE_SIZE)


def get_rates_at(loc_ids, names, wk: int) -> tuple[dict[str, int], dict[tuple[str, str], int]] | None:
    """Several birds at chosen hotspots in week wk, in one go: ({loc_id:
    checklists}, {(loc_id, name): how many of them reported it}), for the
    hotspots with at least MIN_CHECKLISTS. names: the birds' names in the
    dataset; those it can't measure are left out. None without the files or on
    a read error."""
    loc_ids, names = sorted({loc for loc in loc_ids if loc}), covered_names(names)
    if not loc_ids or not names:
        return {}, {}
    here = '"LOCALITY ID" IN (' + ", ".join("?" * len(loc_ids)) + ")"
    try:
        with duckdb.connect() as con:
            lists = dict(con.execute(
                f"""SELECT "LOCALITY ID", checklists::BIGINT FROM read_parquet(?)
                    WHERE wk = ? AND {here} AND checklists >= ?""",
                [data_file(DENOM_FILE), wk, *loc_ids, MIN_CHECKLISTS]).fetchall())
            rows = con.execute(
                f"""SELECT "LOCALITY ID", species, SUM(detections)::BIGINT FROM read_parquet(?)
                    WHERE wk = ? AND {here} AND species IN ({", ".join("?" * len(names))}) GROUP BY 1, 2""",
                [data_file(RATES_FILE, "places"), wk, *loc_ids, *names]).fetchall()
    except duckdb.Error as exc:
        logger.warning("Couldn't read the birds at a trip's hotspots: %s", exc)
        return None
    return lists, {(loc, name): n for loc, name, n in rows if loc in lists}


def get_group_counts(loc_ids, group_of: dict[str, tuple[str, str]], wk: int) -> dict[str, dict] | None:
    """How many species of each group were reported at these hotspots:
    {loc_id: {group: {"per_list": how many an average checklist of week wk
    lists, "then": in week wk in all, "ever": in any week}}}. Only hotspots
    with at least MIN_CHECKLISTS in week wk have an entry, empty when none of
    the groups was ever reported there.

    group_of: {name in the dataset: (group, bird)}, where names of the same
    bird share a bird. None without the files or on a read error."""
    loc_ids = sorted({loc for loc in loc_ids if loc})
    if not loc_ids:
        return {}
    here = '"LOCALITY ID" IN (' + ", ".join("?" * len(loc_ids)) + ")"
    try:
        with duckdb.connect() as con:
            lists = dict(con.execute(
                f"""SELECT "LOCALITY ID", checklists FROM read_parquet(?)
                    WHERE {here} AND wk = ? AND checklists >= ?""",
                [data_file(DENOM_FILE), *loc_ids, wk, MIN_CHECKLISTS]).fetchall())
            # Grouped here, not by joining the names in: that takes 4 s, this 0.4
            reported = con.execute(
                f"""SELECT "LOCALITY ID", species, COALESCE(SUM(detections) FILTER (WHERE wk = ?), 0)::BIGINT
                    FROM read_parquet(?) WHERE {here} AND detections > 0 GROUP BY 1, 2""",
                [wk, data_file(RATES_FILE, "places"), *loc_ids]).fetchall()
    except duckdb.Error as exc:
        logger.warning("Couldn't count the species groups at hotspots: %s", exc)
        return None

    ever, then, detections = defaultdict(set), defaultdict(set), Counter()
    for loc, name, n in reported:
        if name in group_of:
            group, bird = group_of[name]
            ever[loc, group].add(bird)
            if n:
                then[loc, group].add(bird)
                detections[loc, group] += n
    counts = {loc: {} for loc in lists}
    for (loc, group), birds in ever.items():
        if loc in counts:
            counts[loc][group] = {"per_list": round(detections[loc, group] / lists[loc], 2),
                                  "then": len(then[loc, group]), "ever": len(birds)}
    return counts
