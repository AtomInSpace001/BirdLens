"""The deployed site's caches, kept in the database (config/settings.py)."""
import base64
import pickle
import time

from django.core.cache.backends.base import DEFAULT_TIMEOUT
from django.core.cache.backends.db import DatabaseCache
from django.db import DatabaseError, connections, router, transaction
from django.utils import timezone


class TidyCache(DatabaseCache):
    """Django's database cache, which also deletes what has run out. Django's
    own leaves that in the table until the table is full, and some of it holds
    visitors' internet addresses: the counts in core/limits.py, and allauth's
    of sign-in attempts. The privacy page says those are deleted."""
    TIDY_SECONDS = 600
    _tidy_at = 0.0

    def set(self, key, value, timeout=DEFAULT_TIMEOUT, version=None):
        self._tidy()
        super().set(key, value, timeout, version)

    def add(self, key, value, timeout=DEFAULT_TIMEOUT, version=None):
        self._tidy()
        return super().add(key, value, timeout, version)

    def _tidy(self):
        if time.monotonic() < self._tidy_at:
            return
        self._tidy_at = time.monotonic() + self.TIDY_SECONDS
        connection = connections[router.db_for_write(self.cache_model_class)]
        now = connection.ops.adapt_datetimefield_value(timezone.now().replace(microsecond=0))
        try:
            with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
                cursor.execute(f"DELETE FROM {connection.ops.quote_name(self._table)} WHERE expires < %s", [now])
        except DatabaseError:
            pass   # another worker is at it, or the next time will do


class CountingCache(TidyCache):
    """And with an incr() that's right when several requests count at the same
    moment. Django's own reads the number and then writes it, so two at once
    can count as one, and a limit lets too many by; it also makes every entry
    last five minutes from then."""

    def incr(self, key, delta=1, version=None):
        key = self.make_and_validate_key(key, version=version)
        connection = connections[router.db_for_write(self.cache_model_class)]
        table = connection.ops.quote_name(self._table)
        # Others wait here until this one has written: Postgres locks the row, and
        # SQLite the database, as the transaction starts (transaction_mode in settings.py)
        lock = " FOR UPDATE" if connection.features.has_select_for_update else ""
        with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
            cursor.execute(f"SELECT value FROM {table} WHERE cache_key = %s{lock}", [key])
            row = cursor.fetchone()
            if row is None:
                raise ValueError(f"Key '{key}' not found")
            value = pickle.loads(base64.b64decode(row[0].encode())) + delta
            cursor.execute(f"UPDATE {table} SET value = %s WHERE cache_key = %s",
                           [base64.b64encode(pickle.dumps(value, self.pickle_protocol)).decode("latin1"), key])
        return value
