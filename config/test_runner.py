"""Test runner that keeps the suite off the network.

Every external service LeBird uses (eBird, iNaturalist, Open-Meteo,
Nominatim, ArcGIS, Wikipedia) must be mocked in tests. If a test forgets, the request
is blocked instead of reaching a real server, and the run fails with the URL
that slipped through. Mocked services aren't paced: core/tests/test_lookups.py
checks the pacing with its own limits, and core/tests/test_limits.py each visitor's.
CI therefore never needs API keys and never depends on a third party being up.

Tests also never read the developer's local eBird data files or Photo ID
models: the data folders point at an empty directory, so results don't
depend on whether the files happen to be on the machine running the tests.

Static addresses are written plain, as production's are before its hashed
names: core/tests/test_storage.py checks development's change-time addresses.

Passwords are hashed with a fast hasher, which only tests may use: production
keeps Django's slow default, which makes a stolen password hard to guess.
"""
import os
import tempfile
from unittest import mock

import requests
from django.core.cache import cache
from django.test.runner import DiscoverRunner
from django.test.utils import override_settings

from core import lookups

_blocked_calls: list[str] = []


class NetworkBlockedError(RuntimeError):
    pass


def _block_send(session, request, **kwargs):
    _blocked_calls.append(f"{request.method} {request.url}")
    raise NetworkBlockedError(f"Tests must mock external calls; blocked {request.method} {request.url}")


class HermeticTestRunner(DiscoverRunner):
    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)
        _blocked_calls.clear()
        self._network_patch = mock.patch.object(requests.Session, "send", _block_send)
        self._network_patch.start()
        self._pacing_patch = mock.patch.multiple(lookups, MOST={}, SECONDS_APART={})
        self._pacing_patch.start()
        cache.clear()
        self._empty_data_dir = tempfile.TemporaryDirectory()
        self._data_patch = override_settings(
            BIRDLENS_DATA_DIR=self._empty_data_dir.name,
            PHOTO_ID_DIR=os.path.join(self._empty_data_dir.name, "photo_id"),
            SOUNDS_DIR=os.path.join(self._empty_data_dir.name, "sounds"),
            VISITOR_MINUTE_LIMIT=10**9,   # every test is the same visitor
            VISITOR_HOUR_LIMIT=10**9,
            # Production's hasher is slow on purpose; tests only need passwords to match
            PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
            STORAGES={
                "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
            },
        )
        self._data_patch.enable()

    def teardown_test_environment(self, **kwargs):
        self._data_patch.disable()
        self._empty_data_dir.cleanup()
        self._pacing_patch.stop()
        self._network_patch.stop()
        super().teardown_test_environment(**kwargs)

    def suite_result(self, suite, result, **kwargs):
        failures = super().suite_result(suite, result, **kwargs)
        # Much of the app catches network errors and degrades quietly, so a
        # blocked call may not fail its own test. Fail the run instead.
        if _blocked_calls:
            print("\nBlocked real network calls (mock these in the tests that made them):")
            for call in sorted(set(_blocked_calls)):
                print(f"  {call}")
            failures += len(_blocked_calls)
        return failures
