"""The ceiling on what LeBird sends in a month, for a host that charges by the amount."""
from datetime import UTC, datetime
from unittest import mock

from django.conf import settings
from django.core.exceptions import MiddlewareNotUsed
from django.db import OperationalError
from django.http import HttpResponse
from django.test import Client, RequestFactory, SimpleTestCase, override_settings

from core.allowance import MonthlyCeiling, back_on, model_can_go
from core.limits import store

MB = 10 ** 6


@override_settings(LEBIRD_MONTHLY_GB=1, TRUSTED_PROXY_HOPS=1)
class CeilingTests(SimpleTestCase):
    size, status, people = 0, 200, 0

    def setUp(self):
        store.clear()
        self.addCleanup(store.clear)
        self.now = datetime(2026, 12, 30, 9, 40, tzinfo=UTC).timestamp()
        patcher = mock.patch("core.limits.time.time", side_effect=lambda: self.now)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.worker = self.new_worker()

    def new_worker(self):
        return MonthlyCeiling(self.page)

    def page(self, request):
        return HttpResponse(status=self.status, headers={"Content-Length": str(self.size)})

    def send(self, megabytes, address="203.0.113.7", worker=None, method="get", status=200, **headers):
        self.size, self.status = int(megabytes * MB), status
        headers = {"x_forwarded_for": address, "accept": "text/html", **headers}
        return (worker or self.worker)(getattr(RequestFactory(), method)("/", headers=headers))

    def send_from_many(self, megabytes, worker=None):
        """In 20 MB steps, each from someone else, so nobody has more than their share."""
        for _ in range(megabytes // 20):
            self.people += 1
            self.assertEqual(self.send(20, f"198.51.100.{self.people}", worker).status_code, 200)

    def told(self, megabytes, worker=None):
        with self.assertLogs("core.allowance", "ERROR") as log:
            self.send_from_many(megabytes, worker)
        return [record.getMessage() for record in log.records]

    def test_there_is_none_unless_its_set(self):
        self.assertEqual(settings.MIDDLEWARE[1], "core.allowance.MonthlyCeiling")   # right after the health check
        with self.settings(LEBIRD_MONTHLY_GB=0):
            self.assertRaises(MiddlewareNotUsed, self.new_worker)
            store.set("sent:2026-12", 10 ** 12)
            self.assertTrue(model_can_go())

    def test_everything_stops_at_the_ceiling_until_next_month(self):
        self.assertIn("off until January 1", self.told(1000)[-1])
        answer = self.send(0.1)
        self.assertContains(answer, "It's back on January 1.", status_code=503)
        self.assertEqual((answer["Cache-Control"], answer["Retry-After"]), ("no-store", "86400"))
        self.assertEqual(self.send(0.1, accept="*/*").content, b"")   # a script gets next to nothing
        self.now += 2 * 86400
        self.assertEqual(self.send(0.1).status_code, 200)

    def test_resting_isnt_an_error_to_email_about(self):
        store.set("sent:2026-12", 10 ** 9)
        with self.assertNoLogs("django.request"):
            answer = Client().get("/", headers={"accept": "text/html"})
            self.assertContains(answer, "LeBird is resting", status_code=503)
        self.assertNotContains(answer, "<a", status_code=503)   # there's nowhere to go meanwhile

    def test_workers_share_one_count(self):
        other = self.new_worker()
        self.told(500)
        self.told(480, other)
        self.assertEqual(self.send(0.1).status_code, 200)
        self.told(20, other)
        self.assertEqual(self.send(0.1, worker=other).status_code, 503)
        self.send(20, "192.0.2.1")   # the first hears of it with its next step
        self.assertEqual(self.send(0.1).status_code, 503)
        self.assertEqual(self.send(0.1, worker=self.new_worker()).status_code, 503)   # and one that's just started, at once

    def test_the_owner_is_told_at_each_mark_once(self):
        half, model_stops, all_gone = self.told(1000)
        self.assertEqual(half, "LeBird has sent half of the 1 GB it may send this month (LEBIRD_MONTHLY_GB).")
        self.assertIn("so Photo ID's model won't go to new browsers until January 1.", model_stops)
        self.assertIn("raise LEBIRD_MONTHLY_GB", all_gone)

    def test_photo_ids_model_stops_first(self):
        self.told(780)
        self.assertTrue(model_can_go())
        self.told(20)
        self.assertFalse(model_can_go())
        self.assertEqual(self.send(0.1).status_code, 200)

    def test_one_visitor_gets_a_share_of_it_an_hour(self):
        self.assertEqual([self.send(20).status_code for _ in range(3)], [200, 200, 429])
        answer = self.send(0.1)
        self.assertContains(answer, "Try again in 20 minutes.", status_code=429)
        self.assertEqual(answer["Retry-After"], "1201")
        self.assertEqual(self.send(0.1, "203.0.113.8").status_code, 200)
        self.now += 1201
        self.assertEqual(self.send(0.1).status_code, 200)

    def test_an_ordinary_visit_leaves_no_address_behind(self):
        with mock.patch.object(store, "add", wraps=store.add) as written:
            for _ in range(19):
                self.send(1)
            written.assert_not_called()
            self.send(1)
        self.assertEqual([call.args[0] for call in written.call_args_list][0], "sent:2026-12")

    def test_what_has_no_body_isnt_counted(self):
        self.send(900, method="head")
        self.send(900, status=304)
        self.send(20)
        self.assertEqual(store.get("sent:2026-12"), 20 * MB)

    def test_a_page_still_opens_when_the_count_cant_be_kept(self):
        with mock.patch.object(store, "incr", side_effect=OperationalError("down")), \
                self.assertLogs("core.allowance", "WARNING"):
            self.assertEqual(self.send(20).status_code, 200)
        with mock.patch.object(store, "get", side_effect=OperationalError("down")):
            self.assertEqual(self.send(1, worker=self.new_worker()).status_code, 200)

    def test_the_hosts_own_requests_arent_a_wrong_proxy_setting(self):
        with self.assertNoLogs("core.limits"):
            self.assertEqual(self.worker(RequestFactory().get("/robots933456.txt")).status_code, 200)

    def test_the_next_month(self):
        self.assertEqual(back_on(), "January 1")
        self.now = datetime(2027, 1, 31, 23, 59, tzinfo=UTC).timestamp()
        self.assertEqual(back_on(), "February 1")
