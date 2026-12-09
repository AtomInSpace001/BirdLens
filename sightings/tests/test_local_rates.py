"""Local encounter rates read from rates20.parquet and denom20.parquet (eBird Basic Dataset grid)."""
import tempfile
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import duckdb
from django.test import SimpleTestCase, override_settings

from sightings.services import local_rates
from sightings.services.local_rates import (
    _date_to_week,
    _latlon_to_cell,
    get_local_rates,
    get_local_year,
    get_national_shares,
    searched_cells,
)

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


# Albers metres of a place in the middle of grid cell (5, 7)
CENTRE = (5 * 20_000 + 10_000, 7 * 20_000 + 10_000)
NEAR_WEST_EDGE = (5 * 20_000 + 1_000, CENTRE[1])


class SearchedCellsTests(SimpleTestCase):
    def cells(self, where, radius_km):
        with mock.patch.object(local_rates, "_to_albers", return_value=where):
            return searched_cells(*WEST_LAFAYETTE, radius_km)

    def test_small_search_mid_cell_reads_only_that_cell(self):
        self.assertEqual(self.cells(CENTRE, 3), [(5, 7)])

    def test_search_near_an_edge_adds_the_cell_beside_it(self):
        self.assertEqual(self.cells(NEAR_WEST_EDGE, 3), [(5, 7), (4, 7)])

    def test_corners_count_only_once_the_circle_reaches_them(self):
        # Corners are 14.1 km from the middle of the cell
        self.assertEqual(set(self.cells(CENTRE, 12)), {(5, 7), (4, 7), (6, 7), (5, 6), (5, 8)})
        self.assertEqual(len(self.cells(CENTRE, 15)), 9)

    def test_own_cell_matches_the_grid_formula(self):
        self.assertEqual(searched_cells(*WEST_LAFAYETTE, 3)[0], _latlon_to_cell(*WEST_LAFAYETTE))


class LocalDataTestCase(SimpleTestCase):
    """Each test writes its own small parquet files to a temporary folder."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data_dir = Path(tmp.name)
        settings_patch = override_settings(BIRDLENS_DATA_DIR=str(self.data_dir))
        settings_patch.enable()
        self.addCleanup(settings_patch.disable)
        # The module remembers the file path and past answers; start clean.
        # Every search here is from the middle of cell (5, 7).
        for name, value in (("_rates_path", None), ("_cache", {}), ("_year_cache", {}), ("_species", None),
                            ("_national", None)):
            patcher = mock.patch.object(local_rates, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(local_rates, "_to_albers", return_value=CENTRE)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.wk = _date_to_week(DAY)

    def write_parquet(self, name, columns, rows):
        path = self.data_dir / name
        con = duckdb.connect()
        con.execute(f"CREATE TABLE t ({columns})")
        con.executemany(f"INSERT INTO t VALUES ({', '.join('?' * len(rows[0]))})", rows)
        con.execute(f"COPY t TO '{path.as_posix()}' (FORMAT PARQUET)")
        con.close()
        return path


class LocalRatesTests(LocalDataTestCase):
    def write_sample_data(self, denom=True):
        wk = self.wk
        rates = self.write_parquet(
            "rates20.parquet",
            "species VARCHAR, cx INTEGER, cy INTEGER, wk INTEGER, detections INTEGER, checklists INTEGER",
            [
                ("American Robin", 5, 7, wk, 10, 40),       # the place's own cell
                ("American Robin", 4, 7, wk, 20, 60),       # the cell to the west
                ("American Robin", 6, 6, wk, 30, 100),      # a corner cell
                ("American Robin", 7, 7, wk, 50, 50),       # two cells away
                ("American Robin", 5, 7, wk + 1, 50, 50),   # following week
                ("Snowy Owl", 5, 7, wk + 1, 5, 50),         # reported here, but not this week
                ("Rock Pigeon", 5, 7, wk, 1, 40),           # undercounted: see NOT_COVERED
            ],
        )
        if denom:
            self.write_parquet(
                "denom20.parquet",
                "cx INTEGER, cy INTEGER, wk BIGINT, checklists BIGINT",
                [
                    (5, 7, wk, 40),
                    (4, 7, wk, 60),
                    (5, 8, wk, 100),   # the cell to the north, where nobody saw a robin
                    (6, 6, wk, 100),
                    (7, 7, wk, 50),
                    (5, 7, wk + 1, 50),
                ],
            )
        return rates

    def test_missing_data_files_return_nothing(self):
        self.assertEqual(get_local_rates(*WEST_LAFAYETTE, 3, DAY), {})

    def test_rates_without_checklist_totals_return_nothing(self):
        # Without denom20 there's no telling 0% from no data
        self.write_sample_data(denom=False)
        self.assertEqual(get_local_rates(*WEST_LAFAYETTE, 3, DAY), {})

    def test_small_search_reads_only_its_own_cell(self):
        self.write_sample_data()
        self.assertEqual(get_local_rates(*WEST_LAFAYETTE, 3, DAY)["American Robin"],
                         {"rate": 0.25, "checklists": 40})

    def test_rates_count_every_checklist_in_the_cells_searched(self):
        self.write_sample_data()
        # 12 km reaches the four neighbouring cells but not the corners:
        # 30 of 200 checklists, including the 100 from the cell where
        # nobody reported one
        self.assertEqual(get_local_rates(*WEST_LAFAYETTE, 12, DAY)["American Robin"],
                         {"rate": 0.15, "checklists": 200})

    def test_tracked_birds_nobody_reported_score_zero(self):
        self.write_sample_data()
        self.assertEqual(get_local_rates(*WEST_LAFAYETTE, 12, DAY), {
            "American Robin": {"rate": 0.15, "checklists": 200},
            "Snowy Owl": {"rate": 0.0, "checklists": 200},
        })

    def test_birds_the_dataset_cannot_measure_are_left_out(self):
        self.write_sample_data()
        self.assertIn("Rock Pigeon", local_rates.NOT_COVERED)
        self.assertNotIn("Rock Pigeon", get_local_rates(*WEST_LAFAYETTE, 12, DAY))

    def test_larger_radius_reaches_the_corners(self):
        self.write_sample_data()
        robin = get_local_rates(*WEST_LAFAYETTE, 15, DAY)["American Robin"]
        self.assertEqual(robin["checklists"], 300)
        self.assertAlmostEqual(robin["rate"], 60 / 300)

    def test_week_with_no_checklists_returns_nothing(self):
        self.write_sample_data()
        self.assertEqual(get_local_rates(*WEST_LAFAYETTE, 3, DAY + timedelta(weeks=8)), {})

    def test_answers_are_cached(self):
        path = self.write_sample_data()
        first = get_local_rates(*WEST_LAFAYETTE, 3, DAY)
        path.unlink()
        (self.data_dir / "denom20.parquet").unlink()
        self.assertEqual(get_local_rates(*WEST_LAFAYETTE, 3, DAY), first)

    def test_failures_are_not_cached(self):
        self.assertEqual(get_local_rates(*WEST_LAFAYETTE, 3, DAY), {})
        self.write_sample_data()
        self.assertIn("American Robin", get_local_rates(*WEST_LAFAYETTE, 3, DAY))

    def test_projection_failure_returns_nothing(self):
        self.write_sample_data()
        with mock.patch.object(local_rates, "_to_albers", side_effect=ValueError("bad point")):
            self.assertEqual(get_local_rates(*WEST_LAFAYETTE, 3, DAY), {})


class LocalYearTests(LocalDataTestCase):
    """get_local_year: one bird's 52 weeks in the searched cells."""

    def write_year(self):
        self.write_parquet(
            "rates20.parquet",
            "species VARCHAR, cx INTEGER, cy INTEGER, wk INTEGER, detections INTEGER, checklists INTEGER",
            [
                ("Willet", 5, 7, 20, 6, 30),
                ("Willet", 4, 7, 20, 4, 20),             # the cell to the west
                ("Western Willet", 5, 7, 21, 3, 30),     # an older name for the same bird
                ("Willet", 9, 9, 20, 99, 99),            # far outside the search
                ("Red Knot", 5, 7, 20, 2, 30),           # another bird
                ("Rock Pigeon", 5, 7, 20, 1, 30),        # undercounted: see NOT_COVERED
            ],
        )
        self.write_parquet(
            "denom20.parquet",
            "cx INTEGER, cy INTEGER, wk BIGINT, checklists BIGINT",
            [(5, 7, 20, 30), (4, 7, 20, 20), (5, 7, 21, 30), (5, 7, 30, 8), (9, 9, 20, 99)],
        )

    def test_every_week_comes_back_in_order(self):
        self.write_year()
        year = get_local_year(*WEST_LAFAYETTE, 3, ["Willet"])
        self.assertEqual([w["wk"] for w in year], list(range(1, 53)))
        self.assertEqual(year[19], {"wk": 20, "checklists": 30, "detections": 6})
        # A week nobody birded, and one with checklists but no Willets
        self.assertEqual(year[0], {"wk": 1, "checklists": 0, "detections": 0})
        self.assertEqual(year[29], {"wk": 30, "checklists": 8, "detections": 0})

    def test_a_wider_search_adds_up_the_cells_it_reaches(self):
        self.write_year()
        year = get_local_year(*WEST_LAFAYETTE, 12, ["Willet"])
        self.assertEqual(year[19], {"wk": 20, "checklists": 50, "detections": 10})

    def test_older_names_are_counted_with_the_current_one(self):
        self.write_year()
        year = get_local_year(*WEST_LAFAYETTE, 3, ["Willet", "Western Willet"])
        self.assertEqual(year[20], {"wk": 21, "checklists": 30, "detections": 3})

    def test_birds_the_dataset_cannot_measure_return_nothing(self):
        self.write_year()
        self.assertIsNone(get_local_year(*WEST_LAFAYETTE, 3, ["Rock Pigeon"]))
        self.assertIsNone(get_local_year(*WEST_LAFAYETTE, 3, []))

    def test_a_place_nobody_birded_returns_nothing(self):
        self.write_year()
        with mock.patch.object(local_rates, "_to_albers", return_value=(100 * 20_000, 100 * 20_000)):
            self.assertIsNone(get_local_year(*WEST_LAFAYETTE, 3, ["Willet"]))

    def test_missing_files_return_nothing_and_are_not_cached(self):
        self.assertIsNone(get_local_year(*WEST_LAFAYETTE, 3, ["Willet"]))
        self.write_year()
        self.assertIsNotNone(get_local_year(*WEST_LAFAYETTE, 3, ["Willet"]))

    def test_answers_are_cached(self):
        self.write_year()
        first = get_local_year(*WEST_LAFAYETTE, 3, ["Willet"])
        (self.data_dir / "rates20.parquet").unlink()
        self.assertEqual(get_local_year(*WEST_LAFAYETTE, 3, ["Willet"]), first)


class NationalSharesTests(LocalDataTestCase):
    """How commonly each bird is reported across the whole country (the Birds page)."""

    def write_files(self):
        self.write_parquet(
            "rates20.parquet",
            "species VARCHAR, cx INTEGER, cy INTEGER, wk INTEGER, detections INTEGER, checklists INTEGER",
            [
                ("American Robin", 5, 7, 10, 30, 100),
                ("American Robin", 40, 2, 30, 10, 100),     # far away, another week
                ("Snowy Owl", 5, 7, 10, 1, 100),
                ("Rock Pigeon", 5, 7, 10, 5, 100),           # undercounted: see NOT_COVERED
            ],
        )
        self.write_parquet(
            "denom20.parquet",
            "cx INTEGER, cy INTEGER, wk BIGINT, checklists BIGINT",
            [(5, 7, 10, 100), (40, 2, 30, 100), (9, 9, 20, 200)],   # nobody saw these birds in the last
        )

    def test_a_share_counts_every_checklist_in_the_country(self):
        self.write_files()
        shares = get_national_shares()
        self.assertEqual(shares["American Robin"], 40 / 400)
        self.assertEqual(shares["Snowy Owl"], 1 / 400)

    def test_birds_the_dataset_cannot_measure_are_left_out(self):
        self.write_files()
        self.assertNotIn("Rock Pigeon", get_national_shares())

    def test_missing_files_give_nothing_and_are_not_remembered(self):
        self.assertEqual(get_national_shares(), {})
        self.write_files()
        self.assertIn("American Robin", get_national_shares())

    def test_shares_are_read_once(self):
        self.write_files()
        first = get_national_shares()
        with mock.patch.object(local_rates.duckdb, "connect") as connect:
            self.assertIs(get_national_shares(), first)
        connect.assert_not_called()
