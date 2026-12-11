"""A bird's year across the lower 48 for its migration map (sightings.services.migration),
read from small rates20/denom20 parquet files written per test."""
import csv
import tempfile
from pathlib import Path
from unittest import mock

import duckdb
from django.test import SimpleTestCase, override_settings

from sightings.services import local_rates, migration
from sightings.services.local_rates import _latlon_to_cell
from sightings.services.migration import (
    CODES,
    against_season,
    get_all_paths,
    get_migration,
    get_national_season,
    has_migration_data,
)

CHECKLISTS = 100        # every cell-week in these files has this many checklists
EAST, WEST, MIDDLE = -78.0, -120.0, -100.0   # Atlantic, Pacific and Central flyway longitudes
SOUTH, NORTH = 30.0, 44.0


def block_of(lat, lon):
    cx, cy = _latlon_to_cell(lat, lon)
    return cx // migration.BLOCK_CELLS, cy // migration.BLOCK_CELLS


def migrant_lat(wk):
    """A bird wintering at 30°N and summering at 44°N, moving in weeks 8-24 and 30-48."""
    if wk < 8 or wk > 48:
        return SOUTH
    if wk <= 24:
        return SOUTH + (NORTH - SOUTH) * (wk - 8) / 16
    if wk < 30:
        return NORTH
    return NORTH - (NORTH - SOUTH) * (wk - 30) / 18


class MigrationTestCase(SimpleTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data_dir = Path(tmp.name)
        settings_patch = override_settings(BIRDLENS_DATA_DIR=str(self.data_dir))
        settings_patch.enable()
        self.addCleanup(settings_patch.disable)
        # Both modules remember their files and answers; start clean
        for module, name, value in ((local_rates, "_rates_path", None), (local_rates, "_species", None),
                                    (local_rates, "_national", None), (migration, "_block_totals", None),
                                    (migration, "_cache", {}), (migration, "_all_sums", None),
                                    (migration, "_all_paths", {}), (migration, "_season_cache", {})):
            patcher = mock.patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.rates = []
        self.denom = {}

    def report(self, species, lat, lon, wk, detections, spread=1):
        """Reports in the block around (lat, lon) and the blocks `spread` either side,
        each through the middle cell of its block."""
        bx, by = block_of(lat, lon)
        for dx in range(-spread, spread + 1):
            for dy in range(-spread, spread + 1):
                cx = (bx + dx) * migration.BLOCK_CELLS + 1
                cy = (by + dy) * migration.BLOCK_CELLS + 1
                self.rates.append((species, cx, cy, wk, detections, CHECKLISTS))
                self.denom[(cx, cy, wk)] = CHECKLISTS

    def migrant(self, species, lon, detections=40, weeks=range(1, 53)):
        for wk in weeks:
            self.report(species, migrant_lat(wk), lon, wk, detections)

    def write(self):
        con = duckdb.connect()
        for table, columns, rows in (
            ("rates20", "species VARCHAR, cx INTEGER, cy INTEGER, wk INTEGER, detections INTEGER, checklists INTEGER",
             self.rates),
            ("denom20", "cx INTEGER, cy INTEGER, wk BIGINT, checklists BIGINT",
             [(*key, n) for key, n in self.denom.items()]),
        ):
            # Through a CSV file: DuckDB binds query parameters slowly, about
            # a millisecond each, and a migrant's year is thousands of values
            source = self.data_dir / f"{table}.csv"
            with open(source, "w", newline="", encoding="utf-8") as f:
                csv.writer(f).writerows(rows)
            con.execute(f"CREATE TABLE {table} ({columns})")
            con.execute(f"COPY {table} FROM '{source.as_posix()}' (HEADER false)")
            con.execute(f"COPY {table} TO '{(self.data_dir / (table + '.parquet')).as_posix()}' (FORMAT PARQUET)")
        con.close()

    def paths(self, result, season=None):
        return [p for p in result["paths"] if season is None or p["season"] == season]


class ArrowTests(MigrationTestCase):
    def test_a_migrant_gets_a_northward_spring_path_and_a_southward_fall_one(self):
        self.migrant("Broad-winged Hawk", EAST)
        self.write()
        result = get_migration(["Broad-winged Hawk"], year=2026)

        spring, fall = self.paths(result, "spring"), self.paths(result, "fall")
        self.assertEqual([p["flyway"] for p in spring], ["Atlantic"])
        self.assertEqual(spring[0]["direction"], "north")
        self.assertEqual([p["direction"] for p in fall], ["south"])
        # Every two weeks through spring, moving north the whole way
        points = spring[0]["points"]
        self.assertEqual([p[2] for p in points], list(range(8, 25, 2)))
        self.assertEqual([p[1] for p in points], sorted(p[1] for p in points))
        self.assertAlmostEqual(points[0][0], EAST, delta=1)
        # 14° of latitude is about 960 miles
        self.assertAlmostEqual(spring[0]["miles"], 960, delta=60)
        self.assertEqual(spring[0]["summary"],
                         f"Atlantic flyway: its reports shift about {spring[0]['miles']:,} miles north "
                         "from mid-February to early June.")
        self.assertEqual(result["note"], "")

    def test_a_resident_gets_no_arrows_and_says_so(self):
        for wk in range(1, 53):
            self.report("Northern Cardinal", 38.0, EAST, wk, 50)
        self.write()
        result = get_migration(["Northern Cardinal"])
        self.assertEqual(result["paths"], [])
        self.assertIn("stays in much the same places all year", result["note"])

    def test_a_bird_that_barely_moves_gets_the_other_note(self):
        # Present only from April to June, in one place: no path, not a resident
        for wk in range(14, 26):
            self.report("Least Flycatcher", 42.0, EAST, wk, 30)
        self.write()
        result = get_migration(["Least Flycatcher"])
        self.assertEqual(result["paths"], [])
        self.assertEqual(result["note"], "Its reports don't shift far enough, often enough, to draw its migration.")

    def test_eastern_and_western_birds_get_a_path_each_not_one_between(self):
        self.migrant("Swainson's Thrush", EAST)
        self.migrant("Swainson's Thrush", WEST)
        self.write()
        spring = self.paths(get_migration(["Swainson's Thrush"]), "spring")
        self.assertEqual([p["flyway"] for p in spring], ["Pacific", "Atlantic"])   # west to east
        self.assertAlmostEqual(spring[0]["points"][0][0], WEST, delta=1)
        self.assertAlmostEqual(spring[1]["points"][0][0], EAST, delta=1)

    def test_a_flyway_with_a_small_share_of_the_bird_gets_no_path(self):
        self.migrant("Broad-winged Hawk", EAST, detections=50)
        self.migrant("Broad-winged Hawk", MIDDLE, detections=2)     # a few percent of its reports
        self.write()
        flyways = {p["flyway"] for p in get_migration(["Broad-winged Hawk"])["paths"]}
        self.assertEqual(flyways, {"Atlantic"})

    def test_a_path_runs_only_while_the_bird_moves(self):
        # North from mid-February to mid-April, then it stays put and its
        # reports drift a little south: the arrow mustn't turn back
        def lat(wk):
            if wk <= 8:
                return 30.0
            if wk <= 16:
                return 30.0 + 10.0 * (wk - 8) / 8
            return 39.8 if wk == 24 else 40.0
        for wk in range(1, 27):
            self.report("Broad-winged Hawk", lat(wk), EAST, wk, 40)
        self.write()
        spring = self.paths(get_migration(["Broad-winged Hawk"], year=2026), "spring")[0]
        self.assertEqual([p[2] for p in spring["points"]], [8, 10, 12, 14, 16])
        self.assertEqual(spring["direction"], "north")
        self.assertTrue(spring["summary"].endswith("from mid-February to mid-April."), spring["summary"])

    def test_short_shifts_are_not_drawn(self):
        for wk in range(1, 53):
            self.report("Carolina Wren", 38.0 + (1.0 if 20 <= wk <= 30 else 0.0), EAST, wk, 40)
        self.write()
        self.assertEqual(get_migration(["Carolina Wren"])["paths"], [])

    def test_a_path_against_the_season_is_marked(self):
        # An owl that birders find in the north in late winter and in the
        # south by June: its reports shift south through spring
        for wk in range(1, 53):
            self.report("Eastern Screech-Owl", NORTH - (NORTH - SOUTH) * min(max(wk - 8, 0), 16) / 16, EAST, wk, 40)
        self.migrant("Broad-winged Hawk", EAST)
        self.write()
        owl = get_migration(["Eastern Screech-Owl"])["paths"]
        self.assertEqual([(p["season"], p["direction"], p["against_season"]) for p in owl], [("spring", "south", True)])
        hawk = get_migration(["Broad-winged Hawk"])["paths"]
        self.assertEqual([(p["season"], p["against_season"]) for p in hawk], [("spring", False), ("fall", False)])


class AgainstSeasonTests(SimpleTestCase):
    def test_south_in_spring_and_north_in_fall_run_against_the_season(self):
        for season, direction, against in (
            ("spring", "south", True), ("spring", "southeast", True), ("spring", "southwest", True),
            ("spring", "north", False), ("spring", "northwest", False), ("spring", "east", False),
            ("spring", "west", False),
            ("fall", "north", True), ("fall", "northeast", True), ("fall", "northwest", True),
            ("fall", "south", False), ("fall", "southeast", False), ("fall", "east", False), ("fall", "west", False),
        ):
            with self.subTest(season=season, direction=direction):
                self.assertIs(against_season(season, direction), against)


class RangeTests(MigrationTestCase):
    def week_code(self, result, wk, lat, lon):
        """The code of the block around (lat, lon) in week wk."""
        bx, by = block_of(lat, lon)
        corners = migration._block_corners(bx, by)
        return result["weeks"][wk - 1][result["blocks"].index(corners)]

    def test_each_week_has_one_code_per_block(self):
        self.migrant("Broad-winged Hawk", EAST)
        self.write()
        result = get_migration(["Broad-winged Hawk"], year=2026)
        self.assertEqual(len(result["weeks"]), 52)
        self.assertTrue(all(len(codes) == len(result["blocks"]) for codes in result["weeks"]))
        self.assertTrue(all(len(corners) == 8 for corners in result["blocks"]))
        # Winter range is shaded in January and empty in July
        self.assertNotEqual(self.week_code(result, 2, SOUTH, EAST), "0")
        self.assertEqual(self.week_code(result, 27, SOUTH, EAST), "0")

    def test_codes_hold_the_share_of_checklists(self):
        for detections, wk in ((40, 10), (5, 11), (75, 12), (1, 13)):
            self.report("Snow Goose", 40.0, -90.0, wk, detections, spread=0)
        self.write()
        result = get_migration(["Snow Goose"])
        codes = [self.week_code(result, wk, 40.0, -90.0) for wk in (10, 11, 12, 13)]
        # 40%, 5%, 75% (shown as 60% or more), and a single report (not shown)
        self.assertEqual(codes, [CODES[41], CODES[6], CODES[-1], "0"])

    def test_one_off_reports_are_not_shaded(self):
        for checklists, detections, wk in ((1000, 2, 10), (1000, 6, 11), (100, 1, 12)):
            bx, by = block_of(40.0, -90.0)
            cell = (bx * 3 + 1, by * 3 + 1)
            self.rates.append(("Snow Goose", *cell, wk, detections, checklists))
            self.denom[(*cell, wk)] = checklists
        self.write()
        result = get_migration(["Snow Goose"])
        # 2 in 1,000 is a stray; 6 in 1,000 counts (under 1%); one report never does
        codes = [self.week_code(result, wk, 40.0, -90.0) for wk in (10, 11, 12)]
        self.assertEqual(codes, ["0", CODES[1], "0"])

    def test_blocks_with_few_checklists_are_left_blank(self):
        bx, by = block_of(40.0, -90.0)
        cell = (bx * 3 + 1, by * 3 + 1)
        self.rates += [("Snow Goose", *cell, 10, 5, 10), ("Snow Goose", *cell, 11, 6, 40)]
        self.denom.update({(*cell, 10): 10, (*cell, 11): 40})
        self.write()
        result = get_migration(["Snow Goose"])
        self.assertEqual(self.week_code(result, 10, 40.0, -90.0), "0")
        self.assertEqual(self.week_code(result, 11, 40.0, -90.0), CODES[16])   # 6 of 40 = 15%

    def test_a_block_pools_its_nine_cells(self):
        bx, by = block_of(40.0, -90.0)
        for dx in range(3):
            self.rates.append(("Snow Goose", bx * 3 + dx, by * 3, 10, 2, 10))
            self.denom[(bx * 3 + dx, by * 3, 10)] = 10
        self.write()
        # 6 reports on 30 checklists across three cells: 20%
        self.assertEqual(self.week_code(get_migration(["Snow Goose"]), 10, 40.0, -90.0), CODES[21])

    def test_week_labels_name_each_weeks_first_day(self):
        self.migrant("Broad-winged Hawk", EAST)
        self.write()
        labels = get_migration(["Broad-winged Hawk"], year=2026)["labels"]
        self.assertEqual(len(labels), 52)
        # 2026's week 1 starts on December 29, 2025: it's named from January 1
        self.assertEqual(labels[:2], ["January 1", "January 5"])
        self.assertEqual(labels[49], "December 7")


class LookupTests(MigrationTestCase):
    def test_old_and_new_names_are_pooled(self):
        self.report("Gray Jay", 45.0, -90.0, 10, 3, spread=0)
        self.report("Canada Jay", 45.0, -90.0, 10, 3, spread=0)
        self.write()
        result = get_migration(["Canada Jay", "Gray Jay"])
        self.assertEqual(result["weeks"][9], CODES[7])   # 6 of 100

    def test_a_bird_not_in_the_data_has_no_map(self):
        self.migrant("Broad-winged Hawk", EAST)
        self.write()
        self.assertIsNone(get_migration(["Ivory-billed Woodpecker"]))
        self.assertIsNone(get_migration([]))

    def test_undercounted_birds_have_no_map(self):
        self.report("Rock Pigeon", 40.0, -90.0, 10, 30)
        self.write()
        self.assertIsNone(get_migration(["Rock Pigeon"]))
        self.assertFalse(has_migration_data(["Rock Pigeon"]))

    def test_missing_files_mean_no_map_and_are_not_remembered(self):
        self.assertIsNone(get_migration(["Broad-winged Hawk"]))
        self.assertFalse(has_migration_data(["Broad-winged Hawk"]))
        self.migrant("Broad-winged Hawk", EAST)
        self.write()
        self.assertIsNotNone(get_migration(["Broad-winged Hawk"]))
        self.assertTrue(has_migration_data(["Broad-winged Hawk"]))

    def test_answers_are_remembered(self):
        self.migrant("Broad-winged Hawk", EAST)
        self.write()
        first = get_migration(["Broad-winged Hawk"])
        with mock.patch.object(migration, "_reports_by_block") as reread:
            self.assertIs(get_migration(["Broad-winged Hawk"]), first)
        reread.assert_not_called()



class NationalSeasonTests(MigrationTestCase):
    """The bird's year across its lower-48 range, for a bird page with no place."""

    def cell(self, species, lat, lon, wk, detections, checklists):
        bx, by = block_of(lat, lon)
        cx, cy = bx * migration.BLOCK_CELLS + 1, by * migration.BLOCK_CELLS + 1
        if detections:
            self.rates.append((species, cx, cy, wk, detections, checklists))
        self.denom[(cx, cy, wk)] = checklists

    def test_weeks_sum_the_blocks_it_was_reported_in(self):
        for wk in range(1, 53):
            self.cell("Northern Cardinal", 35.0, -80.0, wk, 40, 100)
            self.cell("Northern Cardinal", 40.0, -85.0, wk, 20, 100)
            # Never reported here: not part of its range
            self.cell("Northern Cardinal", 45.0, -110.0, wk, 0, 5000)
        self.write()
        weeks = get_national_season(["Northern Cardinal"])
        self.assertEqual(len(weeks), 52)
        self.assertEqual(weeks[0], {"wk": 1, "checklists": 200, "detections": 60})

    def test_a_resident_stays_flat_when_fewer_blocks_are_birded_in_winter(self):
        for wk in range(1, 53):
            self.cell("Northern Cardinal", 35.0, -80.0, wk, 40, 100)
            winter = wk <= 8 or wk >= 48
            # A northern block of its range with hardly anyone out in winter
            self.cell("Northern Cardinal", 44.0, -90.0, wk, 0 if winter else 40, 10 if winter else 100)
        self.write()
        rates = {w["detections"] / w["checklists"] for w in get_national_season(["Northern Cardinal"])}
        self.assertEqual(rates, {0.4})

    def test_a_bird_not_in_the_data_has_no_year(self):
        self.cell("Northern Cardinal", 35.0, -80.0, 10, 40, 100)
        self.write()
        self.assertIsNone(get_national_season(["Ivory-billed Woodpecker"]))
        self.assertIsNone(get_national_season(["Rock Pigeon"]))

    def test_missing_files_mean_no_year_and_are_not_remembered(self):
        self.assertIsNone(get_national_season(["Northern Cardinal"]))
        self.cell("Northern Cardinal", 35.0, -80.0, 10, 40, 100)
        self.write()
        self.assertIsNotNone(get_national_season(["Northern Cardinal"]))

    def test_answers_are_remembered(self):
        self.cell("Northern Cardinal", 35.0, -80.0, 10, 40, 100)
        self.write()
        first = get_national_season(["Northern Cardinal"])
        with mock.patch.object(migration, "_reports_by_block") as reread:
            self.assertIs(get_national_season(["Northern Cardinal"]), first)
        reread.assert_not_called()


class MapWorthLinkingTests(MigrationTestCase):
    def test_a_stray_has_no_map_worth_linking(self):
        self.migrant("Broad-winged Hawk", EAST)
        self.report("Crane Hawk", 30.0, -97.0, 40, 2, spread=0)
        self.denom[(0, 0, 1)] = 1_000_000     # a country's worth of checklists
        self.write()
        self.assertTrue(has_migration_data(["Broad-winged Hawk"]))
        # 2 reports in over a million checklists: under MIN_MAP_SHARE
        self.assertFalse(has_migration_data(["Crane Hawk"]))
        self.assertIsNotNone(get_migration(["Crane Hawk"]))   # the map itself still opens


class EveryBirdTests(MigrationTestCase):
    """get_all_paths: every bird's paths at once, for the Migration page."""

    def setUp(self):
        super().setUp()
        self.migrant("Broad-winged Hawk", EAST)
        self.migrant("Swainson's Thrush", EAST)
        self.migrant("Swainson's Thrush", WEST)
        for wk in range(1, 53):
            self.report("Northern Cardinal", 38.0, EAST, wk, 50)
        self.report("Rock Pigeon", 40.0, -90.0, 10, 30)
        self.write()

    def kept(self):
        return sorted(self.data_dir.glob("migration-sums-*"))

    def forget(self):
        """What a new process starts with."""
        migration._all_sums = None
        migration._block_totals = None
        migration._all_paths.clear()

    def test_each_bird_gets_the_paths_its_own_map_draws(self):
        every = get_all_paths(2026)
        for name in ("Broad-winged Hawk", "Swainson's Thrush", "Northern Cardinal"):
            with self.subTest(name):
                self.assertEqual(every[name], get_migration([name], year=2026)["paths"])
        self.assertEqual(len(every["Swainson's Thrush"]), 4)    # spring and fall, east and west
        self.assertEqual(every["Northern Cardinal"], [])

    def test_undercounted_birds_are_left_out(self):
        self.assertNotIn("Rock Pigeon", get_all_paths(2026))

    def test_the_sums_are_kept_beside_the_data_for_next_time(self):
        first = get_all_paths(2026)
        self.assertEqual(len(self.kept()), 1)
        self.forget()
        with mock.patch.object(migration, "_work_out_sums") as work_out:
            self.assertEqual(get_all_paths(2026), first)
        work_out.assert_not_called()

    def test_new_data_starts_afresh(self):
        get_all_paths(2026)
        old = self.kept()
        self.migrant("Blackpoll Warbler", MIDDLE)
        self.write()
        self.forget()
        self.assertIn("Blackpoll Warbler", get_all_paths(2026))
        self.assertEqual(len(self.kept()), 1)
        self.assertNotEqual(self.kept(), old)

    def test_a_folder_it_cannot_write_to_still_gets_its_paths(self):
        with mock.patch.object(migration.os, "replace", side_effect=PermissionError("read-only")):
            every = get_all_paths(2026)
        self.assertTrue(every["Broad-winged Hawk"])
        self.assertEqual(self.kept(), [])     # nothing half-written left behind

    def test_answers_are_remembered_for_the_year(self):
        first = get_all_paths(2026)
        with mock.patch.object(migration, "_sums_for_every_bird") as reread:
            self.assertIs(get_all_paths(2026), first)
            self.assertEqual(get_all_paths(2027).keys(), first.keys())   # paths again, from the same sums
        reread.assert_not_called()


class EveryBirdWithoutDataTests(MigrationTestCase):
    def test_missing_files_give_nothing_and_are_not_remembered(self):
        self.assertIsNone(get_all_paths(2026))
        self.migrant("Broad-winged Hawk", EAST)
        self.write()
        self.assertTrue(get_all_paths(2026)["Broad-winged Hawk"])
