"""A bird's best places across the US, from tiny rates_hs.parquet and
hotspot_names.parquet files written for each test: ranked by a share that
counts for less on few checklists, each in its own best weeks, spread out,
and never a hotspot the public can't visit."""
import tempfile
from pathlib import Path
from unittest import mock

import duckdb
from django.test import SimpleTestCase, override_settings

from core.lookups import LookupCache
from sightings.services import best_places as bp


def write(folder, name, columns, rows):
    con = duckdb.connect()
    con.execute(f"CREATE TABLE t ({columns})")
    con.executemany(f"INSERT INTO t VALUES ({', '.join('?' * len(rows[0]))})", rows)
    con.execute(f"COPY t TO '{(Path(folder) / name).as_posix()}' (FORMAT parquet)")
    con.close()


def year(peak_weeks, share, checklists=200, off_share=0.02):
    """{wk: (detections, checklists)}: share in peak_weeks, off_share in the rest."""
    return {wk: (round((share if wk in peak_weeks else off_share) * checklists), checklists) for wk in range(1, 53)}


class WilsonTests(SimpleTestCase):
    def test_a_share_on_many_checklists_beats_a_perfect_one_on_few(self):
        self.assertGreater(bp.wilson_low(289, 301), bp.wilson_low(65, 65))

    def test_it_never_exceeds_the_share(self):
        for d, n in ((0, 50), (10, 50), (50, 50), (300, 1000)):
            self.assertLessEqual(bp.wilson_low(d, n), d / n)
            self.assertGreaterEqual(bp.wilson_low(d, n), 0)

    def test_no_checklists_is_no_chance(self):
        self.assertEqual(bp.wilson_low(0, 0), 0.0)


class BestWeeksTests(SimpleTestCase):
    def test_the_run_of_strong_weeks_around_the_peak(self):
        weeks = year(range(20, 27), 0.6)
        weeks[23] = (140, 200)   # the peak, 70%
        self.assertEqual(bp.best_weeks(weeks, 23), (20, 26))

    def test_a_winter_run_joins_across_the_new_year(self):
        self.assertEqual(bp.best_weeks(year({49, 50, 51, 52, 1, 2, 3}, 0.5), 52), (49, 3))

    def test_all_year_is_none(self):
        self.assertIsNone(bp.best_weeks(year(range(1, 53), 0.5), 10))

    def test_one_weak_week_breaks_the_year(self):
        weeks = year(range(1, 53), 0.5)
        weeks[30] = (2, 200)
        self.assertEqual(bp.best_weeks(weeks, 10), (31, 29))

    def test_a_week_without_enough_checklists_ends_the_run(self):
        weeks = year(range(20, 27), 0.6)
        del weeks[24]
        self.assertEqual(bp.best_weeks(weeks, 22), (20, 23))


class FilesMixin:
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        patch = override_settings(BIRDLENS_DATA_DIR=self.folder)
        patch.enable()
        self.addCleanup(patch.disable)
        for name, value in (("_best", LookupCache()), ("_names", None), ("_names_key", None)):
            patcher = mock.patch.object(bp, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_rates(self, rows):
        write(self.folder, bp.RATES_FILE,
              'species VARCHAR, "LOCALITY ID" VARCHAR, wk INTEGER, detections BIGINT, checklists BIGINT', rows)

    def write_names(self, rows):
        write(self.folder, bp.NAMES_FILE, "loc_id VARCHAR, name VARCHAR, state_code VARCHAR, lat DOUBLE, lon DOUBLE", rows)


class RankHotspotsTests(FilesMixin, SimpleTestCase):
    def test_well_birded_beats_a_quiet_perfect_hotspot(self):
        self.write_rates([
            ("Sandhill Crane", "QUIET", 44, 65, 65),
            ("Sandhill Crane", "FAMOUS", 48, 289, 301),
        ])
        ranked = bp.rank_hotspots(["Sandhill Crane"])
        self.assertEqual([h["loc_id"] for h in ranked], ["FAMOUS", "QUIET"])
        self.assertEqual((ranked[0]["week"], ranked[0]["detections"], ranked[0]["checklists"]), (48, 289, 301))

    def test_each_hotspot_once_at_its_best_week(self):
        self.write_rates([
            ("Snowy Owl", "L1", 1, 226, 294),
            ("Snowy Owl", "L1", 52, 168, 221),
            ("Snowy Owl", "L1", 50, 60, 200),
        ])
        ranked = bp.rank_hotspots(["Snowy Owl"])
        self.assertEqual(len(ranked), 1)
        self.assertEqual(ranked[0]["week"], 1)
        self.assertEqual(ranked[0]["weeks"], (52, 1))   # week 50 is under three quarters of the peak

    def test_older_names_count_with_the_current_one(self):
        self.write_rates([("Willet", "L1", 20, 30, 120), ("Western Willet", "L1", 20, 6, 120)])
        self.assertEqual(bp.rank_hotspots(["Willet", "Western Willet"])[0]["detections"], 36)

    def test_weeks_with_few_checklists_and_one_off_reports_are_left_out(self):
        self.write_rates([
            ("Painted Bunting", "THIN", 25, 40, 40),     # under 50 checklists
            ("Painted Bunting", "STRAY", 25, 2, 300),    # two reports: likely strays
            ("Painted Bunting", "GOOD", 25, 60, 120),
        ])
        self.assertEqual([h["loc_id"] for h in bp.rank_hotspots(["Painted Bunting"])], ["GOOD"])

    def test_birds_the_data_cant_measure_get_nothing(self):
        self.write_rates([("Rock Pigeon", "L1", 20, 100, 120)])
        self.assertIsNone(bp.rank_hotspots(["Rock Pigeon"]))


class GetBestPlacesTests(FilesMixin, SimpleTestCase):
    def setUp(self):
        super().setUp()
        self.write_rates([
            ("Bald Eagle", "CONOWINGO", 48, 378, 415),
            ("Bald Eagle", "BELOW_DAM", 48, 300, 340),    # 5 km from Conowingo: the same trip
            ("Bald Eagle", "RANGE", 48, 150, 155),        # a military range
            ("Bald Eagle", "DAFTER", 7, 219, 228),
            ("Bald Eagle", "MERGED", 7, 200, 205),        # eBird no longer lists it
        ])
        self.write_names([
            ("CONOWINGO", "Conowingo Dam", "US-MD", 39.657, -76.174),
            ("BELOW_DAM", "Conowingo Dam--Fisherman's Park", "US-MD", 39.66, -76.18),
            ("RANGE", "Fort Example--West Range (Limited access)", "US-TX", 31.1, -97.9),
            ("DAFTER", "Dafter Dump", "US-MI", 46.37, -84.43),
        ])

    def test_places_are_named_spread_out_and_open_to_visit(self):
        places = bp.get_best_places(["Bald Eagle"])["places"]
        self.assertEqual([p["loc_id"] for p in places], ["DAFTER", "CONOWINGO"])
        self.assertEqual((places[0]["name"], places[0]["state"], places[0]["state_code"]),
                         ("Dafter Dump", "Michigan", "US-MI"))
        self.assertEqual((places[1]["lat"], places[1]["lon"], places[1]["week"]), (39.657, -76.174, 48))

    def test_it_stops_at_the_number_shown(self):
        self.assertEqual(len(bp.get_best_places(["Bald Eagle"], shown=1)["places"]), 1)

    def test_closed_names(self):
        for name in ("Fort Hood--West Range Central (Limited access)", "Lake X (restricted access)",
                     "Smith Farm (private property)", "Refuge (access by permit only)", "No Access Rd. (no public access)"):
            self.assertTrue(bp.CLOSED.search(name), name)
        for name in ("Conowingo Dam", "Access Point Park", "Jasper-Pulaski FWA--Sandhill Crane Viewing Area"):
            self.assertFalse(bp.CLOSED.search(name), name)

    def test_without_the_names_file_there_are_no_places(self):
        (Path(self.folder) / bp.NAMES_FILE).unlink()
        self.assertIsNone(bp.get_best_places(["Bald Eagle"]))

    def test_without_the_rates_file_there_are_no_places(self):
        (Path(self.folder) / bp.RATES_FILE).unlink()
        with self.assertLogs("core.lookups", "WARNING"):
            self.assertIsNone(bp.get_best_places(["Bald Eagle"]))

    def test_a_bird_reported_nowhere_has_an_empty_list(self):
        self.assertEqual(bp.get_best_places(["Kirtland's Warbler"]), {"places": []})

    def test_birds_the_data_cant_measure_get_nothing(self):
        self.assertIsNone(bp.get_best_places(["Rock Pigeon"]))

    def test_places_are_available_with_both_files_and_a_bird_the_data_measures(self):
        self.assertTrue(bp.places_available({"Bald Eagle"}))
        self.assertTrue(bp.places_available({"Rock Pigeon", "Bald Eagle"}))
        self.assertFalse(bp.places_available({"Rock Pigeon"}))
        self.assertFalse(bp.places_available({""}))
        (Path(self.folder) / bp.NAMES_FILE).unlink()
        self.assertFalse(bp.places_available({"Bald Eagle"}))

    def test_without_the_rates_file_no_places_are_available(self):
        (Path(self.folder) / bp.RATES_FILE).unlink()
        self.assertFalse(bp.places_available({"Bald Eagle"}))

    def test_each_birds_answer_is_kept_not_its_whole_ranking(self):
        with mock.patch.object(bp, "rank_hotspots", wraps=bp.rank_hotspots) as rank:
            first = bp.get_best_places(["Bald Eagle"])
            self.assertEqual(bp.get_best_places(["Bald Eagle"]), first)
        rank.assert_called_once()
        kept = list(bp._best._answers.values())
        self.assertEqual([value for value, _expires in kept], [first])

    def test_new_names_are_read_when_the_file_changes(self):
        self.assertEqual(bp.get_best_places(["Bald Eagle"])["places"][0]["name"], "Dafter Dump")
        names = Path(self.folder) / bp.NAMES_FILE
        names.unlink()
        self.write_names([("DAFTER", "Dafter Landfill", "US-MI", 46.37, -84.43)])
        self.assertEqual(bp.get_best_places(["Bald Eagle"])["places"][0]["name"], "Dafter Landfill")
