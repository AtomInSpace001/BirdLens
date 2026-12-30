"""Emails to the owner when something breaks: what sets one off, and what's kept out of it."""
import logging
from unittest import mock

from django.core import mail
from django.core.cache import caches
from django.db import DatabaseError
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import resolve

from core import alerts


class Now:
    """Stands in for threading.Thread, to send while the test waits."""
    def __init__(self, target, args, name):
        self.start = lambda: target(*args)


@override_settings(ALERT_EMAIL="owner@example.com")
class AlertTests(SimpleTestCase):
    def setUp(self):
        caches["limits"].clear()
        self.addCleanup(caches["limits"].clear)
        for patch in (mock.patch.object(alerts.threading, "Thread", Now), mock.patch.object(alerts, "connections")):
            patch.start()
            self.addCleanup(patch.stop)
        self.handler = alerts.EmailAlerts()
        self.logger = logging.Logger("lebird.test")
        self.logger.addHandler(self.handler)

    def break_page(self, path, message="went wrong", logger="django.request"):
        request = RequestFactory().get(path)
        request.resolver_match = resolve(request.path)
        try:
            raise ValueError(message)
        except ValueError as error:
            record = logging.LogRecord(logger, logging.ERROR, __file__, 1, "Internal Server Error: %s", (request.path,),
                                       (ValueError, error, error.__traceback__))
        record.request = request
        self.handler.handle(record)

    def test_a_broken_page_is_emailed_with_where_it_broke(self):
        self.break_page("/results/?lat=47.742&lon=-121.985&display_name=Duvall")
        sent, = mail.outbox
        self.assertEqual((sent.to, sent.subject), (["owner@example.com"], "LeBird: ValueError: Internal Server Error: /results/"))
        self.assertIn("in break_page", sent.body)
        self.assertIn("ValueError: went wrong", sent.body)

    def test_nothing_says_who_or_what_they_looked_for(self):
        self.break_page("/species/Dryobates%20pubescens/?lat=47.742",
                        "ann.lee@example.com asked https://api.example.org/find?q=12+Oak+Street&key=abc failed")
        self.break_page("/accounts/confirm-email/a-secret-token/")
        text = "".join(m.subject + m.body for m in mail.outbox)
        self.assertEqual(len(mail.outbox), 2)
        for private in ("pubescens", "47.742", "ann.lee", "Oak", "abc", "a-secret-token"):
            self.assertNotIn(private, text)
        self.assertIn("https://api.example.org/find?…", text)

    def test_the_same_problem_once_an_hour(self):
        for minutes in (60, 120):
            self.logger.error("%s answered %s, so LeBird won't ask it again for %s minutes.", "api.example.org", 403, minutes)
        self.assertEqual(len(mail.outbox), 1)
        self.logger.error("%s answered %s, so LeBird won't ask it again for %s minutes.", "tiles.example.org", 403, 60)
        self.assertEqual(len(mail.outbox), 2)
        # Another worker, which hasn't sent it itself
        other = logging.Logger("lebird.other")
        other.addHandler(alerts.EmailAlerts())
        other.error("%s answered %s, so LeBird won't ask it again for %s minutes.", "api.example.org", 403, 60)
        self.assertEqual(len(mail.outbox), 2)

    def test_only_so_many_a_day(self):
        for letter in range(alerts.MOST_A_DAY + 5):
            self.logger.error("Broken %s", "x" * letter)
        self.assertEqual(len(mail.outbox), alerts.MOST_A_DAY)

    def test_still_sent_when_the_database_is_what_broke(self):
        with mock.patch("core.limits.count", side_effect=DatabaseError("down")):
            self.logger.error("The database is down")
            self.logger.error("The database is down")
        self.assertEqual(len(mail.outbox), 1)

    def test_email_being_down_breaks_nothing(self):
        with mock.patch.object(alerts, "send_mail", side_effect=OSError("no route")), \
                self.assertLogs("core.alerts", "WARNING"):
            self.logger.error("Broken")

    def test_warnings_and_what_django_turned_away_arent_emailed(self):
        self.logger.warning("Slow")
        self.break_page("/", logger="django.security.DisallowedHost")
        with override_settings(ALERT_EMAIL=""):
            self.logger.error("Broken")
        self.assertEqual(mail.outbox, [])
