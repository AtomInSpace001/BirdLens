"""Writes sorted copies of the data folder's two big eBird files, so pages answer quickly:

    python manage.py sort_data

The pipeline sorts rates20.parquet and rates_hs.parquet by week alone, so finding one bird
meant reading 300 MB, several times a page. Each copy is sorted for a kind of question, by
bird (rates20_birds.parquet) or by place (rates20_places.parquet), and leaves out the
columns denom20 and denom_hs repeat. A page finds its rows in them in a few MB, and the four
together take a quarter of the space, so a host needs only the copies.

It also works out the migration paths, which would keep the first visitor to Birds waiting.
Run it again whenever one of those files changes. Until then, LeBird reads the file itself.
"""
import os
import tempfile
from pathlib import Path

import duckdb
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from sightings.services import migration

# {the file: {what a copy is sorted by: its columns, in that order}}
SORTED = {
    "rates20.parquet": {"birds": "species, cx, cy, wk", "places": "cx, cy, wk, species"},
    "rates_hs.parquet": {"birds": 'species, "LOCALITY ID", wk', "places": '"LOCALITY ID", species, wk'},
}
MEMORY = "4GB"   # past this DuckDB sorts on disk


class Command(BaseCommand):
    help = "Writes sorted copies of the two big eBird files in the data folder, so pages answer quickly."

    def handle(self, **options):
        folder = Path(settings.BIRDLENS_DATA_DIR)
        files = [folder / name for name in SORTED if (folder / name).is_file()]
        if not files:
            raise CommandError(f"Neither {' nor '.join(SORTED)} is in {folder}.")
        for file in files:
            for by, columns in SORTED[file.name].items():
                copy = sort_into(file, file.with_stem(f"{file.stem}_{by}"), columns)
                self.stdout.write(f"{copy.name}: {copy.stat().st_size / 1e6:,.0f} MB")
        if migration.get_all_paths():
            self.stdout.write("Worked out every bird's migration.")


def sort_into(file: Path, copy: Path, columns: str) -> Path:
    # Made in a folder of its own and moved in when it's whole, so no page reads half a file
    with tempfile.TemporaryDirectory(dir=file.parent, prefix=".sorting-") as work, duckdb.connect() as con:
        con.execute(f"SET temp_directory = '{_sql(Path(work))}'")
        con.execute(f"SET memory_limit = '{MEMORY}'")
        part = Path(work) / copy.name
        con.execute(f"""COPY (SELECT {columns}, detections FROM read_parquet('{_sql(file)}') ORDER BY {columns})
                        TO '{_sql(part)}' (FORMAT parquet, COMPRESSION zstd)""")
        if _rows(con, part, columns) != _rows(con, file, columns):
            raise CommandError(f"{copy.name} came out with other rows than {file.name}, so it wasn't kept.")
        os.replace(part, copy)
    return copy


def _rows(con, file: Path, columns: str) -> tuple:
    """How many rows a file has, and a sum over them all that any other row would change."""
    return con.execute(f"SELECT count(*), sum(hash({columns}, detections)) FROM read_parquet('{_sql(file)}')").fetchone()


def _sql(path: Path) -> str:
    return path.as_posix().replace("'", "''")
