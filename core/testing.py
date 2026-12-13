"""Helpers shared by the tests of several apps."""
import tempfile
from pathlib import Path
from unittest import mock

import duckdb
from django.test import override_settings


def fake_response(payload=None, error=None, status=200, headers=None):
    """Stands in for a requests response: its JSON, or the error its status raises."""
    response = mock.Mock(status_code=status, headers=headers or {}, text="")
    response.json.return_value = payload
    response.raise_for_status.side_effect = error
    return response


def write_parquet(path, columns: str, rows) -> None:
    """A parquet file with these columns (as in SQL's CREATE TABLE) and rows."""
    with duckdb.connect() as con:
        con.execute(f"CREATE TABLE t ({columns})")
        if rows:
            con.executemany(f"INSERT INTO t VALUES ({', '.join('?' * len(rows[0]))})", rows)
        con.execute(f"COPY t TO '{Path(path).as_posix()}' (FORMAT parquet)")


class DataFolderMixin:
    """Gives each test its own empty folder for the local eBird data, self.data_dir."""

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data_dir = Path(folder.name)
        settings = override_settings(BIRDLENS_DATA_DIR=folder.name)
        settings.enable()
        self.addCleanup(settings.disable)

    def start_clean(self, module, **values):
        """Set what a module remembers between calls, for this test only."""
        for name, value in values.items():
            patcher = mock.patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
