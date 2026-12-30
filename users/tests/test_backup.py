"""manage.py save_backup: what's in a copy, that it can be put back, and how long copies stay."""
import gzip
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path
from unittest import mock, skipUnless
from urllib.parse import quote

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, connections
from django.test import SimpleTestCase, TransactionTestCase

from .test_accounts import make_user

FILL = """
from datetime import date
from allauth.account.models import EmailAddress
from django.contrib.sessions.models import Session
from django.utils import timezone
from birds import quiz_scores
from users.models import Shoot, Trip, User, UserBird
ann = User.objects.create_user("ann", email="ann@example.com", password="hawk-owl-9")
EmailAddress.objects.create(user=ann, email=ann.email, primary=True, verified=True)
trip = Trip.objects.create(user=ann, place_name="Duvall", date=date(2027, 1, 9))
Shoot.objects.create(trip=trip, place_name="Duvall", lat=47.742, lon=-121.985, radius=5, date=date(2027, 1, 9))
UserBird.objects.create(user=ann, scientific_name="Corvus corax", common_name="Common Raven", found_on=date(2026, 12, 1))
quiz_scores.record("sight", "Corvus corax", "https://example.org/1", "Corvus corax", [])
Session.objects.create(session_key="secret-session", session_data="x", expire_date=timezone.now())
"""


class ManageMixin:
    """Runs manage.py as its owner does, in a process of its own, on databases in a folder of the test's."""

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.copies = self.folder / "copies"

    def manage(self, database, *command, works=True, **env):
        done = subprocess.run([sys.executable, "manage.py", *command], cwd=settings.BASE_DIR,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", timeout=60,
                              env={**os.environ, "DATABASE_URL": f"sqlite:///{(self.folder / database).as_posix()}", **env})
        self.assertEqual(done.returncode == 0, works, done.stderr[-2000:])
        return done.stdout if works else done.stderr


class BackupTests(ManageMixin, SimpleTestCase):
    def rows(self, database, query):
        connection = sqlite3.connect(self.folder / database)
        self.addCleanup(connection.close)
        return connection.execute(query).fetchall()

    def test_a_copy_puts_everything_back_in_an_empty_database(self):
        self.manage("live.sqlite3", "migrate", "-v0")
        self.manage("live.sqlite3", "shell", "-v0", "-c", FILL)
        live = f"sqlite:///{(self.folder / 'live.sqlite3').as_posix()}"
        said = self.manage("mine.sqlite3", "save_backup", str(self.copies), LEBIRD_LIVE_DATABASE_URL=live)
        self.assertIn("Saved 1 accounts", said)
        copy, = self.copies.iterdir()
        self.assertEqual(copy.name, f"lebird-{date.today().isoformat()}.json.gz")
        kinds = {row["model"] for row in json.loads(gzip.decompress(copy.read_bytes()))}
        self.assertEqual(kinds, {"users.user", "users.trip", "users.shoot", "users.userbird", "account.emailaddress", "birds.quizclue"})

        self.manage("new.sqlite3", "migrate", "-v0")
        self.manage("new.sqlite3", "loaddata", str(copy))
        for query in ("select email, password from users_user", "select email, verified from account_emailaddress",
                      "select place_name, date from users_trip", "select lat, lon, trip_id from users_shoot",
                      "select scientific_name, found_on, user_id from users_userbird", "select asked, right from birds_quizclue"):
            self.assertTrue(self.rows("new.sqlite3", query))
            self.assertEqual(self.rows("new.sqlite3", query), self.rows("live.sqlite3", query), query)

    def test_a_copy_that_fails_leaves_the_last_good_one(self):
        self.copies.mkdir()
        good = self.copies / f"lebird-{date.today().isoformat()}.json.gz"
        good.write_bytes(b"good")
        empty = f"sqlite:///{(self.folder / 'empty.sqlite3').as_posix()}"   # no tables in it
        said = self.manage("mine.sqlite3", "save_backup", str(self.copies), works=False, LEBIRD_LIVE_DATABASE_URL=empty)
        self.assertIn("No copy was saved", said)
        self.assertEqual([(p.name, p.read_bytes()) for p in self.copies.iterdir()], [(good.name, b"good")])

    def test_needs_to_be_told_which_database_is_live(self):
        with mock.patch.dict(os.environ, {"LEBIRD_LIVE_DATABASE_URL": ""}), self.assertRaisesMessage(CommandError, "LEBIRD_LIVE_DATABASE_URL"):
            call_command("save_backup", str(self.copies))
        self.assertFalse(self.copies.exists())

    def test_only_talks_to_a_server_that_proves_it_is_the_one_named(self):
        asked = []
        def options(self, path):
            asked.append(connections["live"].settings_dict["OPTIONS"])
            raise CommandError("enough")
        with mock.patch("users.management.commands.save_backup.Command.save", options):
            for ending in ("", "?sslmode=disable"):
                with mock.patch.dict(os.environ, {"LEBIRD_LIVE_DATABASE_URL": f"postgres://a:b@db.example.com/lebird{ending}"}), \
                        self.assertRaises(CommandError):
                    call_command("save_backup", str(self.copies))
        self.assertEqual(asked[0]["sslmode"], "verify-full")
        self.assertTrue(Path(asked[0]["sslrootcert"]).is_file())
        self.assertEqual(asked[1], {"sslmode": "disable"})   # the address's own word counts

    def test_copies_past_a_month_are_deleted_and_nothing_else(self):
        self.copies.mkdir()
        def name(days):
            return f"lebird-{(date.today() - timedelta(days=days)).isoformat()}.json.gz"
        for file in (name(31), name(30), name(1), "notes.txt"):
            (self.copies / file).write_text("x")
        live = f"sqlite:///{(self.folder / 'live.sqlite3').as_posix()}"
        with mock.patch.dict(os.environ, {"LEBIRD_LIVE_DATABASE_URL": live}), \
                mock.patch("users.management.commands.save_backup.Command.save",
                           lambda self, path: path.write_bytes(b"x") and 3):
            call_command("save_backup", str(self.copies), stdout=open(os.devnull, "w"))
        self.assertEqual({p.name for p in self.copies.iterdir()}, {name(30), name(1), name(0), "notes.txt"})


@skipUnless(connection.vendor == "postgresql", "CI's Production build job runs the account tests on Postgres")
class PostgresBackupTests(ManageMixin, TransactionTestCase):   # its rows are really saved, for the other process to see
    def test_a_copy_of_a_postgres_database(self):
        user = make_user()
        db = connection.settings_dict
        live = f"postgres://{quote(db['USER'])}:{quote(db['PASSWORD'])}@{db['HOST']}:{db['PORT']}/{db['NAME']}?sslmode=disable"
        self.assertIn("Saved 1 accounts", self.manage("mine.sqlite3", "save_backup", str(self.copies), LEBIRD_LIVE_DATABASE_URL=live))
        copy, = self.copies.iterdir()
        rows = json.loads(gzip.decompress(copy.read_bytes()))
        self.assertIn(user.email, [row["fields"]["email"] for row in rows if row["model"] == "users.user"])
