"""manage.py sort_data: sorted copies of the two big eBird files that answer just as the files do."""
import os
import shutil
import tempfile
from datetime import date
from io import StringIO
from itertools import product
from pathlib import Path
from unittest import mock

import duckdb
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from core.dates import iso_week
from core.lookups import LookupCache
from core.testing import DataFolderMixin, write_parquet
from sightings.management.commands import sort_data
from sightings.services import best_places, hotspot_rates, local_rates, migration

DUVALL, DAY = (47.742, -121.985), date(2027, 1, 9)
BIRDS = ("Downy Woodpecker", "Mallard", "Bald Eagle", "Rock Pigeon")
COPIES = {"rates20_birds.parquet", "rates20_places.parquet", "rates_hs_birds.parquet", "rates_hs_places.parquet"}


class SortDataTests(DataFolderMixin, SimpleTestCase):
    wk = iso_week(DAY)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.made = Path(folder.name)
        x, y = local_rates._to_albers(*DUVALL)
        cx, cy = int(x // local_rates.CELL_M), int(y // local_rates.CELL_M)
        cells = [(cx + dx, cy + dy) for dx, dy in product(range(-2, 3), repeat=2)]
        weeks, spots = range(1, 53, 6), ("L3", "L1", "L2")

        # Reported unevenly, and in no order a page would look for
        def seen(*what):
            return 5 + sum(map(ord, "".join(map(str, what)))) % 60
        for name, columns, rows in (
            ("rates20", "species VARCHAR, cx INTEGER, cy INTEGER, wk INTEGER, detections BIGINT, checklists BIGINT, rate DOUBLE",
             [(bird, *cell, wk, seen(bird, cell, wk), 100, .5) for wk, bird, cell in product(weeks, BIRDS, cells)]),
            ("rates_hs", 'species VARCHAR, "LOCALITY ID" VARCHAR, wk INTEGER, detections BIGINT, checklists BIGINT, rate DOUBLE',
             [(bird, spot, wk, seen(bird, spot, wk), 100, .5) for wk, bird, spot in product(weeks, BIRDS, spots)]),
            ("denom20", "cx INTEGER, cy INTEGER, wk BIGINT, checklists BIGINT",
             [(*cell, wk, 100) for cell, wk in product(cells, weeks)]),
            ("denom_hs", '"LOCALITY ID" VARCHAR, wk BIGINT, checklists BIGINT', [(spot, wk, 100) for spot, wk in product(spots, weeks)]),
        ):
            write_parquet(cls.made / f"{name}.parquet", columns, rows)

    def setUp(self):
        super().setUp()
        shutil.copytree(self.made, self.data_dir, dirs_exist_ok=True)

    def sort(self):
        said = StringIO()
        call_command("sort_data", stdout=said)
        return said.getvalue()

    def answers(self):
        """What the pages ask, each asked afresh."""
        self.start_clean(local_rates, _cache={}, _year_cache={}, _squares_cache={}, _area_cache={}, _species=None, _national=None)
        self.start_clean(hotspot_rates, _cache={})
        self.start_clean(best_places, _best=LookupCache())
        self.start_clean(migration, _cache={}, _block_totals=None)
        spots, birds = ("L1", "L3"), ("Mallard", "Bald Eagle")
        return {
            "search": local_rates.get_local_rates(*DUVALL, 20, DAY),
            "quiet place": local_rates.get_area_rates(*DUVALL, 20, DAY),
            "year": local_rates.get_local_year(*DUVALL, 20, birds),
            "squares": local_rates.get_local_squares(*DUVALL, birds, self.wk),
            "country": local_rates.get_national_shares(),
            "best places": best_places.rank_hotspots(birds),
            "hotspots": hotspot_rates.get_hotspot_rates(birds, self.wk),
            "birds at hotspots": hotspot_rates.get_rates_at(spots, birds, self.wk),
            "groups at hotspots": hotspot_rates.get_group_counts(spots, {bird: ("all", bird) for bird in birds}, self.wk),
            "migration": migration.get_migration(birds, year=2026),
        }

    def names(self):
        return {file.name for file in self.data_dir.iterdir()}

    def test_the_copies_answer_as_the_files_do_and_are_enough_on_their_own(self):
        before = self.answers()
        for asked, answer in before.items():
            self.assertTrue(answer, asked)
        self.sort()
        self.assertLessEqual(COPIES, self.names())
        for name in sort_data.SORTED:
            (self.data_dir / name).unlink()
        self.assertEqual(self.answers(), before)

    def test_each_copy_is_in_the_order_its_pages_look_for(self):
        self.assertIn("rates20_birds.parquet: 0 MB", self.sort())
        for name, order in (("rates20_birds", "species, cx, cy, wk"), ("rates20_places", "cx, cy, wk, species"),
                            ("rates_hs_birds", 'species, "LOCALITY ID", wk'), ("rates_hs_places", '"LOCALITY ID", species, wk')):
            with duckdb.connect() as con:
                rows = con.execute(f"SELECT {order} FROM read_parquet(?)", [str(self.data_dir / f"{name}.parquet")]).fetchall()
            self.assertEqual(rows, sorted(rows), name)

    def test_new_data_is_read_itself_until_it_is_sorted_too(self):
        def read(by):
            return Path(local_rates.data_file("rates20.parquet", by)).name
        self.assertEqual((read("birds"), read("places")), ("rates20.parquet", "rates20.parquet"))
        self.sort()
        self.assertEqual((read("birds"), read("places")), ("rates20_birds.parquet", "rates20_places.parquet"))
        later = (self.data_dir / "rates20_places.parquet").stat().st_mtime + 60
        os.utime(self.data_dir / "rates20.parquet", (later, later))
        self.assertEqual((read("birds"), read("places")), ("rates20.parquet", "rates20.parquet"))

    def test_a_copy_that_lost_rows_is_not_kept(self):
        before = self.names()
        with mock.patch.object(sort_data, "_rows", side_effect=[(1, 1), (2, 2)]), self.assertRaisesMessage(CommandError, "other rows"):
            self.sort()
        self.assertEqual(self.names(), before)

    def test_says_when_there_is_nothing_to_sort(self):
        for name in sort_data.SORTED:
            (self.data_dir / name).unlink()
        with self.assertRaisesMessage(CommandError, "rates20.parquet"):
            self.sort()
