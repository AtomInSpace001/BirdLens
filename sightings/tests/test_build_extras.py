"""scripts/build_ebird_extras.py, run on a tiny sed_filtered.parquet: the same
checklist filters as the pipeline behind rates20, one checklist per shared
group, places to a thousandth of a degree, and a check against denom20."""
import importlib.util
import tempfile
from pathlib import Path

import duckdb
from django.test import SimpleTestCase

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "build_ebird_extras.py"
spec = importlib.util.spec_from_file_location("build_ebird_extras", SCRIPT)
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)

COLUMNS = [
    ("SAMPLING EVENT IDENTIFIER", "VARCHAR"), ("GROUP IDENTIFIER", "VARCHAR"), ("STATE CODE", "VARCHAR"),
    ("LATITUDE", "DOUBLE"), ("LONGITUDE", "DOUBLE"), ("OBSERVATION DATE", "DATE"),
    ("OBSERVATION TYPE", "VARCHAR"), ("PROTOCOL CODE", "VARCHAR"), ("ALL SPECIES REPORTED", "BIGINT"),
    ("DURATION MINUTES", "BIGINT"), ("EFFORT DISTANCE KM", "DOUBLE"), ("NUMBER OBSERVERS", "BIGINT"),
]


def checklist(sei, group=None, state="US-NJ", lat=38.95012, lon=-74.91049, day="2026-05-14",
              kind="Traveling", protocol="P22", complete=1, minutes=60, km=2.0, observers=1):
    return (sei, group, state, lat, lon, day, kind, protocol, complete, minutes, km, observers)


KEPT = [
    checklist("S1"),
    # One outing shared by two birders: one checklist
    checklist("S2", group="G1", lat=38.95, lon=-74.91, day="2026-05-15", kind="Stationary", protocol="P21", km=None),
    checklist("S3", group="G1", lat=38.95, lon=-74.91, day="2026-05-15", kind="Stationary", protocol="P21", km=None),
    # ISO week 53 counts as week 52
    checklist("S4", lat=40.0, lon=-86.0, day="2026-12-31"),
]
DROPPED = [
    checklist("D1", minutes=0), checklist("D2", minutes=361), checklist("D3", km=10.5),
    checklist("D4", minutes=5, km=9.0),            # 108 km/h: mis-entered effort
    checklist("D5", observers=11), checklist("D6", state="US-AK"), checklist("D7", state="US-HI"),
    checklist("D8", complete=0), checklist("D9", protocol="P20"),
]


class BuildPointsTests(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source, self.out = self.root / "source", self.root / "data"
        self.source.mkdir()
        con = duckdb.connect()
        con.execute("CREATE TABLE sed (" + ", ".join(f'"{n}" {t}' for n, t in COLUMNS) + ")")
        con.executemany("INSERT INTO sed VALUES (" + ", ".join("?" * len(COLUMNS)) + ")", KEPT + DROPPED)
        con.execute(f"COPY sed TO '{(self.source / 'sed_filtered.parquet').as_posix()}' (FORMAT parquet)")
        con.close()

    def run_build(self):
        return build.build_points(self.source, self.out, self.root / "tmp", memory="1GB")

    def rows(self):
        con = duckdb.connect()
        try:
            return con.execute(f"SELECT lat_e3, lon_e3, wk, checklists FROM read_parquet("
                               f"'{(self.out / build.POINTS_FILE).as_posix()}') ORDER BY lat_e3").fetchall()
        finally:
            con.close()

    def write_denominator(self, total):
        self.out.mkdir(exist_ok=True)
        con = duckdb.connect()
        # Every checklist sits in four of denom20's rolling weeks
        con.execute(f"COPY (SELECT 1 AS cx, 1 AS cy, 20 AS wk, {total * 4} AS checklists) "
                    f"TO '{(self.out / 'denom20.parquet').as_posix()}' (FORMAT parquet)")
        con.close()

    def test_counts_kept_checklists_by_place_and_week(self):
        result = self.run_build()
        self.assertEqual(self.rows(), [(38950, -74910, 20, 2), (40000, -86000, 52, 1)])
        self.assertEqual((result["rows"], result["checklists"], result["denom20"]), (2, 3, None))

    def test_matching_denom20_passes(self):
        self.write_denominator(3)
        self.assertEqual(self.run_build()["denom20"], 3)

    def test_a_mismatch_with_denom20_replaces_nothing(self):
        self.write_denominator(100)
        old = self.out / build.POINTS_FILE
        old.write_bytes(b"the last good file")
        with self.assertRaises(SystemExit):
            self.run_build()
        self.assertEqual(old.read_bytes(), b"the last good file")
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["checklist_points.parquet", "denom20.parquet"])

    def test_needs_the_pipelines_checklists(self):
        with self.assertRaises(SystemExit):
            build.main(["points", "--source", str(self.root / "nowhere"), "--out", str(self.out)])
