"""Asking outside services: LeBird names itself, keeps under each service's
limit, and leaves one alone once it refuses. Going over these is what gets an
app banned, as OpenStreetMap's Overpass did to LeBird in December 2026."""
import re
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from unittest import mock

import requests
from django.conf import settings
from django.test import SimpleTestCase

from core import lookups
from core.limits import store
from core.lookups import DAY, HEADERS, LookupCache, ServiceBusy, ask, get_json
from core.testing import fake_response

URL = "https://birds.example.org/api"


class AskTestCase(SimpleTestCase):
    def setUp(self):
        store.clear()
        self.addCleanup(store.clear)
        patcher = mock.patch("core.lookups.requests.get", return_value=fake_response({"ok": True}))
        self.get = patcher.start()
        self.addCleanup(patcher.stop)
        self.now = 1_800_000_000.0   # the start of a minute
        patcher = mock.patch("core.lookups.time.time", side_effect=lambda: self.now)
        patcher.start()
        self.addCleanup(patcher.stop)

    def refuse(self, status, **headers):
        self.get.return_value = fake_response(error=requests.HTTPError(str(status)), status=status, headers=headers)

    def ask_refused(self, status, **headers):
        self.refuse(status, **headers)
        with self.assertLogs("core.lookups", "ERROR") as logs, self.assertRaises(requests.HTTPError):
            ask(URL)
        self.get.reset_mock()
        return logs.output[0]

    def assertLeftAlone(self, minutes):
        """Not asked again until that many minutes have passed."""
        self.get.return_value = fake_response({"ok": True})
        start = self.now
        self.now = start + minutes * 60 - 1
        with self.assertRaises(ServiceBusy):
            ask(URL)
        self.get.assert_not_called()
        self.now = start + minutes * 60 + 1
        self.assertEqual(get_json(URL), {"ok": True})


class NamingTests(AskTestCase):
    def test_every_request_says_who_is_asking(self):
        ask(URL, {"q": "owl"}, headers={"X-Key": "abc"})
        self.assertEqual(self.get.call_args.args, (URL,))
        self.assertEqual(self.get.call_args.kwargs["headers"], {**HEADERS, "X-Key": "abc"})
        self.assertEqual(self.get.call_args.kwargs["params"], {"q": "owl"})
        self.assertIn("+https://github.com/", HEADERS["User-Agent"])
        self.assertNotIn("@", HEADERS["User-Agent"])   # a page, never a person's email

    def test_nothing_asks_a_service_any_other_way(self):
        # A request that skips ask() carries Python's stock name, has no limit
        # and goes on through refusals: how the Overpass ban came about
        direct = re.compile(r"\brequests\.(get|post|put|patch|delete|head|request|Session)\b|\burlopen\b|\bhttpx\b")
        found = []
        for app in ("birds", "core", "locations", "photo_id", "sightings", "users"):
            for path in (Path(settings.BASE_DIR) / app).rglob("*.py"):
                if "tests" in path.parts or path.name in ("testing.py", "lookups.py"):
                    continue
                for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                    if direct.search(line):
                        found.append(f"{path.name}:{number}: {line.strip()}")
        self.assertEqual(found, [], "use core.lookups.ask or get_json")


class RefusalTests(AskTestCase):
    def test_a_refusal_stops_the_asking_for_an_hour(self):
        said = self.ask_refused(403)
        self.assertIn("birds.example.org answered 403", said)
        self.assertLeftAlone(minutes=60)

    def test_each_refusal_after_that_doubles_the_wait_up_to_a_day(self):
        waits = []
        for _ in range(7):
            self.ask_refused(406)
            until = store.get("left-alone:birds.example.org")["until"]
            waits.append((until - self.now) / 3600)
            self.now = until + 1
        self.assertEqual(waits, [1, 2, 4, 8, 16, 24, 24])

    def test_too_many_requests_waits_as_long_as_it_says(self):
        self.ask_refused(429, **{"Retry-After": "300"})
        self.assertLeftAlone(minutes=5)

    def test_too_many_requests_without_a_time_waits_ten_minutes(self):
        self.ask_refused(429)
        self.assertLeftAlone(minutes=10)

    def test_the_wait_can_be_a_date(self):
        self.assertEqual(lookups._retry_after("120"), 120)
        soon = format_datetime(datetime.now(UTC) + timedelta(minutes=20), usegmt=True)
        self.assertAlmostEqual(lookups._retry_after(soon), 20 * 60, delta=5)
        self.assertEqual(lookups._retry_after("soon"), lookups.BUSY_PAUSE)

    def test_no_wait_is_longer_than_a_day(self):
        self.ask_refused(429, **{"Retry-After": str(30 * DAY)})
        self.assertLeftAlone(minutes=24 * 60)

    def test_an_ordinary_error_is_not_a_refusal(self):
        for status in (404, 500, 502, 503):
            self.refuse(status)
            with self.assertRaises(requests.HTTPError):
                ask(URL)
        self.assertEqual(self.get.call_count, 4)

    def test_one_services_refusal_leaves_the_others_alone(self):
        self.ask_refused(403)
        self.get.return_value = fake_response({"ok": True})
        self.assertEqual(get_json("https://elsewhere.example.org/api"), {"ok": True})


class PacingTests(AskTestCase):
    def test_a_services_limit_is_for_every_visitor_together(self):
        with mock.patch.object(lookups, "MOST", {"birds.example.org": ((60, 3),)}):
            for _ in range(3):
                ask(URL)
            with self.assertLogs("core.lookups", "WARNING") as logs:
                for _ in range(2):
                    with self.assertRaises(ServiceBusy):
                        ask(URL)
            self.assertEqual(len(logs.output), 1)   # said once a minute, not each time
            self.assertEqual(self.get.call_count, 3)
            ask("https://elsewhere.example.org/api")
            self.now += 60
            ask(URL)
        self.assertEqual(self.get.call_count, 5)

    def test_a_daily_limit_holds_after_the_minute_has_passed(self):
        with mock.patch.object(lookups, "MOST", {"birds.example.org": ((60, 2), (DAY, 3))}):
            for _ in range(3):
                ask(URL)
                self.now += 3600
            with self.assertLogs("core.lookups", "WARNING") as logs, self.assertRaises(ServiceBusy):
                ask(URL)
            self.assertIn("3 requests a day", logs.output[0])
            self.now += DAY
            ask(URL)
        self.assertEqual(self.get.call_count, 4)

    def test_spaced_requests_wait_their_turn(self):
        slept = []

        def sleep(seconds):
            slept.append(seconds)
            store.delete("turn:birds.example.org")   # the gap has passed

        with (mock.patch.object(lookups, "SECONDS_APART", {"birds.example.org": 1}),
              mock.patch("core.lookups.time.sleep", side_effect=sleep)):
            ask(URL)
            self.assertEqual(slept, [])
            ask(URL)
        self.assertEqual(len(slept), 1)
        self.assertEqual(self.get.call_count, 2)

    def test_a_long_queue_gives_up_instead_of_holding_the_page(self):
        with (mock.patch.object(lookups, "SECONDS_APART", {"birds.example.org": 60}),
              mock.patch.object(lookups, "MAX_WAIT", 0), mock.patch("core.lookups.time.sleep")):
            ask(URL)
            with self.assertRaises(ServiceBusy):
                ask(URL)
        self.assertEqual(self.get.call_count, 1)

    def test_the_limits_stay_under_what_the_services_ask(self):
        # The test runner turns pacing off, so read the real numbers from the file
        source = Path(lookups.__file__).read_text(encoding="utf-8")
        limits = {host: dict(re.findall(r"\((MINUTE|HOUR|DAY), (\d+)\)", rest))
                  for host, rest in re.findall(r'^    "([\w.-]+)": \((\(.+)\),$', source, re.M)}
        inat, weather = limits["api.inaturalist.org"], limits["api.open-meteo.com"]
        self.assertLess(int(inat["MINUTE"]), 60)
        self.assertLess(int(inat["DAY"]), 10_000)
        self.assertLess(int(weather["MINUTE"]), 600)
        self.assertLess(int(weather["HOUR"]), 5_000)
        self.assertLess(int(weather["DAY"]) * 31, 300_000)   # its monthly limit, the tightest
        self.assertIn('SECONDS_APART = {"nominatim.openstreetmap.org": 1}', source)


class LookupCacheTests(SimpleTestCase):
    def test_being_held_back_isnt_remembered_as_a_failure(self):
        answers = LookupCache()
        self.assertIsNone(answers.lookup("owl", mock.Mock(side_effect=ServiceBusy("at the limit"))))
        self.assertEqual(answers.lookup("owl", lambda: "hoot"), "hoot")

    def test_a_failure_is_logged_without_the_addresss_key(self):
        def fail():
            raise requests.HTTPError("500 for url: https://birds.example.org/api?key=SECRET&q=owl")
        with self.assertLogs("core.lookups", "WARNING") as logs:
            self.assertIsNone(LookupCache().lookup("owl", fail))
        self.assertIn("birds.example.org/api", logs.output[0])
        self.assertNotIn("SECRET", logs.output[0])
