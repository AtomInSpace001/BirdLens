"""What time of day a bird is most often reported (sightings.services.time_of_day),
read from small hours60 files written per test."""
import tempfile
from datetime import date
from pathlib import Path
from unittest import mock

import duckdb
from django.test import SimpleTestCase, override_settings

from sightings.services import time_of_day
from sightings.services.time_of_day import block_of, get_time_of_day

CAPE_MAY = (38.95, -74.91)
MAY = date(2026, 5, 14)          # spring
DECEMBER = date(2026, 12, 15)    # winter
SPRING, WINTER = 2, 1
OWL = "Eastern Screech-Owl"


class TimeOfDayTestCase(SimpleTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data_dir = Path(tmp.name)
        settings_patch = override_settings(BIRDLENS_DATA_DIR=str(self.data_dir))
        settings_patch.enable()
        self.addCleanup(settings_patch.disable)
        patcher = mock.patch.object(time_of_day, "_national_cache", {})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.hours = []
        self.denom = []
        self.home = block_of(*CAPE_MAY)

    def block(self, offset=(0, 0), checklists=(100,) * 6, detections=(0,) * 6, species=OWL, season=SPRING):
        """One block's season: checklists and detections for each of the six
        parts of the day. offset: blocks east and north of Cape May's."""
        bx, by = self.home[0] + offset[0], self.home[1] + offset[1]
        for part, (n, found) in enumerate(zip(checklists, detections), start=1):
            self.denom.append((bx, by, season, part, n))
            if found:
                self.hours.append((species, bx, by, season, part, found))

    def write(self):
        con = duckdb.connect()
        for table, columns, rows in (
            ("hours", "species VARCHAR, bx INTEGER, by_ INTEGER, season UTINYINT, part UTINYINT, detections UINTEGER",
             self.hours),
            ("denom", "bx INTEGER, by_ INTEGER, season UTINYINT, part UTINYINT, checklists UINTEGER", self.denom),
        ):
            con.execute(f"CREATE TABLE {table} ({columns})")
            if rows:
                con.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * len(rows[0]))})", rows)
        con.execute(f"COPY hours TO '{(self.data_dir / time_of_day.HOURS_FILE).as_posix()}' (FORMAT parquet)")
        con.execute(f"COPY denom TO '{(self.data_dir / time_of_day.DENOM_FILE).as_posix()}' (FORMAT parquet)")
        con.close()

    def rates(self, result):
        return [p["rate"] for p in result["parts"]]


class PlaceTests(TimeOfDayTestCase):
    def test_no_files_means_no_answer(self):
        self.assertIsNone(get_time_of_day(*CAPE_MAY, [OWL], MAY))

    def test_a_place_reads_its_own_block(self):
        self.block(detections=(5, 2, 1, 1, 3, 40))
        self.write()
        result = get_time_of_day(*CAPE_MAY, [OWL], MAY)
        self.assertEqual((result["season"], result["area"]), ("spring", "here"))
        self.assertEqual(self.rates(result), [0.05, 0.02, 0.01, 0.01, 0.03, 0.4])
        self.assertEqual([p["key"] for p in result["parts"]],
                         ["before_sunrise", "early", "mid_morning", "midday", "late", "after_sunset"])
        self.assertEqual(result["parts"][1]["label"], "First 2 hours after sunrise")
        self.assertEqual(result["parts"][5]["checklists"], 100)
        self.assertEqual(result["parts"][5]["detections"], 40)

    def test_a_thin_place_pools_the_blocks_around_it(self):
        self.block(checklists=(10,) * 6, detections=(0, 5, 0, 0, 0, 0))
        self.block(offset=(1, 0), detections=(0, 50, 0, 0, 0, 0))
        self.write()
        result = get_time_of_day(*CAPE_MAY, [OWL], MAY)
        self.assertEqual(result["area"], "nearby")
        self.assertEqual(result["parts"][1]["checklists"], 110)
        self.assertEqual(result["parts"][1]["rate"], 0.5)

    def test_pools_two_rings_out_before_giving_up_on_the_place(self):
        self.block(offset=(2, -2), detections=(0, 30, 0, 0, 0, 0))
        self.write()
        self.assertEqual(get_time_of_day(*CAPE_MAY, [OWL], MAY)["area"], "nearby")

    def test_far_from_enough_checklists_it_reads_the_birds_range(self):
        self.block(offset=(10, 0), detections=(0, 0, 0, 0, 0, 25))
        self.write()
        result = get_time_of_day(*CAPE_MAY, [OWL], MAY)
        self.assertEqual(result["area"], "range")
        self.assertEqual(result["parts"][5]["rate"], 0.25)

    def test_a_place_where_it_was_never_reported_says_so(self):
        self.block()
        self.block(offset=(10, 0), detections=(0, 0, 0, 0, 0, 25))
        self.write()
        result = get_time_of_day(*CAPE_MAY, [OWL], MAY)
        self.assertEqual(result["area"], "here")
        self.assertEqual(self.rates(result), [0.0] * 6)

    def test_seasons_are_kept_apart(self):
        self.block(detections=(0, 0, 0, 0, 0, 40))
        self.block(detections=(0, 0, 0, 0, 0, 10), season=WINTER)
        self.write()
        result = get_time_of_day(*CAPE_MAY, [OWL], DECEMBER)
        self.assertEqual(result["season"], "winter")
        self.assertEqual(result["parts"][5]["rate"], 0.1)

    def test_parts_with_few_checklists_are_thin(self):
        self.block(checklists=(5, 200, 200, 200, 200, 200), detections=(5, 0, 0, 0, 0, 0))
        self.write()
        parts = get_time_of_day(*CAPE_MAY, [OWL], MAY)["parts"]
        self.assertEqual([p["thin"] for p in parts], [True, False, False, False, False, False])
        self.assertEqual(parts[0]["rate"], 1.0)

    def test_old_and_new_names_are_pooled(self):
        self.block(detections=(0, 10, 0, 0, 0, 0), species="Gray Jay")
        self.hours.append(("Canada Jay", *self.home, SPRING, 2, 5))
        self.write()
        self.assertEqual(get_time_of_day(*CAPE_MAY, ["Canada Jay", "Gray Jay"], MAY)["parts"][1]["rate"], 0.15)


class RangeTests(TimeOfDayTestCase):
    def test_with_no_place_it_reads_the_birds_range(self):
        self.block(detections=(0, 0, 0, 0, 0, 40))
        self.write()
        result = get_time_of_day(None, None, [OWL], MAY)
        self.assertEqual(result["area"], "range")
        self.assertEqual(result["parts"][5]["rate"], 0.4)

    def test_the_range_leaves_out_blocks_that_never_reported_it(self):
        # A western bird isn't diluted by the East's many checklists
        self.block(detections=(0, 0, 0, 0, 0, 50))
        self.block(offset=(20, 0), checklists=(10_000,) * 6)
        self.write()
        self.assertEqual(get_time_of_day(None, None, [OWL], MAY)["parts"][5]["rate"], 0.5)

    def test_the_range_uses_only_the_season_asked_about(self):
        self.block(detections=(0, 0, 0, 0, 0, 40), season=WINTER)
        self.write()
        self.assertIsNone(get_time_of_day(None, None, [OWL], MAY))

    def test_birds_the_data_cannot_measure_get_nothing(self):
        self.block(detections=(9,) * 6, species="Rock Pigeon")
        self.write()
        self.assertIsNone(get_time_of_day(*CAPE_MAY, ["Rock Pigeon"], MAY))
        self.assertIsNone(get_time_of_day(*CAPE_MAY, [], MAY))

    def test_a_bird_never_reported_has_no_range(self):
        self.block(detections=(0, 0, 0, 0, 0, 40))
        self.write()
        self.assertIsNone(get_time_of_day(None, None, ["Ivory-billed Woodpecker"], MAY))

    def test_the_range_is_remembered(self):
        self.block(detections=(0, 0, 0, 0, 0, 40))
        self.write()
        first = get_time_of_day(None, None, [OWL], MAY)
        with mock.patch.object(time_of_day.duckdb, "connect") as reopen:
            self.assertIs(get_time_of_day(None, None, [OWL], MAY), first)
        reopen.assert_not_called()

    def test_a_broken_file_means_no_answer(self):
        self.write()
        (self.data_dir / time_of_day.HOURS_FILE).write_bytes(b"not parquet")
        self.assertIsNone(get_time_of_day(*CAPE_MAY, [OWL], MAY))
        self.assertIsNone(get_time_of_day(None, None, [OWL], MAY))
