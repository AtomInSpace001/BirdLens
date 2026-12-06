"""Local encounter rates read from rates20.parquet (eBird Basic Dataset grid)."""
import tempfile
from datetime import date
from pathlib import Path
from unittest import mock

import duckdb
from django.test import SimpleTestCase, override_settings

from sightings.services import local_rates
from sightings.services.local_rates import _date_to_week, _latlon_to_cell, get_local_rates

WEST_LAFAYETTE = (40.4259, -86.9081)
DAY = date(2026, 5, 12)


class GridTests(SimpleTestCase):
    def test_weeks_run_1_to_52(self):
        self.assertEqual(_date_to_week(date(2026, 1, 5)), 2)
        self.assertEqual(_date_to_week(date(2026, 12, 31)), 52)  # ISO week 53, folded in

    def test_cells_floor_toward_negative_infinity(self):
        # EPSG:5070's origin is 23°N 96°W. Points 5 km either side of it must
        # land in different 20 km cells, which plain integer division gets wrong.
        self.assertEqual(_latlon_to_cell(23.05, -95.95), (0, 0))
        self.assertEqual(_latlon_to_cell(22.95, -95.95), (0, -1))


class LocalRatesTests(SimpleTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data_dir = Path(tmp.name)
        settings_patch = override_settings(BIRDLENS_DATA_DIR=str(self.data_dir))
        settings_patch.enable()
        self.addCleanup(settings_patch.disable)
        # The module remembers the file path and past answers; start clean
        for name, value in (("_rates_path", None), ("_cache", {})):
            patcher = mock.patch.object(local_rates, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.cx, self.cy = _latlon_to_cell(*WEST_LAFAYETTE)
        self.wk = _date_to_week(DAY)

    def write_rates(self, rows):
        path = self.data_dir / "rates20.parquet"
        con = duckdb.connect()
        con.execute("CREATE TABLE r (species VARCHAR, cx INTEGER, cy INTEGER, wk INTEGER, "
                    "detections INTEGER, checklists INTEGER)")
        con.executemany("INSERT INTO r VALUES (?, ?, ?, ?, ?, ?)", rows)
        con.execute(f"COPY r TO '{path.as_posix()}' (FORMAT PARQUET)")
        con.close()
        return path

    def sample_rows(self):
        cx, cy, wk = self.cx, self.cy, self.wk
        return [
            ("American Robin", cx, cy, wk, 10, 40),
            ("American Robin", cx + 1, cy - 1, wk, 20, 60),  # neighbouring cell
            ("American Robin", cx + 2, cy, wk, 50, 50),      # two cells away
            ("American Robin", cx, cy, wk + 1, 50, 50),      # following week
            ("Snowy Owl", cx, cy, wk, 0, 40),
        ]

    def test_missing_data_file_returns_nothing(self):
        self.assertEqual(get_local_rates(*WEST_LAFAYETTE, 8, DAY), {})

    def test_pools_neighbouring_cells_for_the_week(self):
        self.write_rates(self.sample_rows())
        self.assertEqual(get_local_rates(*WEST_LAFAYETTE, 8, DAY), {
            "American Robin": {"rate": 0.3, "checklists": 100},
            "Snowy Owl": {"rate": 0.0, "checklists": 40},
        })

    def test_larger_radius_reaches_more_cells(self):
        self.write_rates(self.sample_rows())
        robin = get_local_rates(*WEST_LAFAYETTE, 25, DAY)["American Robin"]
        self.assertEqual(robin["checklists"], 150)
        self.assertAlmostEqual(robin["rate"], 80 / 150)

    def test_answers_are_cached(self):
        path = self.write_rates(self.sample_rows())
        first = get_local_rates(*WEST_LAFAYETTE, 8, DAY)
        path.unlink()
        self.assertEqual(get_local_rates(*WEST_LAFAYETTE, 8, DAY), first)

    def test_projection_failure_returns_nothing(self):
        with mock.patch.object(local_rates, "_latlon_to_cell", side_effect=ValueError("bad point")):
            self.assertEqual(get_local_rates(*WEST_LAFAYETTE, 8, DAY), {})
