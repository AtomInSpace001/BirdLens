"""Counting requests: each visitor's share, and the notes about outside services
that a full cache must never drop."""
import json
import runpy
import tempfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.core.cache import caches
from django.core.management import call_command
from django.db import connection
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import get_resolver

from birds.tests.helpers import inline_scripts, run_node
from core import limits, lookups
from core.caches import CountingCache, TidyCache
from core.limits import count, limited, store
from core.testing import fake_response


class LimitsTestCase(TestCase):
    def setUp(self):
        store.clear()
        self.addCleanup(store.clear)
        self.now = 1_800_000_000.0   # the start of an hour
        patcher = mock.patch("core.limits.time.time", side_effect=lambda: self.now)
        patcher.start()
        self.addCleanup(patcher.stop)


class CountTests(LimitsTestCase):
    def test_counts_within_each_minute(self):
        self.assertEqual([count("owl", 60), count("owl", 60, by=3)], [1, 4])
        self.assertEqual(count("wren", 60), 1)
        self.now += 60
        self.assertEqual(count("owl", 60), 1)


class DeployedCacheTests(TestCase):
    def setUp(self):
        call_command("createcachetable", "test_cache", verbosity=0)

    def rows(self, column):
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT {column} FROM test_cache ORDER BY cache_key")
            return [row[0] for row in cursor.fetchall()]

    def test_counts_add_up_and_keep_their_end(self):
        cache = CountingCache("test_cache", {})
        cache.add("owl", 0, 3660)
        ends = self.rows("expires")
        self.assertEqual([cache.incr("owl"), cache.incr("owl", 4), cache.get("owl")], [1, 5, 5])
        self.assertEqual(self.rows("expires"), ends)   # Django's own would end a day's count after five quiet minutes
        with self.assertRaises(ValueError):
            cache.incr("wren")

    def test_what_has_run_out_is_deleted(self):
        # It can hold a visitor's address, and the privacy page says it goes
        for make in (TidyCache, CountingCache):
            with self.subTest(make.__name__):
                cache = make("test_cache", {})
                cache.set("ip203.0.113.7", 12, -5)
                cache.set("wren", 1, 3600)
                self.assertEqual(len(self.rows("cache_key")), 2)   # it only looks every ten minutes
                cache._tidy_at = 0
                cache.add("wren", 2, 3600)
                self.assertEqual(self.rows("cache_key"), [":1:wren"])
                self.assertEqual(cache.get("wren"), 1)
                cache.clear()


class VisitorLimitTests(LimitsTestCase):
    def setUp(self):
        super().setUp()
        self.view = limited(lambda request: HttpResponse("birds"))

    def visit(self, address="203.0.113.7", **headers):
        request = RequestFactory().get("/results/", REMOTE_ADDR=address, headers=headers)
        request.user = AnonymousUser()
        return self.view(request)

    def test_a_visitor_over_the_limit_waits_and_others_dont(self):
        with self.settings(VISITOR_MINUTE_LIMIT=2, VISITOR_HOUR_LIMIT=100):
            self.assertEqual([self.visit().status_code for _ in range(3)], [200, 200, 429])
            self.assertEqual(self.visit("203.0.113.8").status_code, 200)
            self.now += 60
            self.assertEqual(self.visit().status_code, 200)

    def test_the_hourly_limit_holds_for_the_rest_of_the_hour(self):
        with self.settings(VISITOR_MINUTE_LIMIT=100, VISITOR_HOUR_LIMIT=2):
            for _ in range(2):
                self.visit()
            self.now += 600
            answer = self.visit()
            self.assertEqual((answer.status_code, answer["Retry-After"]), (429, "3001"))
            self.now += 3001
            self.assertEqual(self.visit().status_code, 200)

    def test_pages_get_a_page_and_scripts_get_json(self):
        with self.settings(VISITOR_MINUTE_LIMIT=0):
            self.assertIn("a lot of searches", json.loads(self.visit().content)["error"])
            self.assertContains(self.visit(accept="text/html"), "Try again in 1 minute.", status_code=429)

    def test_one_ipv6_home_is_one_visitor(self):
        with self.settings(VISITOR_MINUTE_LIMIT=1, TRUSTED_PROXY_HOPS=1):
            self.assertEqual(self.visit(x_forwarded_for="2001:db8:1:2::a").status_code, 200)
            self.assertEqual(self.visit(x_forwarded_for="2001:db8:1:2:ffff::b").status_code, 429)
            self.assertEqual(self.visit(x_forwarded_for="2001:db8:1:3::a").status_code, 200)


    def test_a_wrong_proxy_setting_is_logged_once(self):
        with self.settings(VISITOR_MINUTE_LIMIT=9, TRUSTED_PROXY_HOPS=2), mock.patch.object(limits, "_warned", False):
            with self.assertLogs("core.limits", "ERROR") as log:
                self.visit(x_forwarded_for="203.0.113.7")
                self.visit(x_forwarded_for="203.0.113.8")
            self.assertEqual(len(log.output), 1)
            self.assertIn("TRUSTED_PROXY_HOPS is 2, but a request came through 1", log.output[0])
        with self.settings(TRUSTED_PROXY_HOPS=2), mock.patch.object(limits, "_warned", False), self.assertNoLogs("core.limits"):
            self.visit(x_forwarded_for="203.0.113.7, 10.0.0.1")


class MessageTests(SimpleTestCase):
    def test_a_page_says_when_the_limit_is_why_something_didnt_load(self):
        # Not "check your connection", or "reload", which would count again
        script = "\n".join(inline_scripts(render_to_string("partials/page_tools.html")))
        said = run_node(self, "var window = {};\n" + script + """
            function say(status, wait) {
                try { window.LeBird.json({ ok: false, status: status, headers: new Map([["Retry-After", wait]]) }); }
                catch (e) { return window.LeBird.why(e, "Reload the page."); }
            }
            console.log(JSON.stringify([say(429, "40"), say(429, "1500"), say(502, null), window.LeBird.why(undefined, "Reload.")]));
        """)
        self.assertEqual(said, ["That's a lot of searches at once. Try again in 1 minute.",
                                "That's a lot of searches at once. Try again in 25 minutes.", "Reload the page.", "Reload."])


class WhichPagesTests(SimpleTestCase):
    # These only read what's in memory or the database, ask outside services at
    # most once for everyone, or have limits of their own
    CHEAP = {
        "birds:home", "birds:bird_index", "birds:migration", "birds:learn", "birds:ear_training", "birds:sight_quiz",
        "birds:news_headlines", "birds:compare_find",
        "birds:learn_article", "birds:guide", "birds:guide_tours", "birds:map", "birds:species_ebird", "locations:suggest",
        "photo_id:identify", "photo_id:find", "photo_id:identify_photo", "photo_id:rank", "photo_id:sort", "photo_id:model_file",
        "birds:sound_file",
    }

    def test_every_page_that_works_hard_is_limited(self):
        for included in get_resolver().url_patterns:
            if getattr(included, "app_name", None) not in {"birds", "locations", "photo_id"}:
                continue
            for pattern in included.url_patterns:
                name = f"{included.app_name}:{pattern.name}"
                with self.subTest(name):
                    self.assertNotEqual(name in self.CHEAP, hasattr(pattern.callback, "is_limited"),
                                        "put @limited on its view, or list it here as cheap")


class FullCacheTests(TestCase):
    def test_a_full_cache_doesnt_forget_that_a_service_refused(self):
        # Forgetting means asking it again, which is how an app gets banned for good
        store.clear()
        self.addCleanup(store.clear)
        self.assertIsNot(caches["default"], caches["limits"])
        with self.assertLogs("core.lookups", "ERROR"):
            lookups._heed("birds.example.org", fake_response(status=403))
        caches["default"].clear()   # the most a full cache could ever drop
        with self.assertRaises(lookups.ServiceBusy):
            lookups._wait_turn("birds.example.org")

    def test_a_deployed_site_keeps_the_counts_in_a_table_of_their_own(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict("os.environ", {
            "DJANGO_DEBUG": "0", "DJANGO_SECRET_KEY": "for-this-test",
            "DATABASE_URL": f"sqlite:///{Path(folder).as_posix()}/db.sqlite3",
        }):
            deployed = runpy.run_path(str(settings.BASE_DIR / "config" / "settings.py"))["CACHES"]
        self.assertNotEqual(deployed["default"]["LOCATION"], deployed["limits"]["LOCATION"])
        self.assertEqual([deployed[name]["BACKEND"] for name in ("default", "limits")],
                         ["core.caches.TidyCache", "core.caches.CountingCache"])

    def test_the_counts_use_that_cache(self):
        self.assertIs(limits.store, caches["limits"])
