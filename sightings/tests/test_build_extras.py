"""scripts/build_ebird_extras.py, run on a tiny sed_filtered.parquet: the same
checklist filters as the pipeline behind rates20, one checklist per shared
group, places to a thousandth of a degree, and a check against denom20; and
the parts of the day, set by each day's sun and time zone."""
import importlib.util
import tempfile
from pathlib import Path

import duckdb
from django.test import SimpleTestCase

from sightings.services import time_of_day

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "build_ebird_extras.py"
spec = importlib.util.spec_from_file_location("build_ebird_extras", SCRIPT)
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)

COLUMNS = [
    ("SAMPLING EVENT IDENTIFIER", "VARCHAR"), ("GROUP IDENTIFIER", "VARCHAR"), ("STATE CODE", "VARCHAR"),
    ("LATITUDE", "DOUBLE"), ("LONGITUDE", "DOUBLE"), ("OBSERVATION DATE", "DATE"),
    ("OBSERVATION TYPE", "VARCHAR"), ("PROTOCOL CODE", "VARCHAR"), ("ALL SPECIES REPORTED", "BIGINT"),
    ("DURATION MINUTES", "BIGINT"), ("EFFORT DISTANCE KM", "DOUBLE"), ("NUMBER OBSERVERS", "BIGINT"),
    ("TIME OBSERVATIONS STARTED", "TIME"),
]


def checklist(sei, group=None, state="US-NJ", lat=38.95012, lon=-74.91049, day="2026-05-14",
              kind="Traveling", protocol="P22", complete=1, minutes=60, km=2.0, observers=1, start="07:00"):
    return (sei, group, state, lat, lon, day, kind, protocol, complete, minutes, km, observers, start)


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


def write_sed(folder, rows):
    con = duckdb.connect()
    con.execute("CREATE TABLE sed (" + ", ".join(f'"{n}" {t}' for n, t in COLUMNS) + ")")
    con.executemany("INSERT INTO sed VALUES (" + ", ".join("?" * len(COLUMNS)) + ")", rows)
    con.execute(f"COPY sed TO '{(folder / 'sed_filtered.parquet').as_posix()}' (FORMAT parquet)")
    con.close()


class BuildPointsTests(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source, self.out = self.root / "source", self.root / "data"
        self.source.mkdir()
        write_sed(self.source, KEPT + DROPPED)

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


# Cape May on May 14: sunrise about 5:48 AM and sunset about 8:04 PM daylight
# time, solar noon about 12:56 PM. On December 15 sunrise is about 7:12 AM
# standard time, which is 8:12 AM if daylight saving were wrongly applied.
TIMED = [
    checklist("S101", start="04:30", minutes=30),   # midpoint 4:45: before sunrise
    checklist("S102", start="06:00"),               # 6:30: first 2 hours after sunrise
    checklist("S103", start="10:00"),               # 10:30: mid-morning
    checklist("S110", start="10:15"),               # 10:45: mid-morning too, and no cardinal on it
    checklist("S104", start="14:00"),               # 2:30 PM: midday
    checklist("S105", start="18:30"),               # 7:00 PM: last 2 hours before sunset
    checklist("S106", start="21:00"),               # 9:30 PM: after sunset
    checklist("S107", day="2026-12-15", start="07:00", minutes=30),   # 7:15 AM EST: after sunrise
    checklist("S108", start="06:00", minutes=180),  # too long to sit in one part of the day
    checklist("S109", start=None),                  # no start time
]
PAIRS = [
    ("S106", "Eastern Screech-Owl"),
    ("S102", "Yellow Warbler"),
    *[(sei, "Northern Cardinal") for sei in ("S101", "S102", "S103", "S104", "S105", "S106", "S107", "S108", "S109")],
]


class BuildHoursTests(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source, self.out = self.root / "source", self.root / "data"
        self.source.mkdir()
        write_sed(self.source, TIMED)
        self.write_pairs(PAIRS)

    def write_pairs(self, pairs, name="pairs_00.parquet"):
        con = duckdb.connect()
        con.execute('CREATE TABLE pairs ("SAMPLING EVENT IDENTIFIER" VARCHAR, "COMMON NAME" VARCHAR)')
        con.executemany("INSERT INTO pairs VALUES (?, ?)", pairs)
        con.execute(f"COPY pairs TO '{(self.source / name).as_posix()}' (FORMAT parquet)")
        con.close()

    def run_build(self):
        return build.build_hours(self.source, self.out, self.root / "tmp", memory="1GB", threads=2)

    def read(self, name, columns):
        con = duckdb.connect()
        try:
            return con.execute(f"SELECT {columns} FROM read_parquet('{(self.out / name).as_posix()}') "
                               f"ORDER BY ALL").fetchall()
        finally:
            con.close()

    def test_places_each_checklist_by_the_sun(self):
        result = self.run_build()
        bx, by = time_of_day.block_of(38.95012, -74.91049)
        self.assertEqual(self.read(build.HOURS_DENOM_FILE, "bx, by_, season, part, checklists"),
                         [(bx, by, 1, 2, 1)] + [(bx, by, 2, part, 2 if part == 3 else 1) for part in range(1, 7)])
        self.assertEqual((result["checklists"], result["of_timed"], result["species"]), (8, 8, 3))

    def test_counts_each_bird_in_its_part_of_the_day(self):
        self.run_build()
        rows = self.read(build.HOURS_FILE, "species, season, part, detections")
        self.assertIn(("Eastern Screech-Owl", 2, 6, 1), rows)
        self.assertIn(("Yellow Warbler", 2, 2, 1), rows)
        cardinal = [row for row in rows if row[0] == "Northern Cardinal"]
        # Not on the long checklist or the one without a start time
        self.assertEqual(len(cardinal), 7)
        self.assertEqual(len(rows), 9)

    def test_counts_from_each_pairs_file_are_added_up(self):
        # The pipeline splits checklists' birds over several files, each checklist in one
        self.run_build()
        whole = self.read(build.HOURS_FILE, "*")
        first = [pair for pair in PAIRS if pair[0] in ("S101", "S102", "S106")]
        self.write_pairs(first)
        self.write_pairs([pair for pair in PAIRS if pair not in first], name="pairs_01.parquet")
        self.run_build()
        self.assertEqual(self.read(build.HOURS_FILE, "*"), whole)

    def test_leaves_no_working_files_behind(self):
        self.run_build()
        self.assertEqual(sorted(p.name for p in self.out.iterdir()),
                         [build.HOURS_README, build.HOURS_FILE, build.HOURS_DENOM_FILE])
        self.assertIn("8 of 8 such checklists were placed", (self.out / build.HOURS_README).read_text(encoding="utf-8"))
        self.assertEqual(list((self.root / "tmp").iterdir()), [])

    def test_more_reports_than_checklists_replaces_nothing(self):
        self.write_pairs(PAIRS + [("S106", "Eastern Screech-Owl")])
        self.out.mkdir()
        old = self.out / build.HOURS_FILE
        old.write_bytes(b"the last good file")
        with self.assertRaises(SystemExit):
            self.run_build()
        self.assertEqual(old.read_bytes(), b"the last good file")
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), [build.HOURS_FILE])

    def test_needs_each_checklists_birds(self):
        (self.source / "pairs_00.parquet").unlink()
        with self.assertRaises(SystemExit):
            build.main(["hours", "--source", str(self.source), "--out", str(self.out)])
