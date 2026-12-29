"""Saves a copy of the live site's accounts, trips and birds on this computer, away from
the host, in case the host loses them or its account is closed:

    python manage.py save_backup C:/Users/you/LeBirdBackups

It reads the database LEBIRD_LIVE_DATABASE_URL names, and only reads it. That isn't
DATABASE_URL on purpose: this computer's own LeBird must never run on the live one.
Copies older than KEEP_DAYS are deleted, as the privacy page promises.

To put one back into an empty database, with DATABASE_URL naming it:

    python manage.py migrate
    python manage.py loaddata <the file>

scripts/backup.cmd runs this from Windows' Task Scheduler (README, "Backups").
"""
import gzip
import os
import re
from datetime import date, timedelta
from pathlib import Path

import certifi
import dj_database_url
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connections, transaction

KEEP_DAYS = 30
LIVE = "live"
WHAT = ("users", "account.EmailAddress", "socialaccount.SocialAccount", "birds")
NAME = re.compile(r"lebird-(\d{4}-\d{2}-\d{2})\.json\.gz")


class Command(BaseCommand):
    help = "Saves a copy of the live site's accounts, trips and birds in a folder on this computer."

    def add_arguments(self, parser):
        parser.add_argument("folder", type=Path)

    def handle(self, folder, **options):
        url = os.environ.get("LEBIRD_LIVE_DATABASE_URL", "")
        if not url:
            raise CommandError("Set LEBIRD_LIVE_DATABASE_URL to the live site's database address first.")
        live = dj_database_url.parse(url)
        if url.startswith("postgres") and "sslmode=" not in url:
            # Over the internet: encrypted, and only with a server that proves it's the one named
            live["OPTIONS"] = {**live.get("OPTIONS", {}), "sslmode": "verify-full", "sslrootcert": certifi.where()}
        connections.databases[LIVE] = connections.configure_settings({**connections.databases, LIVE: live})[LIVE]
        folder.mkdir(parents=True, exist_ok=True)
        done = folder / f"lebird-{date.today().isoformat()}.json.gz"
        # Under another name until it's whole, so half a copy never replaces a good one
        part = done.with_suffix(".part")
        try:
            people = self.save(part)
        except (DatabaseError, CommandError) as error:   # dumpdata makes its own of the first
            part.unlink(missing_ok=True)
            raise CommandError(f"No copy was saved: {error}") from error
        finally:
            connections[LIVE].close()
            del connections[LIVE], connections.databases[LIVE]
        part.replace(done)
        for old in folder.iterdir():
            match = NAME.fullmatch(old.name)
            if match and date.fromisoformat(match[1]) < date.today() - timedelta(days=KEEP_DAYS):
                old.unlink()
        self.stdout.write(f"Saved {people} accounts to {done} ({done.stat().st_size / 1024:,.0f} KB).")

    def save(self, path: Path) -> int:
        with transaction.atomic(using=LIVE):
            if connections[LIVE].vendor == "postgresql":
                # Everything as it was at one moment, however long it takes, and no changes
                with connections[LIVE].cursor() as cursor:
                    cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            with gzip.open(path, "wt", encoding="utf-8") as file:
                call_command("dumpdata", *WHAT, database=LIVE, natural_foreign=True, stdout=file)
            return get_user_model().objects.using(LIVE).count()
