"""Local encounter rates read from rates20.parquet and denom20.parquet (eBird Basic Dataset grid)."""
from datetime import date, timedelta
from unittest import mock

from django.test import SimpleTestCase

from core.dates import iso_week
from core.testing import DataFolderMixin, write_parquet
from sightings.services import local_rates
from sightings.services.local_rates import (
    get_area_rates,
    get_local_rates,
    get_local_squares,
    get_local_year,
    get_national_shares,
    searched_cells,
    wide_radius_miles,
)

WEST_LAFAYETTE = (40.4259, -86.9081)
DAY = date(2026, 5, 12)


class GridTests(SimpleTestCase):
    def test_weeks_run_1_to_52(self):
        self.assertEqual(iso_week(date(2026, 1, 5)), 2)
        self.assertEqual(iso_week(date(2026, 12, 31)), 52)  # ISO week 53, folded in

    def test_cells_floor_toward_negative_infinity(self):
        # EPSG:5070's origin is 23°N 96°W. Points 5 km either side of it must
        # land in different 20 km cells, which plain integer division gets wrong.
        self.assertEqual(searched_cells(23.05, -95.95, 0), [(0, 0)])
        self.assertEqual(searched_cells(22.95, -95.95, 0), [(0, -1)])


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


class LocalDataTestCase(DataFolderMixin, SimpleTestCase):
    """Each test writes its own small parquet files to a temporary folder."""

    def setUp(self):
        super().setUp()
        self.start_clean(local_rates, _cache={}, _year_cache={}, _species=None, _national=None, _wide_cache={},
                         _area_cache={})
        # Every search here is from the middle of cell (5, 7)
        patcher = mock.patch.object(local_rates, "_to_albers", return_value=CENTRE)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.wk = iso_week(DAY)

    def write_parquet(self, name, columns, rows):
        path = self.data_dir / name
        write_parquet(path, columns, rows)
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


class WideRadiusTests(LocalDataTestCase):
    """A wide area: the smallest of 30, 50, 75, 100 and 150 miles whose every
    week has 1,000 checklists. From the middle of cell (5, 7), cell (5 + k, 7)
    is (k - 0.5) x 20 km away: (7, 7) within 30 miles, (8, 7) within 50."""

    def write_denom(self, per_cell):
        """per_cell: {(cx, cy): checklists in every week, or {wk: checklists}}."""
        rows = []
        for (cx, cy), n in per_cell.items():
            for wk in range(1, 53):
                count = n.get(wk, 0) if isinstance(n, dict) else n
                if count:
                    rows.append((cx, cy, wk, count))
        self.write_parquet("denom20.parquet", "cx INTEGER, cy INTEGER, wk BIGINT, checklists BIGINT", rows)

    def test_enough_checklists_close_by_keeps_it_small(self):
        self.write_denom({(5, 7): 600, (7, 7): 400})
        self.assertEqual(wide_radius_miles(*WEST_LAFAYETTE), 30)

    def test_it_grows_until_every_week_has_enough(self):
        self.write_denom({(5, 7): 600, (8, 7): 400, (30, 7): 5000})
        self.assertEqual(wide_radius_miles(*WEST_LAFAYETTE), 50)

    def test_one_thin_week_widens_it(self):
        # Week 5 has only 900 within 50 miles; 100 more sit 110 km away (75 miles)
        self.write_denom({(5, 7): {wk: 1000 if wk != 5 else 900 for wk in range(1, 53)}, (11, 7): {5: 100}})
        self.assertEqual(wide_radius_miles(*WEST_LAFAYETTE), 75)

    def test_never_enough_gives_the_widest(self):
        self.write_denom({(5, 7): 999})
        self.assertEqual(wide_radius_miles(*WEST_LAFAYETTE), 150)

    def test_missing_files_give_nothing_and_are_not_cached(self):
        self.assertIsNone(wide_radius_miles(*WEST_LAFAYETTE))
        self.write_denom({(5, 7): 1000})
        self.assertEqual(wide_radius_miles(*WEST_LAFAYETTE), 30)

    def test_answers_are_cached(self):
        self.write_denom({(5, 7): 1000})
        self.assertEqual(wide_radius_miles(*WEST_LAFAYETTE), 30)
        (self.data_dir / "denom20.parquet").unlink()
        self.assertEqual(wide_radius_miles(*WEST_LAFAYETTE), 30)


class LocalSquaresTests(LocalDataTestCase):
    """Where nearby: each 20 km square within 50 km, in one week."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(local_rates, "_squares_cache", {})
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self):
        wk = self.wk
        self.write_parquet(
            "rates20.parquet",
            "species VARCHAR, cx INTEGER, cy INTEGER, wk INTEGER, detections INTEGER, checklists INTEGER",
            [
                ("American Robin", 5, 7, wk, 10, 40),      # the place's own square
                ("American Robin", 4, 7, wk, 20, 60),
                ("American Robin", 7, 7, wk, 50, 50),
                ("American Robin", 6, 8, wk, 4, 10),       # too few checklists to say
                ("American Robin", 30, 7, wk, 50, 50),     # 500 km away
                ("American Robin", 5, 7, wk + 1, 40, 40),  # another week
                ("Rock Pigeon", 5, 7, wk, 1, 40),
            ],
        )
        self.write_parquet(
            "denom20.parquet",
            "cx INTEGER, cy INTEGER, wk BIGINT, checklists BIGINT",
            [(5, 7, wk, 40), (4, 7, wk, 60), (7, 7, wk, 50), (6, 8, wk, 10), (30, 7, wk, 50),
             (5, 8, wk, 100),          # birded, and no robin reported
             (5, 7, wk + 1, 40)],
        )

    def test_each_birded_square_nearby_gets_its_share(self):
        self.write()
        squares = get_local_squares(*WEST_LAFAYETTE, ["American Robin"], self.wk)
        self.assertEqual(sorted(q["rate"] for q in squares), [0.0, 0.25, 0.3333, 0.4, 1.0])
        here = [q for q in squares if q["here"]]
        self.assertEqual((len(here), here[0]["rate"], here[0]["checklists"]), (1, 0.25, 40))
        self.assertTrue(all(len(q["corners"]) == 4 for q in squares))

    def test_squares_with_few_checklists_are_thin_not_zero(self):
        self.write()
        thin = [q for q in get_local_squares(*WEST_LAFAYETTE, ["American Robin"], self.wk) if q["thin"]]
        self.assertEqual([(q["checklists"], q["detections"]) for q in thin], [(10, 4)])

    def test_birds_the_data_cannot_measure_or_missing_files_give_nothing(self):
        self.assertIsNone(get_local_squares(*WEST_LAFAYETTE, ["American Robin"], self.wk))
        self.write()
        self.assertIsNone(get_local_squares(*WEST_LAFAYETTE, ["Rock Pigeon"], self.wk))

    def test_a_week_nobody_birded_gives_nothing(self):
        self.write()
        self.assertIsNone(get_local_squares(*WEST_LAFAYETTE, ["American Robin"], 30))

    def test_answers_are_remembered(self):
        self.write()
        first = get_local_squares(*WEST_LAFAYETTE, ["American Robin"], self.wk)
        with mock.patch.object(local_rates.duckdb, "connect") as reopen:
            self.assertIs(get_local_squares(*WEST_LAFAYETTE, ["American Robin"], self.wk), first)
        reopen.assert_not_called()


class AreaRatesTests(LocalDataTestCase):
    """A place with few checklists that week uses the area around it. Cells 1 to 2
    steps from (5, 7) are within 30 miles; 5 steps away is 90 km, within 75."""

    def write(self, checklists, reports):
        self.write_parquet("denom20.parquet", "cx INTEGER, cy INTEGER, wk BIGINT, checklists BIGINT", checklists)
        self.write_parquet(
            "rates20.parquet",
            "species VARCHAR, cx INTEGER, cy INTEGER, wk INTEGER, detections INTEGER, checklists INTEGER", reports)

    def area(self):
        return get_area_rates(*WEST_LAFAYETTE, 3, DAY)

    def test_stops_at_the_first_area_with_enough(self):
        wk = self.wk
        self.write(
            [(5, 7, wk, 6), (7, 7, wk, 54), (10, 7, wk, 5000)],
            [("Rough-legged Hawk", 5, 7, wk, 3, 6), ("Rough-legged Hawk", 7, 7, wk, 15, 54),
             ("Mallard", 10, 7, wk, 4000, 5000)])
        miles, rates, here = self.area()
        self.assertEqual(miles, 30)
        hawk = rates["Rough-legged Hawk"]
        self.assertEqual((hawk["area_rate"], hawk["checklists"]), (18 / 60, 60))
        self.assertEqual((hawk["own_detections"], hawk["own_checklists"]), (3, 6))
        # 3 of its own 6, and the area's 30% as 10 more
        self.assertAlmostEqual(hawk["rate"], (3 + 10 * 0.3) / 16)
        self.assertEqual(rates["Mallard"]["rate"], 0.0)  # only further out
        self.assertEqual(here, {"Rough-legged Hawk"})

    def test_looks_further_where_the_first_area_has_too_few(self):
        wk = self.wk
        self.write([(5, 7, wk, 6), (10, 7, wk, 94)], [("Mallard", 10, 7, wk, 50, 94)])
        miles, rates, _ = self.area()
        self.assertEqual((miles, rates["Mallard"]["area_rate"]), (75, 0.5))

    def test_the_more_checklists_a_place_has_the_more_its_own_count(self):
        wk = self.wk
        self.write([(5, 7, wk, 40), (6, 7, wk, 160)], [("Sage Thrasher", 5, 7, wk, 20, 40)])
        _, rates, _ = self.area()
        self.assertEqual(rates["Sage Thrasher"]["area_rate"], 0.1)
        self.assertAlmostEqual(rates["Sage Thrasher"]["rate"], (20 + 1) / 50)

    def test_birds_of_the_place_come_from_any_week(self):
        wk = self.wk
        self.write(
            [(5, 7, wk + 20, 9), (6, 7, wk, 100)],
            [("Sharp-tailed Grouse", 5, 7, wk + 20, 2, 9), ("Sharp-tailed Grouse", 6, 7, wk, 12, 100),
             ("Canvasback", 6, 7, wk, 30, 100)])
        _, rates, here = self.area()
        self.assertEqual(here, {"Sharp-tailed Grouse"})
        self.assertAlmostEqual(rates["Canvasback"]["rate"], 0.3)  # about then, but not known to live here

    def test_undercounted_birds_are_left_out(self):
        self.write([(6, 7, self.wk, 100)], [("Rock Pigeon", 6, 7, self.wk, 1, 100), ("Mallard", 6, 7, self.wk, 1, 100)])
        self.assertEqual(set(self.area()[1]), {"Mallard"})

    def test_no_answer_without_enough_anywhere_or_without_the_files(self):
        self.assertIsNone(self.area())
        self.write([(6, 7, self.wk, 49)], [("Mallard", 6, 7, self.wk, 1, 49)])
        self.assertIsNone(self.area())
