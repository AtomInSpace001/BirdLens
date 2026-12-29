"""A trip's page: its plan, its days, the birds found on it, and the copy the
browser keeps for when there's no signal."""
import json
import re
from datetime import date, timedelta
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qsl

from django.contrib.staticfiles import finders
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from birds.tests.helpers import assert_inline_scripts_parse, run_node
from users.models import Shoot, Trip, UserBird
from users.tests.test_accounts import make_user

EAGLE, WILLET, KNOT = "Haliaeetus leucocephalus", "Tringa semipalmata", "Calidris canutus"


def bird(sci, common, **more):
    return {"sci": sci, "common": common, "photo_url": "", "photo_credit": "", "place": None, "share": "40%",
            "time": "Midday", "special": "20 times the US average", "seen": "", "unusual": False, **more}


def plan(**more):
    place = {"loc_id": "L1", "name": "Marsh Road", "where": "2 miles north", "checklists": 1234, "share": "40%",
             "lat": 38.95, "lon": -74.96,
             "ebird_url": "https://ebird.org/hotspot/L1", "maps_url": "https://www.google.com/maps/dir/?api=1&destination=1,2",
             "birds": [{"sci": WILLET, "common": "Willet", "wanted": True, "share": "40%"}]}
    return {
        "wanted": [bird(WILLET, "Willet", place=place)], "more_wanted": [], "others": [bird(EAGLE, "Bald Eagle")],
        "advice": {"start": "1/1000 s.", "bring": ["A beanbag"], "more_kinds": [], "kinds": [
            {"about": "Shorebirds", "birds": ["Willet"], "more": 0, "settings": "1/1600 s.", "approach": "Get low.",
             "ethics": "Never walk toward a flock."}]},
        "unlikely": [], "owls": False, "places": [place], "looked_miles": None, "total_species": 120, "data_note": "",
        "here": {"checklists": 5678, "hotspots": 12, "ebird_url": "",
                 "birds": [{"sci": KNOT, "common": "Red Knot", "wanted": False, "share": "9%"}]},
        "days": [{"date": date(2027, 5, 14), "sun": {"civil_dawn": "5:19 AM", "sunrise": "5:49 AM", "sunset": "8:03 PM"},
                  "weather": {}, "light": "", "forecast_from": "May 8",
                  "advice": {"morning": "Face west.", "evening": "Face east.", "iso": "Expect ISO 1600."},
                  "morning": {"place": place, "birds": ["Willet", "Red Knot", "Bald Eagle"]},
                  "evening": {"place": place, "birds": ["Willet"]}}],
        **more,
    }


class TripPageMixin:
    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client.force_login(self.user)
        self.trip = self.make_trip(self.user)

    def make_trip(self, user, first=date(2027, 5, 14), last=date(2027, 5, 16)):
        return Trip.objects.plan(user=user, place_name="Cape May, New Jersey, United States", lat=38.9372, lon=-74.9651,
                                   radius=10, date=first, end_date=last if last > first else None)


class TripPageTests(TripPageMixin, TestCase):
    def config(self, response):
        return response.context["config"]

    def test_the_page_names_the_place_and_the_days(self):
        response = self.client.get(self.trip.url)
        self.assertContains(response, "Cape May, New Jersey</h1>")
        self.assertContains(response, "May 14 to 16, 2027, within 10 miles.")
        self.assertContains(response, "Add a shoot")
        self.assertIn("no-store", response["Cache-Control"])
        # Where each shoot is as near as Photo ID asks, and exactly, for the recap's shoot of each photo
        shoot = self.trip.shoots.get()
        self.assertEqual(self.config(response)["shoots"],
                         [{"id": shoot.pk, "first": "2027-05-14", "last": "2027-05-16", "lat": 38.9, "lon": -75.0,
                           "at": [38.9372, -74.9651], "miles": 10}])
        assert_inline_scripts_parse(self, response.content.decode())

    def test_only_its_owner_can_open_it(self):
        theirs = self.make_trip(make_user("bo@example.com"))
        for name in ("trip", "trip_plan"):
            self.assertEqual(self.client.get(reverse(f"users:{name}", args=[theirs.pk])).status_code, 404)
        shoot = theirs.shoots.get()
        for name, args, data in (("shoot_days", [theirs.pk, shoot.pk], {"first": "2027-06-01"}),
                                 ("shoot_delete", [theirs.pk, shoot.pk], {}),
                                 ("shoot_add", [theirs.pk], {"place_name": "Brigantine", "lat": "39.4", "lon": "-74.4",
                                                             "radius": "5", "date": "2027-05-17"}),
                                 # Their shoot, through a trip of mine
                                 ("shoot_days", [self.trip.pk, shoot.pk], {"first": "2027-06-01"})):
            with self.subTest(name):
                self.assertEqual(self.client.post(reverse(f"users:{name}", args=args), data).status_code, 404)
        self.assertEqual(theirs.shoots.count(), 1)
        theirs.refresh_from_db()
        self.assertEqual(theirs.date, date(2027, 5, 14))
        self.client.logout()
        self.assertRedirects(self.client.get(self.trip.url), f"/accounts/login/?next={self.trip.url}")

    def test_knows_every_bird_found_and_photographed(self):
        # Its cards mark them all; "Found on this trip" (js/trip.js) lists those found on its days
        for sci, day in ((EAGLE, "2027-05-13"), (WILLET, "2027-05-14"), (KNOT, "2027-05-16")):
            UserBird.objects.create(user=self.user, scientific_name=sci, common_name=sci, found_on=day,
                                    photographed_on=day if sci == KNOT else None)
        UserBird.objects.create(user=self.user, scientific_name="Pandion haliaetus", common_name="Osprey", saved=True)
        config = self.config(self.client.get(self.trip.url))
        self.assertEqual(config["found"], {EAGLE: {"common": EAGLE, "day": "2027-05-13"},
                                           WILLET: {"common": WILLET, "day": "2027-05-14"},
                                           KNOT: {"common": KNOT, "day": "2027-05-16"}})
        self.assertEqual(config["photographed"], [KNOT])

    def test_a_trip_thats_over_starts_with_what_was_found(self):
        today = timezone.localdate()
        html = self.client.get(self.make_trip(self.user, today - timedelta(days=3), today - timedelta(days=2)).url).content.decode()
        self.assertIn("Your past trip", html)
        self.assertLess(html.index('id="trip-found-h"'), html.index('id="trip-plan"'))
        html = self.client.get(self.trip.url).content.decode()
        self.assertGreater(html.index('id="trip-found-h"'), html.index('id="trip-plan"'))

    def test_photos_are_offered_only_where_photo_id_is_set_up(self):
        for there in (True, False):
            with self.subTest(there), mock.patch("users.views.photo_id_available", return_value=there):
                response = self.client.get(self.trip.url)
                self.assertEqual("js/trip-photos.js" in response.content.decode(), there)
                self.assertEqual("findUrl" in self.config(response), there)


class TripPlanTests(TripPageMixin, TestCase):
    def get(self, **more):
        with mock.patch("users.views.build_plan", return_value=plan(**more)) as build:
            response = self.client.get(reverse("users:trip_plan", args=[self.trip.pk]))
        self.asked = build.call_args.args
        return response

    def test_shows_the_birds_the_places_and_the_days(self):
        response = self.get()
        self.assertContains(response, "<b>40%</b> of checklists at Marsh Road")
        self.assertContains(response, 'data-sci="Tringa semipalmata" data-common="Willet"')
        self.assertContains(response, "1,234 checklists")
        self.assertContains(response, "Morning at Marsh Road")
        self.assertContains(response, 'Look for <span class="bird-name" data-bird="/species/Tringa%20semipalmata/">Willet</span>, '
                                      '<span class="bird-name" data-bird="/species/Calidris%20canutus/">Red Knot</span> and')
        self.assertContains(response, "The forecast for this day starts on May 8.")
        self.assertContains(response, "All 120 birds here")
        # A bird's page, for the shoot's place and days
        self.assertContains(response, "/species/Tringa%20semipalmata/?lat=38.9372&amp;lon=-74.9651&amp;display_name=Cape%20May")

    def test_says_how_to_photograph_them(self):
        response = self.get()
        for words in ("Start with 1/1000 s.", "Shorebirds", "1/1600 s.", "Get low.", "Never walk toward a flock.",
                      "A beanbag", "Face west.", "Face east.", "Expect ISO 1600."):
            self.assertContains(response, words)

    def test_plans_for_wanted_birds_and_leaves_out_those_photographed_before(self):
        def bird(sci, **lists):
            UserBird.objects.create(user=self.user, scientific_name=sci, common_name=sci, **lists)
        bird(WILLET, saved=True)
        # Found before, but no photo yet: still a bird to go for, though no longer one to see
        bird(EAGLE, found_on="2026-01-01", saved=True)
        bird("Pandion haliaetus", found_on="2026-01-01", photographed_on="2026-02-01")   # done
        # Found, and photographed, on the trip itself: still in its plan, marked
        bird(KNOT, saved=True, found_on="2027-05-15")
        bird("Haematopus palliatus", found_on="2027-05-15", photographed_on="2027-05-15")
        self.get()
        lat, lon, radius, days, wanted, done, name, trip_places = self.asked[:8]
        self.assertEqual(days, [date(2027, 5, 14), date(2027, 5, 15), date(2027, 5, 16)])
        self.assertEqual(wanted, {WILLET: WILLET, KNOT: KNOT})
        self.assertEqual(done, {"Pandion haliaetus"})

    def test_folds_the_rest_of_a_long_list_and_names_the_unlikely(self):
        response = self.get(more_wanted=[bird(KNOT, "Red Knot")], unlikely=[{"sci": EAGLE, "common": "Bald Eagle"}])
        self.assertContains(response, "Show 1 more on your list")
        self.assertContains(response, "1 bird on your Want to see list isn't likely here then")

    def test_the_shoot_s_own_place_comes_first(self):
        html = self.get().content.decode()
        self.assertLess(html.index(">Your shoot</h2>"), html.index(">Birds to go for</h2>"))
        self.assertIn("May 14 to 16, 2027 · 5,678 checklists at 12 hotspots within 10 miles", html)
        self.assertIn('<span class="bird-name" data-bird="/species/Calidris%20canutus/">Red Knot</span></span><span class="num">9%', html)
        self.assertIn("destination=38.9372,-74.9651", html)
        self.assertEqual(self.asked[6:8], ("Cape May, New Jersey, United States",
                                           [("Cape May, New Jersey, United States", 38.9372, -74.9651)]))

    def test_a_shoot_at_a_hotspot_links_to_it_in_ebird(self):
        at = {"checklists": 1234, "hotspots": 0, "ebird_url": "https://ebird.org/hotspot/L9", "birds": []}
        html = self.get(here=at).content.decode()
        self.assertIn("May 14 to 16, 2027 · 1,234 checklists</p>", html)
        self.assertIn('href="https://ebird.org/hotspot/L9"', html)
        self.assertIn("No eBird hotspot here has enough checklists", html)

    def test_suggested_shoots_can_be_added_to_the_trip(self):
        html = self.get().content.decode()
        self.assertIn(">Suggested shoots</h2>", html)
        self.assertNotIn("Where to go", html)
        add = re.search(r'<a href="(/\?[^"]+)">Add as a shoot', html).group(1)
        self.assertEqual(dict(parse_qsl(add[2:].replace("&amp;", "&"))), {
            "place": "Marsh Road", "lat": "38.95", "lon": "-74.96", "radius": "2", "target_date": "2027-05-14",
            "trip": str(self.trip.pk)})

    def test_a_past_trip_suggests_places_but_not_adding_them(self):
        self.trip.shoots.update(date=date(2020, 5, 14), end_date=None)
        self.trip.refresh_span()
        html = self.get().content.decode()
        self.assertIn(">Suggested shoots</h2>", html)
        self.assertNotIn("Add as a shoot", html)

    def test_says_so_without_hotspots(self):
        response = self.get(places=[], looked_miles=50)
        self.assertContains(response, "LeBird has no other eBird hotspots to suggest within 50 miles")
        self.assertNotContains(response, "Open in eBird")

    def test_a_trip_of_several_shoots_plans_each_for_its_own_place_and_days(self):
        Shoot.objects.create(trip=self.trip, place_name="Brigantine, New Jersey, United States", lat=39.45, lon=-74.38,
                             radius=5, date=date(2027, 5, 17), end_date=date(2027, 5, 18))
        self.trip.refresh_span()
        with mock.patch("users.views.build_plan", return_value=plan()) as build:
            html = self.client.get(reverse("users:trip_plan", args=[self.trip.pk])).content.decode()
        asked = sorted((call.args[0], call.args[3]) for call in build.call_args_list)
        self.assertEqual(asked, [(38.9372, [date(2027, 5, 14), date(2027, 5, 15), date(2027, 5, 16)]),
                                 (39.45, [date(2027, 5, 17), date(2027, 5, 18)])])
        self.assertLess(html.index("Shoot 1 of 2"), html.index("Cape May, New Jersey</h2>"))
        self.assertLess(html.index("Cape May, New Jersey</h2>"), html.index("Brigantine, New Jersey</h2>"))
        self.assertIn("May 17 to 18, 2027, within 5 miles.", html)
        # Each shoot's sections keep ids of their own
        self.assertEqual(html.count('id="trip-birds-h1"'), 1)
        self.assertEqual(html.count('id="trip-birds-h2"'), 1)
        # The page lists both, each with its days to change and a way to take it off
        page = self.client.get(self.trip.url).content.decode()
        self.assertIn("May 14 to 18, 2027, 2 shoots.", page)
        self.assertEqual(page.count("Remove this shoot from the trip"), 2)
        # Each opens the planner's results for its place, area and first day; how far it reaches is in its section
        for shoot in self.trip.shoots.all():
            self.assertIn(f'<a href="{escape(shoot.results_url)}">{shoot.short_name}</a>', page)
        self.assertIn("target_date=2027-05-17", page)
        self.assertNotIn("miles</span>", page)

    def test_a_trip_of_several_shoots_suggests_one_list_of_places_for_them_all(self):
        Shoot.objects.create(trip=self.trip, place_name="Brigantine, New Jersey, United States", lat=39.45, lon=-74.38,
                             radius=5, date=date(2027, 5, 17), end_date=date(2027, 5, 18))
        self.trip.refresh_span()
        marsh = plan()["places"][0]
        jetty = {**marsh, "loc_id": "L2", "name": "The Jetty"}
        far = {**marsh, "loc_id": "L5", "name": "Far Beach"}
        plans = {38.9372: plan(places=[marsh, jetty]), 39.45: plan(places=[far, marsh])}
        with mock.patch("users.views.build_plan", side_effect=lambda lat, *rest: plans[lat]):
            html = self.client.get(reverse("users:trip_plan", args=[self.trip.pk])).content.decode()
        self.assertEqual(html.count(">Suggested shoots</h2>"), 1)
        section = html[html.index('id="trip-places-trip"'):html.index('id="shoot-1"')]
        # Each shoot's first choice, then the next; Marsh Road only once, for the shoot it came first for
        self.assertEqual(re.findall(r'<h3 class="subheading">([^<]+)</h3>', section), ["Marsh Road", "Far Beach", "The Jetty"])
        self.assertIn("Near Cape May, New Jersey · 2 miles north", section)
        self.assertIn("Near Brigantine, New Jersey · 2 miles north", section)
        far_add = re.search(r'<a href="(/\?[^"]+)">Add as a shoot<span class="sr-only">: Far Beach', section).group(1)
        self.assertEqual(dict(parse_qsl(far_add[2:].replace("&amp;", "&")))["target_date"], "2027-05-17")

    def test_the_days_are_at_the_shoot_itself(self):
        place = {"name": "Cape May, New Jersey, United States", "morning": (1, ["Willet"]), "evening": (1, ["Willet"])}
        day = {**plan()["days"][0], "morning": {"place": place, "birds": ["Willet"]}, "evening": {"place": place, "birds": []}}
        with mock.patch("users.views.build_plan", return_value=plan(days=[day])):
            html = self.client.get(reverse("users:trip_plan", args=[self.trip.pk])).content.decode()
        self.assertIn("<h4>Morning at Cape May, New Jersey</h4>", html)   # the shoot's own name, as on the rest of the page
        self.assertIn("<h4>Evening at Cape May, New Jersey</h4>", html)

    def test_only_the_outings_the_shoot_is_for_are_shown(self):
        self.trip.shoots.update(outings=Shoot.EVENINGS)
        with mock.patch("users.views.build_plan", return_value=plan()) as build:
            html = self.client.get(reverse("users:trip_plan", args=[self.trip.pk])).content.decode()
        self.assertEqual(build.call_args.args[-1], ("evening",))
        self.assertIn("<h4>Evening at", html)
        self.assertNotIn("<h4>Morning at", html)
        self.assertIn("May 14 to 16, 2027, evenings only", html)

    def test_says_when_the_other_outing_is_clearly_better(self):
        hint = "Mornings suit your birds here best"
        for outings, better, shown in ((Shoot.BOTH, "morning", True), (Shoot.EVENINGS, "morning", True),
                                       (Shoot.MORNINGS, "morning", False), (Shoot.BOTH, "", False)):
            with self.subTest(outings=outings, better=better):
                self.trip.shoots.update(outings=outings)
                with mock.patch("users.views.build_plan", return_value=plan(better=better)):
                    html = self.client.get(reverse("users:trip_plan", args=[self.trip.pk])).content.decode()
                self.assertEqual(hint in html, shown)

    def test_a_shoot_that_cannot_be_planned_says_so(self):
        Shoot.objects.create(trip=self.trip, place_name="Brigantine, New Jersey, United States", lat=39.45, lon=-74.38,
                             radius=5, date=date(2027, 5, 17))
        with mock.patch("users.views.build_plan", side_effect=[plan(), OSError("down")]):
            html = self.client.get(reverse("users:trip_plan", args=[self.trip.pk])).content.decode()
        self.assertEqual(html.count("couldn't plan the shoot at"), 1)


class TripDaysTests(TripPageMixin, TestCase):
    def post(self, first, last):
        shoot = self.trip.shoots.first()
        response = self.client.post(reverse("users:shoot_days", args=[self.trip.pk, shoot.pk]),
                                    {"first": first, "last": last}, follow=True)
        self.trip.refresh_from_db()
        return response, (str(self.trip.date), str(self.trip.last_day))

    def test_changes_the_days(self):
        self.assertEqual(self.post("2027-05-20", "2027-05-21")[1], ("2027-05-20", "2027-05-21"))
        self.assertEqual(self.post("2027-05-20", "2027-05-20")[1], ("2027-05-20", "2027-05-20"))
        self.assertIsNone(self.trip.end_date)

    def test_chooses_mornings_or_evenings(self):
        shoot, url = self.trip.shoots.get(), reverse("users:shoot_days", args=[self.trip.pk, self.trip.shoots.get().pk])
        for sent, kept, words in (("am", "am", "May 14, 2027, morning only"), ("noon", "am", ""), (None, "am", ""),
                                  ("pm", "pm", "evening only"), ("all", "all", "Friday, May 14, 2027, within")):
            with self.subTest(sent=sent):
                response = self.client.post(url, {"first": "2027-05-14", "last": "2027-05-14",
                                                  **({"outings": sent} if sent else {})}, follow=True)
                shoot.refresh_from_db()
                self.assertEqual(shoot.outings, kept)
                self.assertContains(response, words)
                self.assertContains(response, f'<option value="{kept}" selected>')

    def test_a_days_morning_shoot_comes_before_its_evening_one(self):
        self.trip.shoots.update(outings=Shoot.EVENINGS)
        Shoot.objects.create(trip=self.trip, place_name="Brigantine", lat=39.45, lon=-74.38, radius=5,
                             date=date(2027, 5, 14), outings=Shoot.MORNINGS)
        self.assertEqual([s.outings for s in self.trip.shoots.all()], ["am", "pm"])

    def test_days_that_cannot_be_change_nothing_and_say_why(self):
        for first, last, why in (("2027-05-20", "2027-05-19", "The last day comes before the first."),
                                 ("2027-05-20", "2027-06-03", "A trip can be up to 14 days"),
                                 ("", "", "first and last day"), ("soon", "later", "first and last day")):
            with self.subTest(first=first, last=last):
                response, days = self.post(first, last)
                self.assertContains(response, why)
                self.assertEqual(days, ("2027-05-14", "2027-05-16"))

    def test_two_shoots_at_a_place_cannot_start_the_same_day(self):
        Shoot.objects.create(trip=self.trip, place_name="Cape May", lat=38.9372, lon=-74.9651, radius=10,
                             date=date(2027, 5, 18))
        self.trip.refresh_span()
        response, days = self.post("2027-05-18", "2027-05-18")
        self.assertContains(response, "This trip already has a shoot here starting that day.")
        self.assertEqual(days, ("2027-05-14", "2027-05-18"))


class AccountPageTests(TripPageMixin, TestCase):
    def test_a_trip_is_upcoming_until_its_last_day(self):
        today = timezone.localdate()
        now = self.make_trip(self.user, today - timedelta(days=1), today)
        lately = self.make_trip(self.user, today - timedelta(days=5), today - timedelta(days=2))
        long_ago = self.make_trip(self.user, today - timedelta(days=40), today - timedelta(days=39))
        context = self.client.get(reverse("users:account")).context
        self.assertEqual(context["upcoming_trips"], [now, self.trip])
        self.assertEqual(context["past_trips"], [lately, long_ago])
        self.assertCountEqual(context["trip_ids"], [self.trip.pk, now.pk, lately.pk])   # whose copies a browser keeps

    def test_any_page_sends_the_birds_marked_without_a_signal(self):
        page = self.client.get(reverse("birds:learn"))
        self.assertContains(page, f'localStorage.getItem("lebird_trip_marks_{self.user.pk}")')
        self.assertContains(page, "js/trip-marks.js")
        assert_inline_scripts_parse(self, page.content.decode())

    def test_signed_out_pages_delete_the_kept_copies(self):
        self.assertNotContains(self.client.get(reverse("birds:learn")), 'caches.delete("lebird-trips")')
        self.client.logout()
        self.assertContains(self.client.get(reverse("birds:learn")), 'caches.delete("lebird-trips")')


def script(name):
    return Path(finders.find(f"js/{name}")).read_text(encoding="utf-8")


class WorkerTests(TestCase):
    def test_is_served_where_it_can_look_after_trips(self):
        response = self.client.get(reverse("users:trip_worker"))
        self.assertEqual(response["Content-Type"], "text/javascript")
        self.assertEqual(response["Cache-Control"], "no-cache")
        self.assertIn(b"lebird-trips", response.content)
        self.assertTrue(reverse("users:trip", args=[1]).startswith(reverse("users:trip_worker").rsplit("/", 1)[0] + "/"))

    def run_worker(self, steps):
        """Run the worker with a page and a photo kept, then steps. net: what LeBird answers ("down", "slow", or a status)."""
        return run_node(self, """
            const on = {}, stored = {"https://lebird.test/accounts/trips/1/": "kept page", "https://photos.test/1.jpg": "kept photo"};
            let net = 200, waits = [], asked = 0;
            globalThis.self = { location: { origin: "https://lebird.test" }, addEventListener: (type, f) => { on[type] = f; },
                                skipWaiting() {}, clients: { claim() {} } };
            globalThis.caches = { open: async () => ({ match: async r => stored[r.url] && { body: stored[r.url] } }) };
            globalThis.fetch = r => { asked++; return net === "down" ? Promise.reject(new TypeError("Failed to fetch")) :
                net === "slow" ? new Promise(() => {}) : Promise.resolve({ status: net, body: "fresh" }); };
            globalThis.setTimeout = (f, ms) => { waits.push(ms); if (net === "slow") Promise.resolve().then(f); return 1; };
            globalThis.clearTimeout = () => {};
            """ + script("trip-worker.js") + """
            const get = async (url, method = "GET") => {
                let answer = null;
                on.fetch({ request: { url, method }, respondWith: p => { answer = p; } });
                if (!answer) return "left alone";
                return answer.then(r => r.body, () => "failed");
            };
            const PAGE = "https://lebird.test/accounts/trips/1/", OTHER = "https://lebird.test/accounts/trips/2/";
            (async () => { const out = []; """ + steps + """ console.log(JSON.stringify(out)); })();
        """)

    def test_fresh_with_a_signal_and_the_kept_copy_without_one(self):
        self.assertEqual(self.run_worker("""
            out.push(await get(PAGE)); net = "down"; out.push(await get(PAGE), await get(OTHER));
            net = 503; out.push(await get(PAGE)); net = 404; out.push(await get(PAGE));
        """), ["fresh", "kept page", "failed", "kept page", "fresh"])

    def test_a_weak_signal_gets_four_seconds_then_kept_copies_come_straight_away(self):
        self.assertEqual(self.run_worker("""
            net = "slow"; out.push(await get(PAGE), waits.slice()); net = 200; asked = 0;
            out.push(await get(PAGE), asked);
            on.message({ data: "signal" }); out.push(await get(PAGE));
        """), ["kept page", [4000], "kept page", 0, "fresh"])

    def test_a_plan_that_takes_a_while_isnt_a_weak_signal(self):
        self.assertEqual(self.run_worker("""
            stored[PAGE + "plan/"] = "kept plan"; net = "slow"; out.push(await get(PAGE + "plan/"), waits.slice());
            net = 200; out.push(await get(PAGE));
        """), ["kept plan", [20000], "fresh"])

    def test_the_page_after_a_form_is_the_new_one(self):
        self.assertEqual(self.run_worker("""
            net = "slow"; await get(PAGE); net = 200; out.push(await get(PAGE), await get(PAGE + "days/", "POST"), await get(PAGE));
        """), ["kept page", "left alone", "fresh"])

    def test_photos_come_from_the_copy_and_marks_are_left_alone(self):
        self.assertEqual(self.run_worker("""
            out.push(await get("https://photos.test/1.jpg"), asked, await get("https://photos.test/2.jpg"), await get(PAGE, "POST"));
        """), ["kept photo", 0, "fresh", "left alone"])


class MarksTests(SimpleTestCase):
    """The birds marked without a signal (js/trip-marks.js), waiting to be sent."""

    def run_marks(self, steps):
        return run_node(self, """
            globalThis.window = globalThis;
            """ + script("trip-marks.js") + """
            const store = {}, storage = { getItem: k => store[k] || null, setItem: (k, v) => { store[k] = v; }, removeItem: k => { delete store[k]; } };
            const sent = []; let answer = "sent", release = null;
            const post = m => { sent.push(m.sci + " " + m.action);
                return release ? new Promise(r => { release.push(r); }) : Promise.resolve(answer); };
            const mark = (sci, action) => ({ sci, action });
            const queue = () => LeBirdMarks.list(storage, "marks", post);
            const left = q => q.waiting().map(m => m.sci + " " + m.action);
            (async () => { const out = []; let q = queue(); """ + steps + """ console.log(JSON.stringify(out)); })();
        """)

    def test_marks_wait_for_a_signal_and_outlive_the_page(self):
        self.assertEqual(self.run_marks("""
            answer = "later"; q.add(mark("owl", "found")); q.add(mark("knot", "found")); out.push(await q.send(), sent.slice());
            q = queue(); out.push(left(q)); answer = "sent"; out.push(await q.send(), sent.slice(1), left(q), store);
        """), ["later", ["owl found"], ["owl found", "knot found"], "sent", ["owl found", "knot found"], [], {}])

    def test_only_a_birds_latest_mark_is_sent(self):
        self.assertEqual(self.run_marks("""
            q.add(mark("owl", "found")); q.add(mark("knot", "found")); q.add(mark("owl", "not-found")); await q.send(); out.push(sent);
        """), [["knot found", "owl not-found"]])

    def test_a_bird_pressed_again_while_its_mark_is_on_its_way(self):
        self.assertEqual(self.run_marks("""
            release = []; q.add(mark("owl", "found")); const done = q.send(); q.add(mark("owl", "not-found"));
            out.push(left(q)); const first = release.shift(); release = null; first("sent"); await done; out.push(sent, left(q));
        """), [["owl found", "owl not-found"], ["owl found", "owl not-found"], []])

    def test_marks_that_can_never_be_sent_are_dropped_and_signed_out_ones_kept(self):
        self.assertEqual(self.run_marks("""
            answer = "refused"; q.add(mark("owl", "found")); out.push(await q.send(), left(q));
            answer = "sign in"; q.add(mark("owl", "found")); out.push(await q.send(), left(q));
        """), ["sent", [], "sign in", ["owl found"]])

    def test_storage_that_is_blocked_or_broken_is_no_reason_to_fail(self):
        self.assertEqual(self.run_marks("""
            store.marks = "{not json"; q = queue(); out.push(left(q));
            storage.setItem = () => { throw new Error("blocked"); }; q.add(mark("owl", "found")); out.push(left(q), await q.send());
        """), [[], ["owl found"], "sent"])

    def test_what_lebirds_answers_mean(self):
        self.assertEqual(run_node(self, """
            globalThis.window = globalThis;
            globalThis.document = { cookie: "a=1; csrftoken=tok%3D", querySelector: () => null };
            """ + script("trip-marks.js") + """
            const out = []; let answer = null, heard = 0;
            globalThis.fetch = (url, how) => { out.push(url, how.body.get("action"), how.body.get("found_on"), how.headers["X-CSRFToken"]);
                return answer ? Promise.resolve({ ok: answer < 300, status: answer }) : Promise.reject(new TypeError("no signal")); };
            (async () => {
                const said = [];
                for (answer of [null, 503, 429, 403, 404, 200]) {
                    const q = LeBirdMarks.waiting(7, "/birds/SCI/", () => { heard++; });   // no localStorage here: this page only
                    q.add({ sci: "Asio flammeus", common: "Short-eared Owl", action: "found", day: "2027-05-14" });
                    said.push([await q.send(), q.waiting().length]);
                }
                console.log(JSON.stringify([out.slice(0, 4), said, heard]));
            })();
        """), [["/birds/Asio%20flammeus/", "found", "2027-05-14", "tok="],
               [["later", 1], ["later", 1], ["later", 1], ["sign in", 1], ["sent", 0], ["sent", 0]], 5])

    def test_the_kept_page_knows_the_birds_marked_since(self):
        html = '<p>Trip</p><script id="trip-config" type="application/json">{"found": {}}</script><script>run()</script>'
        found = {"found": {"a": {"common": "</script>$& O'Brien & Co", "day": "2027-05-14"}}}
        kept = run_node(self, f"""
            globalThis.window = globalThis; globalThis.document = {{ getElementById: () => null }};
            {script("trip.js")}
            console.log(JSON.stringify(LeBirdTripCopy({json.dumps(html)}, {json.dumps(found)})));
        """)
        start, _, rest = kept.partition('application/json">')
        config, _, end = rest.partition("</script>")
        self.assertEqual(json.loads(config), found)
        self.assertEqual((start, end), (html.partition('application/json">')[0], "<script>run()</script>"))


class FillRowsTests(SimpleTestCase):
    def fill(self, columns, shown, folded):
        return run_node(self, """
            const kids = (n, from) => Array.from({length: n}, (_, i) => "bird" + (from + i));
            // Appending a bird moves it, as appending an element does
            function list(birds) {
                return { birds, get children() { return this.birds; }, get firstElementChild() { return this.birds[0]; },
                         append(b) { [main, more].forEach((l) => { if (l.birds.includes(b)) l.birds.splice(l.birds.indexOf(b), 1); });
                                     this.birds.push(b); } };
            }
            const main = list(kids(%d, 1)), more = list(kids(%d, %d)), words = { textContent: "Show %d more on your list" };
            const fold = { previousElementSibling: main, removed: false, remove() { this.removed = true; },
                           querySelector: (q) => q === ".trip-birds" ? more : words };
            globalThis.window = globalThis;
            globalThis.getComputedStyle = () => ({ gridTemplateColumns: Array(%d).fill("260px").join(" ") });
            globalThis.document = { getElementById: () => null, querySelectorAll: () => [] };
            """ % (shown, folded, shown + 1, folded, columns) + script("trip.js") + """
            fillRows({ querySelectorAll: () => [fold] });
            console.log(JSON.stringify([main.birds.length, more.birds.length, fold.removed, words.textContent]));
        """)

    def test_the_last_row_takes_folded_birds_while_it_has_room(self):
        # Four to a row: 6 shown leave room for 2, so 1 folded away comes up and the fold goes
        self.assertEqual(self.fill(4, 6, 1), [7, 0, True, "Show 1 more on your list"])
        self.assertEqual(self.fill(4, 6, 5), [8, 3, False, "Show 3 more on your list"])

    def test_a_full_row_or_a_phone_s_one_column_changes_nothing(self):
        self.assertEqual(self.fill(3, 6, 2), [6, 2, False, "Show 2 more on your list"])
        self.assertEqual(self.fill(1, 6, 2), [6, 2, False, "Show 2 more on your list"])

    def test_a_fold_never_hides_just_one_bird(self):
        self.assertEqual(self.fill(3, 6, 1), [7, 0, True, "Show 1 more on your list"])
        self.assertEqual(self.fill(4, 6, 3), [9, 0, True, "Show 3 more on your list"])


class ChangeDaysTests(SimpleTestCase):
    def test_moving_the_first_day_past_the_last_moves_the_last_day_too(self):
        out = run_node(self, """
            const box = (value) => ({ value, min: "", on: {}, addEventListener(e, f) { this.on[e] = f; } });
            const first = box("2027-05-10"), last = box("2027-05-12"), said = [];
            const form = { querySelector: (q) => ({ "[name=first]": first, "[name=last]": last })[q] };
            globalThis.window = globalThis;
            globalThis.document = { getElementById: () => null, querySelectorAll: (q) => q === ".trip-dates" ? [form] : [] };
            """ + script("trip.js") + """
            said.push([last.min, last.value]);
            first.value = "2027-05-11"; first.on.change(); said.push([last.min, last.value]);   // still before it
            first.value = "2027-05-20"; first.on.change(); said.push([last.min, last.value]);   // past it
            console.log(JSON.stringify(said));
        """)
        self.assertEqual(out, [["2027-05-10", "2027-05-12"], ["2027-05-11", "2027-05-12"], ["2027-05-20", "2027-05-20"]])


class TripPhotosTests(SimpleTestCase):
    def run_photos(self, source):
        return run_node(self, "globalThis.window = globalThis; globalThis.document = { getElementById: () => null };"
                        + script("trip-photos.js") + f"const P = LeBirdTripPhotos; console.log(JSON.stringify({source}));")

    def test_photos_from_other_days_are_left_out(self):
        self.assertEqual(self.run_photos("""
            ["2027-02-26", "2027-02-27", "2027-03-01", "2027-03-03", "2027-03-04", undefined].map(d => P.onTrip(d, "2027-02-28", "2027-03-02"))
        """), [False, True, True, True, False, True])   # a day either way, for a camera on another time zone
        self.assertEqual(self.run_photos("""["2027-02-27", "2027-03-01", "2027-03-03"].map(d => P.within(d, "2027-02-28", "2027-03-02"))"""),
                         ["2027-02-28", "2027-03-01", "2027-03-02"])

    def test_a_photo_without_a_place_is_put_at_the_shoot_on_its_day(self):
        self.assertEqual(self.run_photos("""(() => {
            const shoots = [{ first: "2027-05-14", last: "2027-05-15", lat: 38.9, lon: -75 },
                            { first: "2027-05-16", last: "2027-05-16", lat: 39.5, lon: -74.4 }];
            return ["2027-05-15", "2027-05-16", "2027-05-20"].map(d => P.shootOn(d, shoots).lat);
        })()"""), [38.9, 39.5, 38.9])

    def test_one_row_for_each_bird_the_sure_ones_first(self):
        rows = self.run_photos("""P.rows([
            { day: "2027-05-15", thumb: "a", sure: false, guesses: [{ sci: "x", common: "Owl", score: .9 }] },
            { day: "2027-05-16", thumb: "b", sure: false, guesses: [{ sci: "y", common: "Knot", score: .6 }, { sci: "z", common: "Dunlin", score: .3 }] },
            { day: "2027-05-15", thumb: "c", sure: true, guesses: [{ sci: "y", common: "Knot", score: .8 }] },
        ]).map(r => [r.common, r.sure, r.photos.map(p => p.thumb).join(""), r.day, r.thumb, r.guesses.length])""")
        self.assertEqual(rows, [["Knot", True, "bc", "2027-05-15", "c", 1], ["Owl", False, "a", "2027-05-15", "a", 1]])
