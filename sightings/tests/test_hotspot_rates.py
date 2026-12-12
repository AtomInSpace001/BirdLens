"""How often each eBird hotspot's checklists reported a bird, from tiny
rates_hs.parquet and denom_hs.parquet files written for each test."""
import tempfile
from pathlib import Path
from unittest import mock

import duckdb
from django.test import SimpleTestCase, override_settings

from sightings.services import hotspot_rates as hr


def write(folder, name, columns, rows):
    con = duckdb.connect()
    con.execute(f"CREATE TABLE t ({columns})")
    con.executemany(f"INSERT INTO t VALUES ({', '.join('?' * len(rows[0]))})", rows)
    con.execute(f"COPY t TO '{(Path(folder) / name).as_posix()}' (FORMAT parquet)")
    con.close()


DENOM = [("L1", 20, 120), ("L2", 20, 60), ("L3", 20, 30), ("L1", 21, 100)]
RATES = [
    ("Willet", "L1", 20, 30, 120),
    ("Western Willet", "L1", 20, 6, 120),   # an older name for the same bird
    ("Willet", "L1", 21, 90, 100),           # another week
    ("Red Knot", "L2", 20, 12, 60),          # another bird
    ("Rock Pigeon", "L1", 20, 5, 120),       # undercounted: see NOT_COVERED
]


class HotspotRatesTests(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        patch = override_settings(BIRDLENS_DATA_DIR=self.folder)
        patch.enable()
        self.addCleanup(patch.disable)
        cache = mock.patch.object(hr, "_cache", {})
        cache.start()
        self.addCleanup(cache.stop)

    def write_files(self):
        write(self.folder, hr.DENOM_FILE, '"LOCALITY ID" VARCHAR, wk BIGINT, checklists BIGINT', DENOM)
        write(self.folder, hr.RATES_FILE,
              'species VARCHAR, "LOCALITY ID" VARCHAR, wk INTEGER, detections BIGINT, checklists BIGINT', RATES)

    def test_every_hotspot_in_the_week_with_the_birds_reports(self):
        self.write_files()
        self.assertEqual(hr.get_hotspot_rates(["Willet"], 20), {
            "L1": {"checklists": 120, "detections": 30},
            "L2": {"checklists": 60, "detections": 0},    # checklists there, no Willet
            "L3": {"checklists": 30, "detections": 0},
        })

    def test_older_names_are_counted_with_the_current_one(self):
        self.write_files()
        self.assertEqual(hr.get_hotspot_rates(["Willet", "Western Willet"], 20)["L1"],
                         {"checklists": 120, "detections": 36})

    def test_each_week_is_its_own(self):
        self.write_files()
        self.assertEqual(hr.get_hotspot_rates(["Willet"], 21), {"L1": {"checklists": 100, "detections": 90}})

    def test_birds_the_data_cannot_measure_have_none(self):
        self.write_files()
        self.assertIsNone(hr.get_hotspot_rates(["Rock Pigeon"], 20))
        self.assertIsNone(hr.get_hotspot_rates([], 20))

    def test_missing_files_give_none_and_are_not_cached(self):
        self.assertIsNone(hr.get_hotspot_rates(["Willet"], 20))
        self.write_files()
        self.assertEqual(hr.get_hotspot_rates(["Willet"], 20)["L1"]["detections"], 30)

    def test_answers_are_cached(self):
        self.write_files()
        first = hr.get_hotspot_rates(["Willet"], 20)
        (Path(self.folder) / hr.RATES_FILE).unlink()
        self.assertEqual(hr.get_hotspot_rates(["Willet"], 20), first)
