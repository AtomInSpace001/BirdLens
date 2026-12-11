"""Checklists inside each park in the four weeks around a day, from a tiny
checklist_points.parquet written for each test."""
import tempfile
from datetime import date
from pathlib import Path

import duckdb
from django.test import SimpleTestCase, override_settings

from sightings.services import park_checklists as pc


def write_points(folder, rows):
    """checklist_points.parquet from (lat_e3, lon_e3, wk, checklists) rows."""
    path = Path(folder) / pc.POINTS_FILE
    con = duckdb.connect()
    con.execute("CREATE TABLE p (lat_e3 INTEGER, lon_e3 INTEGER, wk UTINYINT, checklists UINTEGER)")
    con.executemany("INSERT INTO p VALUES (?, ?, ?, ?)", rows)
    con.execute(f"COPY p TO '{path.as_posix()}' (FORMAT parquet)")
    con.close()
    return path


# A park 0.02 degrees square, as Esri sends it: [lon, lat] points, outer ring clockwise
OUTER = [[-74.92, 38.94], [-74.92, 38.96], [-74.90, 38.96], [-74.90, 38.94], [-74.92, 38.94]]
# Land in its middle it doesn't own
HOLE = [[-74.915, 38.945], [-74.905, 38.945], [-74.905, 38.955], [-74.915, 38.955], [-74.915, 38.945]]
WEEK_20 = date(2026, 5, 14)   # ISO week 20: the window is weeks 18 to 21

POINTS = [
    (38950, -74918, 20, 5), (38950, -74918, 30, 7),        # in the park, but not in its hole
    (38950, -74910, 20, 11),                               # in the hole
    (38970, -74910, 20, 13),                               # north of the park
    (38942, -74902, 18, 2), (38942, -74902, 21, 3),        # in the park, at the window's ends
    (38942, -74902, 17, 1000), (38942, -74902, 22, 100),   # in the park, just outside the window
]


class WindowTests(SimpleTestCase):
    def test_two_weeks_before_and_one_after(self):
        self.assertEqual(pc.window_weeks(WEEK_20), [18, 19, 20, 21])

    def test_wraps_at_the_start_of_the_year(self):
        self.assertEqual(pc.window_weeks(date(2026, 1, 1)), [1, 2, 51, 52])

    def test_week_53_counts_as_52(self):
        self.assertEqual(date(2026, 12, 31).isocalendar().week, 53)
        self.assertEqual(pc.window_weeks(date(2026, 12, 31)), [1, 50, 51, 52])


class CountTests(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        write_points(folder.name, POINTS)
        patch = override_settings(BIRDLENS_DATA_DIR=folder.name)
        patch.enable()
        self.addCleanup(patch.disable)

    def test_counts_places_inside_the_park_in_the_four_weeks(self):
        self.assertEqual(pc.count_checklists({"Tiger Mountain": [[OUTER]]}, WEEK_20), {"Tiger Mountain": 5 + 11 + 2 + 3})

    def test_a_hole_is_left_out(self):
        self.assertEqual(pc.count_checklists({"Tiger Mountain": [[OUTER, HOLE]]}, WEEK_20), {"Tiger Mountain": 5 + 2 + 3})

    def test_overlapping_parcels_count_a_place_once(self):
        self.assertEqual(pc.count_checklists({"Tiger Mountain": [[OUTER], [OUTER]]}, WEEK_20)["Tiger Mountain"], 21)

    def test_each_park_counts_its_own_parcels(self):
        west = [[-74.92, 38.94], [-74.92, 38.96], [-74.914, 38.96], [-74.914, 38.94], [-74.92, 38.94]]
        north = [[-74.92, 38.965], [-74.92, 38.975], [-74.90, 38.975], [-74.90, 38.965], [-74.92, 38.965]]
        counts = pc.count_checklists({"West": [[west]], "North": [[north]], "Both": [[west], [north]]}, WEEK_20)
        self.assertEqual(counts, {"West": 5, "North": 13, "Both": 18})

    def test_an_unclosed_ring_is_closed(self):
        self.assertEqual(pc.count_checklists({"Tiger Mountain": [[OUTER[:-1]]]}, WEEK_20)["Tiger Mountain"], 21)

    def test_a_park_with_no_points_inside_counts_zero(self):
        empty = [[-75.0, 38.0], [-75.0, 38.01], [-74.99, 38.01], [-74.99, 38.0], [-75.0, 38.0]]
        self.assertEqual(pc.count_checklists({"Quiet Park": [[empty]]}, WEEK_20), {"Quiet Park": 0})

    def test_a_park_with_no_usable_outline_has_no_count(self):
        counts = pc.count_checklists({"Odd": [[[[None, 38.9], "x"]]], "Tiger Mountain": [[OUTER]]}, WEEK_20)
        self.assertEqual(counts, {"Tiger Mountain": 21})
        self.assertEqual(pc.count_checklists({"Odd": [[[[1, 2]]]]}, WEEK_20), {})


class PlaceCountTests(CountTests):
    """count_at_places: checklists at a hotspot's own point, in the window."""

    def test_counts_the_checklists_at_each_point_in_the_four_weeks(self):
        self.assertEqual(pc.count_at_places([(38.95, -74.918), (38.942, -74.902)], WEEK_20), [5, 5])

    def test_a_point_nobody_birded_counts_zero(self):
        self.assertEqual(pc.count_at_places([(38.95, -74.918), (40.0, -80.0)], WEEK_20), [5, 0])

    def test_points_round_as_the_file_does_halves_away_from_zero(self):
        # -74.9175 is -74917.5 thousandths: DuckDB's round() makes it -74918, as the file has it
        self.assertEqual(pc.count_at_places([(38.9504, -74.9175)], WEEK_20), [5])

    def test_no_places_need_no_reading(self):
        self.assertEqual(pc.count_at_places([], WEEK_20), [])


class NoDataTests(SimpleTestCase):
    def test_no_file_means_no_counts(self):
        with tempfile.TemporaryDirectory() as folder, override_settings(BIRDLENS_DATA_DIR=folder):
            self.assertFalse(pc.available())
            self.assertIsNone(pc.count_checklists({"Tiger Mountain": [[OUTER]]}, WEEK_20))
            self.assertIsNone(pc.count_at_places([(38.95, -74.918)], WEEK_20))
