"""What a deployment relies on: the health check and the deploy checks."""
import os
import runpy
import tempfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.checks import run_checks
from django.db import OperationalError
from django.test import TestCase, override_settings

from users.checks import CONSOLE_EMAIL, data_can_be_read


class HealthCheckTests(TestCase):
    def test_answers_ok_and_is_never_cached(self):
        response = self.client.get("/healthz/")
        self.assertEqual((response.status_code, response.content), (200, b"ok\n"))
        self.assertEqual(response["Cache-Control"], "no-store")

    @override_settings(ALLOWED_HOSTS=["birdlens.example.com"], SECURE_SSL_REDIRECT=True)
    def test_answers_a_platform_probe_over_http_with_any_host(self):
        response = self.client.get("/healthz/", HTTP_HOST="10.0.0.7:8000")
        self.assertEqual(response.status_code, 200)
        # The rest of the site still redirects and checks the host
        self.assertEqual(self.client.get("/", HTTP_HOST="birdlens.example.com").status_code, 301)
        with self.assertLogs("django.security.DisallowedHost", "ERROR"):
            self.assertEqual(self.client.get("/", HTTP_HOST="10.0.0.7:8000").status_code, 400)

    def test_says_so_when_the_database_is_down(self):
        with mock.patch("core.health.connection.ensure_connection", side_effect=OperationalError("down")):
            response = self.client.get("/healthz/")
        self.assertEqual(response.status_code, 503)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend",
                   CONTACT_EMAIL="hello@example.com", ALERT_EMAIL="owner@example.com")
class DeployCheckTests(TestCase):
    def warnings(self):
        return [m.id for m in run_checks(include_deployment_checks=True) if m.id.startswith("users.W")]

    @override_settings(EMAIL_BACKEND=CONSOLE_EMAIL)
    def test_warns_when_emails_would_only_reach_the_log(self):
        self.assertEqual(self.warnings(), ["users.W001"])

    def test_quiet_when_emails_are_sent(self):
        self.assertEqual(self.warnings(), [])

    @override_settings(CONTACT_EMAIL="")
    def test_warns_when_questions_about_privacy_would_be_public(self):
        self.assertEqual(self.warnings(), ["users.W002"])

    @override_settings(ALERT_EMAIL="")
    def test_warns_when_nobody_would_hear_of_errors(self):
        self.assertEqual(self.warnings(), ["users.W003"])

    def test_says_which_data_cannot_be_read(self):
        with tempfile.TemporaryDirectory() as folder, \
                override_settings(BIRDLENS_DATA_DIR=folder, SOUNDS_DIR=f"{folder}/sounds", PHOTO_ID_DIR=f"{folder}/photo_id"):
            said, = data_can_be_read(None)
            for name in ("rates20.parquet", "rates_hs.parquet", "sounds.json", "manifest.json"):
                self.assertIn(name, said.msg)
            self.assertFalse(said.is_serious())   # it runs without them, so nothing fails on this
            for name in ("rates20_birds.parquet", "rates_hs.parquet", "sounds/sounds.json", "photo_id/manifest.json"):
                file = Path(folder) / name
                file.parent.mkdir(exist_ok=True)
                file.write_text("x")
            self.assertEqual(data_can_be_read(None), [])


class SettingsTests(TestCase):
    def settings_with(self, **env):
        with mock.patch.dict(os.environ, {"DJANGO_SECRET_KEY": "for-this-test", **env}):
            return runpy.run_path(str(settings.BASE_DIR / "config" / "settings.py"))

    def allowed_hosts(self, **env):
        return self.settings_with(**env)["ALLOWED_HOSTS"]

    def test_a_deployed_sqlite_database_takes_several_visitors_at_once(self):
        deployed = self.settings_with(DJANGO_DEBUG="0", DATABASE_URL="sqlite:////data/db.sqlite3")["DATABASES"]["default"]
        self.assertIn("journal_mode=WAL", deployed["OPTIONS"]["init_command"])
        self.assertEqual(deployed["OPTIONS"]["transaction_mode"], "IMMEDIATE")
        postgres = self.settings_with(DJANGO_DEBUG="0", DATABASE_URL="postgres://a:b@db/lebird")["DATABASES"]["default"]
        self.assertNotIn("init_command", postgres.get("OPTIONS", {}))

    def test_this_computer_always_works_in_debug_mode(self):
        local = [".localhost", "127.0.0.1", "[::1]"]
        self.assertEqual(self.allowed_hosts(DJANGO_DEBUG="1", DJANGO_ALLOWED_HOSTS=""), local)
        self.assertEqual(self.allowed_hosts(DJANGO_DEBUG="1", DJANGO_ALLOWED_HOSTS="192.168.137.1"),
                         ["192.168.137.1", *local])

    def test_a_deployed_site_answers_only_to_its_own_names(self):
        self.assertEqual(self.allowed_hosts(DJANGO_DEBUG="0", DJANGO_ALLOWED_HOSTS="birdlens.example.com"),
                         ["birdlens.example.com"])
        self.assertEqual(self.allowed_hosts(DJANGO_DEBUG="0", DJANGO_ALLOWED_HOSTS=""), [])

    def test_a_google_email_never_signs_into_an_existing_account_by_itself(self):
        self.assertFalse(settings.SOCIALACCOUNT_EMAIL_AUTHENTICATION)

    def test_health_check_comes_before_the_security_middleware(self):
        self.assertEqual(settings.MIDDLEWARE[0], "core.health.HealthCheckMiddleware")

    def test_a_deployed_sites_static_files_count_towards_the_months_ceiling(self):
        deployed = self.settings_with(DJANGO_DEBUG="0", DATABASE_URL="sqlite:////data/db.sqlite3")["MIDDLEWARE"]
        self.assertLess(deployed.index("core.allowance.MonthlyCeiling"), deployed.index("whitenoise.middleware.WhiteNoiseMiddleware"))
