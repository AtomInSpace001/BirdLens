"""Development's static addresses carry each file's change time (core/storage.py)."""
import os

from django.contrib.staticfiles import finders
from django.test import SimpleTestCase

from core.storage import FreshStaticFilesStorage


class FreshStaticFilesTests(SimpleTestCase):
    def test_a_file_s_address_carries_its_change_time(self):
        changed = int(os.path.getmtime(finders.find("css/birdlens.css")))
        self.assertEqual(FreshStaticFilesStorage().url("css/birdlens.css"), "/static/css/birdlens.css?v=%d" % changed)

    def test_a_missing_file_keeps_its_plain_address(self):
        self.assertEqual(FreshStaticFilesStorage().url("css/no-such-file.css"), "/static/css/no-such-file.css")

    def test_development_uses_it_and_production_its_hashed_names(self):
        settings = open(os.path.join(os.path.dirname(__file__), "..", "..", "config", "settings.py"), encoding="utf-8").read()
        self.assertIn('"BACKEND": "core.storage.FreshStaticFilesStorage"', settings)
        self.assertIn('"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"', settings)
