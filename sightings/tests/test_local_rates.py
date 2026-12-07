"""Local encounter rates read from rates20.parquet and denom20.parquet (eBird Basic Dataset grid)."""
import tempfile
from datetime import date, timedelta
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
        for name, value in (("_rates_path", None), ("_cache", {}), ("_species", None)):
            patcher = mock.patch.object(local_rates, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.cx, self.cy = _latlon_to_cell(*WEST_LAFAYETTE)
        self.wk = _date_to_week(DAY)

    def write_parquet(self, name, columns, rows):
        path = self.data_dir / name
        con = duckdb.connect()
        con.execute(f"CREATE TABLE t ({columns})")
        con.executemany(f"INSERT INTO t VALUES ({', '.join('?' * len(rows[0]))})", rows)
        con.execute(f"COPY t TO '{path.as_posix()}' (FORMAT PARQUET)")
        con.close()
        return path

    def write_sample_data(self, denom=True):
        cx, cy, wk = self.cx, self.cy, self.wk
        rates = self.write_parquet(
            "rates20.parquet",
            "species VARCHAR, cx INTEGER, cy INTEGER, wk INTEGER, detections INTEGER, checklists INTEGER",
            [
                ("American Robin", cx, cy, wk, 10, 40),
                ("American Robin", cx + 1, cy - 1, wk, 20, 60),  # neighbouring cell
                ("American Robin", cx + 2, cy, wk, 50, 50),      # two cells away
                ("American Robin", cx, cy, wk + 1, 50, 50),      # following week
                ("Snowy Owl", cx, cy, wk + 1, 5, 50),            # reported here, but not this week
                ("Rock Pigeon", cx, cy, wk, 1, 40),              # undercounted: see NOT_COVERED
            ],
        )
        if denom:
            self.write_parquet(
                "denom20.parquet",
                "cx INTEGER, cy INTEGER, wk BIGINT, checklists BIGINT",
                [
                    (cx, cy, wk, 40),
                    (cx + 1, cy - 1, wk, 60),
                    (cx - 1, cy, wk, 100),   # neighbouring cell where nobody saw a robin
                    (cx + 2, cy, wk, 50),
                    (cx, cy, wk + 1, 50),
                ],
            )
        return rates

    def test_missing_data_files_return_nothing(self):
        self.assertEqual(get_local_rates(*WEST_LAFAYETTE, 8, DAY), {})

    def test_rates_without_checklist_totals_return_nothing(self):
        # Without denom20 there's no telling 0% from no data
        self.write_sample_data(denom=False)
        self.assertEqual(get_local_rates(*WEST_LAFAYETTE, 8, DAY), {})

    def test_rates_count_every_checklist_in_the_area(self):
        self.write_sample_data()
        # 30 of the 200 checklists in the 3x3 block that week, including the
        # 100 from the cell where nobody reported one
        self.assertEqual(get_local_rates(*WEST_LAFAYETTE, 8, DAY)["American Robin"],
                         {"rate": 0.15, "checklists": 200})

    def test_tracked_birds_nobody_reported_score_zero(self):
        self.write_sample_data()
        self.assertEqual(get_local_rates(*WEST_LAFAYETTE, 8, DAY), {
            "American Robin": {"rate": 0.15, "checklists": 200},
            "Snowy Owl": {"rate": 0.0, "checklists": 200},
        })

    def test_birds_the_dataset_cannot_measure_are_left_out(self):
        self.write_sample_data()
        self.assertIn("Rock Pigeon", local_rates.NOT_COVERED)
        self.assertNotIn("Rock Pigeon", get_local_rates(*WEST_LAFAYETTE, 8, DAY))

    def test_larger_radius_reaches_more_cells(self):
        self.write_sample_data()
        robin = get_local_rates(*WEST_LAFAYETTE, 25, DAY)["American Robin"]
        self.assertEqual(robin["checklists"], 250)
        self.assertAlmostEqual(robin["rate"], 80 / 250)

    def test_week_with_no_checklists_returns_nothing(self):
        self.write_sample_data()
        self.assertEqual(get_local_rates(*WEST_LAFAYETTE, 8, DAY + timedelta(weeks=8)), {})

    def test_answers_are_cached(self):
        path = self.write_sample_data()
        first = get_local_rates(*WEST_LAFAYETTE, 8, DAY)
        path.unlink()
        (self.data_dir / "denom20.parquet").unlink()
        self.assertEqual(get_local_rates(*WEST_LAFAYETTE, 8, DAY), first)

    def test_failures_are_not_cached(self):
        self.assertEqual(get_local_rates(*WEST_LAFAYETTE, 8, DAY), {})
        self.write_sample_data()
        self.assertIn("American Robin", get_local_rates(*WEST_LAFAYETTE, 8, DAY))

    def test_projection_failure_returns_nothing(self):
        with mock.patch.object(local_rates, "_latlon_to_cell", side_effect=ValueError("bad point")):
            self.assertEqual(get_local_rates(*WEST_LAFAYETTE, 8, DAY), {})
