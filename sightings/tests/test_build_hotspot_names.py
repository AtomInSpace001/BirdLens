"""scripts/build_hotspot_names.py, run on a tiny denom_hs.parquet and a few
rows of eBird's hotspot CSV: it names only the data's hotspots, keeps names
with commas and quotes whole, skips rows it can't place, and never asks
eBird without a key."""
import importlib.util
import os
import tempfile
from pathlib import Path
from unittest import mock

import duckdb
from django.test import SimpleTestCase

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "build_hotspot_names.py"
spec = importlib.util.spec_from_file_location("build_hotspot_names", SCRIPT)
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)

CSV = (
    'L123,US,US-IN,US-IN-073,41.1203,-86.9285,"Jasper-Pulaski FWA--Sandhill Crane Viewing Area",2026-12-10 08:00,252,4210\r\n'
    'L456,US,US-MD,US-MD-025,39.657,-76.174,"Conowingo Dam, Fisherman\'s Park",2026-12-11 07:30,240,9001\r\n'
    'L789,US,US-NY,US-NY-099,42.8,-76.9,"Not in the data",2026-12-01 09:00,90,40\r\n'
    'L000,US,US-TX,US-TX-001,,-97.0,"No place",2026-12-01 09:00,1,1\r\n'
    'short,row\r\n'
)


class ParseTests(SimpleTestCase):
    def test_names_with_commas_stay_whole(self):
        hotspots = build.parse(CSV)
        self.assertEqual(hotspots["L456"], ("Conowingo Dam, Fisherman's Park", "US-MD", 39.657, -76.174))
        self.assertEqual(hotspots["L123"][0], "Jasper-Pulaski FWA--Sandhill Crane Viewing Area")

    def test_rows_without_a_place_are_skipped(self):
        self.assertEqual(set(build.parse(CSV)), {"L123", "L456", "L789"})

    def test_a_blank_name_gets_a_stand_in(self):
        self.assertEqual(build.parse("L1,US,US-WA,US-WA-061,47.7,-121.9,  ,x,1,1\n")["L1"][0], "Unnamed hotspot")


class BuildTests(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.out = Path(folder.name)
        con = duckdb.connect()
        con.execute('CREATE TABLE d ("LOCALITY ID" VARCHAR, wk INTEGER, checklists BIGINT)')
        con.executemany("INSERT INTO d VALUES (?, ?, ?)",
                        [("L123", 44, 300), ("L123", 45, 310), ("L456", 48, 415), ("L999", 10, 60)])
        con.execute(f"COPY d TO '{(self.out / build.DENOM_FILE).as_posix()}' (FORMAT parquet)")
        con.close()

    def test_it_names_the_data_hotspots_eBird_still_lists(self):
        counts = build.build(self.out, CSV)
        self.assertEqual(counts, {"in_data": 3, "named": 2, "us_hotspots": 3})
        con = duckdb.connect()
        rows = con.execute("SELECT * FROM read_parquet(?) ORDER BY loc_id",
                           [str(self.out / build.NAMES_FILE)]).fetchall()
        con.close()
        self.assertEqual(rows, [
            ("L123", "Jasper-Pulaski FWA--Sandhill Crane Viewing Area", "US-IN", 41.1203, -86.9285),
            ("L456", "Conowingo Dam, Fisherman's Park", "US-MD", 39.657, -76.174),
        ])
        self.assertFalse((self.out / (build.NAMES_FILE + ".part")).exists())

    def test_it_replaces_an_older_file(self):
        build.build(self.out, CSV)
        build.build(self.out, CSV.replace("Conowingo Dam, Fisherman's Park", "Conowingo Dam"))
        con = duckdb.connect()
        names = [name for (name,) in con.execute("SELECT name FROM read_parquet(?) ORDER BY loc_id",
                                                 [str(self.out / build.NAMES_FILE)]).fetchall()]
        con.close()
        self.assertEqual(names[1], "Conowingo Dam")

    def test_without_a_key_it_asks_nothing(self):
        with mock.patch.dict(os.environ, {"EBIRD_API_KEY": ""}), \
                mock.patch.object(build, "fetch") as fetch, self.assertRaises(SystemExit):
            build.main(["--out", str(self.out)])
        fetch.assert_not_called()

    def test_it_asks_eBird_as_LeBird(self):
        response = mock.Mock(text=CSV)
        with mock.patch.object(build.requests, "get", return_value=response) as get:
            self.assertEqual(build.fetch("k"), CSV)
        headers = get.call_args.kwargs["headers"]
        self.assertEqual(headers["User-Agent"], build.USER_AGENT)
        self.assertEqual(headers["X-eBirdApiToken"], "k")
        self.assertEqual(get.call_args.kwargs["params"], {"fmt": "csv"})
