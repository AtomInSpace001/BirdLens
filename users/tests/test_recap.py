"""A trip's recap: adding photos (each a code, a bird, a day and a shoot),
taking them off, what the recap shows, and the browser's half of it
(js/trip-recap.js): photo codes, the shoot a photo was taken at, and saving."""
import hashlib
import json
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from django.contrib.staticfiles import finders
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from birds.tests.helpers import assert_inline_scripts_parse, run_node
from users.models import Shoot, Trip, TripPhoto, UserBird
from users.recap import recap
from users.tests.test_accounts import make_user

EAGLE, WILLET, KNOT, OWL = "Haliaeetus leucocephalus", "Tringa semipalmata", "Calidris canutus", "Strix nebulosa"


def code(n: int) -> str:
    return hashlib.sha256(str(n).encode()).hexdigest()


class RecapMixin:
    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client.force_login(self.user)
        self.trip = Trip.objects.plan(user=self.user, place_name="Cape May, New Jersey, United States", lat=38.9372,
                                      lon=-74.9651, radius=10, date=date(2027, 5, 14), end_date=date(2027, 5, 16))
        self.shoot = self.trip.shoots.get()

    def add(self, photos, photographed=(), trip=None):
        trip = trip or self.trip
        return self.client.post(reverse("users:trip_photos", args=[trip.pk]),
                                json.dumps({"photos": photos, "photographed": list(photographed)}),
                                content_type="application/json", HTTP_ACCEPT="application/json")

    def photo(self, n, sci=WILLET, day="2027-05-15", **more):
        return {"code": code(n), "sci": sci, "day": day, "shoot": self.shoot.pk, **more}

    def remove(self, **data):
        return self.client.post(reverse("users:trip_photos_remove", args=[self.trip.pk]), data, HTTP_ACCEPT="application/json")


class AddingPhotosTests(RecapMixin, TestCase):
    def test_photos_are_kept_as_their_bird_day_and_shoot(self):
        response = self.add([self.photo(1), self.photo(2, KNOT, "2027-05-16")])
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual((data["added"], data["same"], data["changed"]), (2, 0, 0))
        self.assertEqual(sorted(self.trip.photos.values_list("scientific_name", "common_name", "day", "shoot_id", "lat")),
                         [(KNOT, "Red Knot", date(2027, 5, 16), self.shoot.pk, None),
                          (WILLET, "Saltmarsh Willet", date(2027, 5, 15), self.shoot.pk, None)])
        self.assertIn('recap-big">2</span> birds in 2 photos', data["html"])
        self.assertIn("no-store", response["Cache-Control"])

    def test_a_photo_added_again_counts_once_and_can_change_bird(self):
        self.add([self.photo(1), self.photo(2)])
        data = self.add([self.photo(1), self.photo(2, KNOT), self.photo(2, KNOT)]).json()   # and twice in one go
        self.assertEqual((data["added"], data["same"], data["changed"]), (0, 1, 1))
        self.assertEqual(sorted(self.trip.photos.values_list("scientific_name", flat=True)), [KNOT, WILLET])

    def test_birds_are_marked_found_on_their_first_photo_and_photographed_when_asked(self):
        data = self.add([self.photo(1, day="2027-05-16"), self.photo(2, day="2027-05-15"), self.photo(3, KNOT)],
                        photographed=[WILLET, EAGLE]).json()   # no photo of an eagle: not marked
        self.assertEqual(data["found_on"], {WILLET: "2027-05-15", KNOT: "2027-05-15"})
        self.assertEqual((data["newly_found"], data["newly_photographed"], data["photographed"]), (2, 1, [WILLET]))
        willet = UserBird.objects.get(user=self.user, scientific_name=WILLET)
        self.assertEqual((willet.found_on, willet.photographed_on), (date(2027, 5, 15), date(2027, 5, 15)))
        self.assertFalse(UserBird.objects.filter(scientific_name=EAGLE).exists())

    def test_found_days_stay_within_the_trip_and_earlier_finds_stay(self):
        UserBird.objects.create(user=self.user, scientific_name=KNOT, common_name="Red Knot", found_on=date(2026, 9, 1))
        today = timezone.localdate()
        data = self.add([self.photo(1, day="2027-05-13"), self.photo(2, KNOT, day="2027-05-17"),
                         self.photo(3, EAGLE, day=None)]).json()
        # A camera on another time zone; a photo that doesn't say when counts as today's, within the trip
        self.assertEqual(data["found_on"], {WILLET: "2027-05-14", KNOT: "2026-09-01",
                                            EAGLE: min(max(today, date(2027, 5, 14)), date(2027, 5, 16)).isoformat()})
        self.assertEqual(self.trip.photos.get(code=code(1)).day, date(2027, 5, 13))   # the photo keeps its own day

    def test_names_not_on_the_us_list_are_left_out(self):
        data = self.add([self.photo(1, sci="Aptenodytes forsteri"), self.photo(2)]).json()
        self.assertEqual((data["added"], data["skipped"]), (1, 1))

    def test_what_isnt_a_trip_photo_is_refused(self):
        other = Trip.objects.plan(user=self.user, place_name="Elsewhere", lat=40, lon=-75, radius=5, date=date(2027, 6, 1))
        for name, photos in (
                ("not a list", {"code": code(1)}),
                ("none", []),
                ("too many", [self.photo(n) for n in range(501)]),
                ("no code", [{**self.photo(1), "code": "IMG_0001.JPG"}]),
                ("not a date", [self.photo(1, day="May 15")]),
                ("two days after", [self.photo(1, day="2027-05-18")]),
                ("another trip's shoot", [self.photo(1, shoot=other.shoots.get().pk)]),
                ("a shoot that's true", [self.photo(1, shoot=True)])):
            with self.subTest(name):
                response = self.client.post(reverse("users:trip_photos", args=[self.trip.pk]), json.dumps({"photos": photos}),
                                            content_type="application/json")
                self.assertEqual(response.status_code, 400)
                self.assertTrue(response.json()["error"])
        response = self.client.post(reverse("users:trip_photos", args=[self.trip.pk]), "not json", content_type="application/json")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(TripPhoto.objects.exists())

    def test_a_recap_holds_up_to_its_most(self):
        with mock.patch.object(TripPhoto, "MAX_PER_TRIP", 3):
            self.add([self.photo(1), self.photo(2)])
            data = self.add([self.photo(2), self.photo(3), self.photo(4), self.photo(5)]).json()
        self.assertEqual((data["added"], data["same"], data["over"]), (1, 1, 2))
        self.assertEqual(self.trip.photos.count(), 3)

    def test_spots_are_kept_only_when_sent_to_about_100_m_and_never_for_hidden_birds(self):
        self.add([self.photo(1, lat=38.93719, lon=-74.96514), self.photo(2), self.photo(3, OWL, lat=38.9, lon=-74.9),
                  self.photo(4, KNOT, lat="far", lon=-74.9)])
        spots = dict(self.trip.photos.values_list("code", "lat"))
        self.assertEqual(spots, {code(1): 38.937, code(2): None, code(3): None, code(4): None})
        self.assertEqual(self.trip.photos.get(code=code(1)).lon, -74.965)

    def test_a_spot_sent_later_is_added_and_one_left_out_later_stays(self):
        self.add([self.photo(1)])
        self.add([self.photo(1, lat=38.9, lon=-74.9)])
        self.add([self.photo(1)])
        self.assertEqual(self.trip.photos.get().lat, 38.9)

    def test_only_its_owner_can_add_or_remove_photos(self):
        theirs = Trip.objects.plan(user=make_user("bo@example.com"), place_name="Cape May", lat=38.9, lon=-74.9, radius=5,
                                   date=date(2027, 5, 14))
        TripPhoto.objects.create(trip=theirs, code=code(9), scientific_name=WILLET, common_name="Willet")
        self.assertEqual(self.add([self.photo(1, shoot=None)], trip=theirs).status_code, 404)
        self.assertEqual(self.client.post(reverse("users:trip_photos_remove", args=[theirs.pk]), {"all": "1"}).status_code, 404)
        self.client.logout()
        self.assertEqual(self.add([self.photo(1)]).status_code, 401)
        self.assertEqual(TripPhoto.objects.count(), 1)


class RemovingPhotosTests(RecapMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.add([self.photo(1), self.photo(2), self.photo(3, day="2027-05-16"), self.photo(4, day=None),
                  self.photo(5, KNOT)], photographed=[WILLET])

    def left(self):
        return sorted(self.trip.photos.values_list("code", flat=True))

    def test_one_birds_photos_on_one_day_at_one_shoot(self):
        data = self.remove(sci=WILLET, group=f"2027-05-15|{self.shoot.pk}").json()
        self.assertEqual(data["removed"], 2)
        self.assertEqual(self.left(), sorted([code(3), code(4), code(5)]))
        self.remove(sci=WILLET, group="|")   # no day, and no shoot: none of them
        self.assertEqual(len(self.left()), 3)
        self.remove(sci=WILLET, group=f"|{self.shoot.pk}")
        self.assertEqual(self.left(), sorted([code(3), code(5)]))

    def test_all_of_a_birds_photos_or_all_of_them(self):
        self.remove(sci=WILLET)
        self.assertEqual(self.left(), [code(5)])
        data = self.remove(all="1").json()
        self.assertEqual(data["removed"], 1)
        self.assertIn("No photos yet", data["html"])

    def test_the_birds_stay_found_and_photographed(self):
        before = UserBird.objects.values_list("scientific_name", "found_on", "photographed_on").order_by("scientific_name")
        had = list(before)
        self.assertEqual([(sci, bool(f), bool(p)) for sci, f, p in had], [(KNOT, True, False), (WILLET, True, True)])
        self.remove(all="1")
        self.assertEqual(list(before), had)

    def test_without_javascript_the_form_comes_back_to_the_recap(self):
        response = self.client.post(reverse("users:trip_photos_remove", args=[self.trip.pk]), {"sci": KNOT}, follow=True)
        self.assertRedirects(response, self.trip.url + "#trip-recap")
        self.assertContains(response, "Removed 1 photo from the recap.")

    def test_a_request_that_doesnt_say_what_is_refused(self):
        for data in ({}, {"sci": WILLET, "group": "Tuesday|"}, {"sci": WILLET, "group": "|first"}):
            with self.subTest(data):
                self.assertEqual(self.remove(**data).status_code, 400)
        self.assertEqual(len(self.left()), 5)

    def test_a_removed_shoots_photos_go_elsewhere_and_a_deleted_trip_takes_them(self):
        second = Shoot.objects.create(trip=self.trip, place_name="Brigantine", lat=39.4, lon=-74.4, radius=5, date=date(2027, 5, 16))
        self.add([self.photo(6, shoot=second.pk)])
        second.delete()
        self.assertIsNone(self.trip.photos.get(code=code(6)).shoot)
        self.trip.delete()
        self.assertFalse(TripPhoto.objects.exists())


class RecapTests(RecapMixin, TestCase):
    def test_each_day_at_each_shoot_with_the_most_photographed_first(self):
        second = Shoot.objects.create(trip=self.trip, place_name="Brigantine, New Jersey", lat=39.4, lon=-74.4, radius=5,
                                      date=date(2027, 5, 16))
        self.add([self.photo(1, KNOT), self.photo(2), self.photo(3), self.photo(4, EAGLE, day="2027-05-16", shoot=second.pk),
                  self.photo(5, day="2027-05-16", shoot=None), self.photo(6, day=None, shoot=None)])
        r = recap(self.trip)
        self.assertEqual((r["photos"], r["birds"]), (6, 3))
        self.assertEqual([(g["title"], g["where"], [b["common"] for b in g["birds"]]) for g in r["groups"]], [
            ("Saturday, May 15", "Cape May, New Jersey", ["Saltmarsh Willet", "Red Knot"]),
            ("Sunday, May 16", "Brigantine, New Jersey", ["Bald Eagle"]),
            ("Sunday, May 16", "Elsewhere on the trip", ["Saltmarsh Willet"]),
            ("Day unknown", "Elsewhere on the trip", ["Saltmarsh Willet"]),
        ])
        self.assertEqual(r["groups"][0]["birds"][0]["count"], 2)
        self.assertEqual([(s["name"], s["birds"]) for s in r["map"]["shoots"]], [("Cape May, New Jersey", 2), ("Brigantine, New Jersey", 1)])

    def test_one_shoot_trips_name_only_the_day(self):
        self.add([self.photo(1)])
        self.assertEqual(recap(self.trip)["groups"][0]["where"], "")

    def test_new_birds_are_those_first_found_on_the_trip(self):
        UserBird.objects.create(user=self.user, scientific_name=KNOT, common_name="Red Knot", found_on=date(2026, 9, 1))
        self.add([self.photo(1), self.photo(2, KNOT)])
        r = recap(self.trip)
        self.assertEqual(r["new"], 1)
        self.assertEqual({b["common"]: b["new"] for b in r["groups"][0]["birds"]}, {"Saltmarsh Willet": True, "Red Knot": False})

    def test_the_map_has_one_spot_for_each_bird_and_day(self):
        self.add([self.photo(1, lat=38.95, lon=-74.96), self.photo(2, lat=38.96, lon=-74.97),
                  self.photo(3, day="2027-05-16", lat=38.9, lon=-74.9), self.photo(4, KNOT)])
        spots = recap(self.trip)["map"]["spots"]
        self.assertEqual([(s["common"], s["day"]) for s in spots], [("Saltmarsh Willet", "Saturday, May 15"), ("Saltmarsh Willet", "Sunday, May 16")])
        TripPhoto.objects.create(trip=self.trip, code=code(9), scientific_name=OWL, common_name="Great Gray Owl", lat=1, lon=1)
        self.assertNotIn("Great Gray Owl", [s["common"] for s in recap(self.trip)["map"]["spots"]])

    def test_a_long_day_folds_after_nine(self):
        birds = ["Calidris alba", "Calidris alpina", "Calidris canutus", "Calidris minutilla", "Calidris pusilla",
                 "Calidris mauri", "Limosa fedoa", "Numenius phaeopus", "Tringa semipalmata", "Tringa melanoleuca", "Tringa flavipes"]
        self.add([self.photo(n, sci) for n, sci in enumerate(birds)])
        group = recap(self.trip)["groups"][0]
        self.assertEqual((len(group["birds"]), len(group["more"])), (9, 2))
        html = self.client.get(self.trip.url).content.decode()
        self.assertIn("Show 2 more", html)


class RecapOnTheTripPageTests(RecapMixin, TestCase):
    def go(self, first, last):
        self.trip.date, self.trip.end_date = first, last
        self.trip.save()
        Shoot.objects.filter(pk=self.shoot.pk).update(date=first, end_date=last)
        self.shoot.refresh_from_db()
        return self.client.get(self.trip.url).content.decode()

    @mock.patch("users.views.photo_id_available", return_value=True)
    def test_before_the_trip_its_the_birds_found_and_then_the_recap(self, _):
        today = timezone.localdate()
        html = self.go(today + timedelta(days=3), today + timedelta(days=4))
        self.assertIn('id="trip-recap-h" tabindex="-1">Found on this trip</h2>', html)
        self.assertIn('id="trip-photos" hidden', html)
        html = self.go(today, today + timedelta(days=1))
        self.assertIn(">Trip recap</h2>", html)
        self.assertNotIn('id="trip-photos" hidden', html)
        self.assertIn("No photos yet", html)
        self.assertIn("leaflet.js", html)   # ready to draw the map once photos are added

    def test_the_recap_and_its_map_are_part_of_the_page(self):
        today = timezone.localdate()
        self.go(today - timedelta(days=2), today - timedelta(days=1))
        self.add([self.photo(1, day=(today - timedelta(days=2)).isoformat(), lat=38.95, lon=-74.96)], photographed=[WILLET])
        html = self.client.get(self.trip.url).content.decode()
        self.assertIn('<span class="recap-big">1</span> bird in 1 photo', html)
        self.assertIn('id="recap-map-data"', html)
        self.assertIn('class="list-btn recap-shot is-photographed" aria-pressed="true"', html)
        self.assertIn(reverse("users:trip_photos_remove", args=[self.trip.pk]), html)
        assert_inline_scripts_parse(self, html)

    def test_the_page_says_where_to_add_photos(self):
        with mock.patch("users.views.photo_id_available", return_value=True):
            response = self.client.get(self.trip.url)
        html = response.content.decode()
        config = json.loads(html.split('id="trip-config" type="application/json">')[1].split("</script>")[0])
        self.assertEqual(config["recapUrl"], reverse("users:trip_photos", args=[self.trip.pk]))
        self.assertIn(reverse("photo_id:sort") + f"?trip={self.trip.pk}", html)
        self.assertNotIn("foundUrl", config)


def script(name):
    return Path(finders.find(f"js/{name}")).read_text(encoding="utf-8")


class RecapScriptTests(SimpleTestCase):
    def run_recap(self, source):
        return run_node(self, "globalThis.window = globalThis; globalThis.document = { getElementById: () => null };"
                        + script("trip-recap.js") + f"const R = LeBirdRecap; (async () => console.log(JSON.stringify(await ({source}))))();")

    def test_codes_are_sha256_with_or_without_crypto_subtle(self):
        texts = ["", "abc", "a" * 55, "a" * 56, "a" * 63, "a" * 64, "b" * 119, "IMG_0001.JPG\n2481152\n2027-05-15", "Pájaro 🐦"]
        made = self.run_recap(f"""Promise.all({json.dumps(texts)}.map(async t => [
            R.hex(R.sha256Bytes(new TextEncoder().encode(t))), await R.sha256(t)]))""")
        for text, (fallback, subtle) in zip(texts, made):
            self.assertEqual(fallback, hashlib.sha256(text.encode()).hexdigest(), text)
            self.assertEqual(subtle, fallback)
        self.assertEqual(self.run_recap('R.code("IMG_0001.JPG", 2481152, "2027-05-15")'),
                         hashlib.sha256(b"IMG_0001.JPG\n2481152\n2027-05-15").hexdigest())
        self.assertEqual(self.run_recap('R.code("a.jpg", 5, null)'), hashlib.sha256(b"a.jpg\n5\n").hexdigest())

    def test_the_shoot_a_photo_was_taken_at(self):
        # Two shoots 10 miles apart on the 15th, a third on the 16th
        found = self.run_recap("""(() => {
            const shoots = [{ id: 1, first: "2027-05-15", last: "2027-05-15", at: [39.0, -75.0], miles: 5 },
                            { id: 2, first: "2027-05-15", last: "2027-05-15", at: [39.145, -75.0], miles: 10 },
                            { id: 3, first: "2027-05-16", last: "2027-05-16", at: [39.0, -75.0], miles: 2 }];
            const at = (day, lat, lon) => R.shootFor({ day: day, lat: lat, lon: lon }, shoots);
            return [
                at("2027-05-15", 39.01, -75.0),    // inside both circles: the nearest
                at("2027-05-15", 39.08, -75.0),    // inside the second only
                at("2027-05-15", 39.0, -75.13),    // outside both, within twice the first's
                at("2027-05-15", 40.0, -75.0),     // far from both: elsewhere
                at("2027-05-16", 39.03, -75.0),    // the 16th's shoot, though the 15th's are near too
                at("2027-05-17", 39.14, -75.0),    // a day without a shoot: any day's
                at("", 39.14, -75.0),               // no day: any day's
                at("2027-05-15", null, null),      // no place: the first shoot that day
                at("2027-05-17", null, null),      // neither: elsewhere, as there are several
            ];
        })()""")
        self.assertEqual(found, [1, 2, 1, None, 3, 2, 2, 1, None])
        self.assertEqual(self.run_recap("""R.shootFor({ day: "", lat: null, lon: null },
                                           [{ id: 7, first: "2027-05-15", last: "2027-05-16", at: [39, -75], miles: 5 }])"""), 7)

    def test_saving_goes_500_at_a_time_and_adds_up(self):
        out = self.run_recap("""(async () => {
            const sent = [];
            globalThis.fetch = async (url, opts) => {
                const body = JSON.parse(opts.body);
                sent.push([url, body.photos.length, body.photographed, opts.headers["X-CSRFToken"]]);
                const n = sent.length;
                return { ok: true, json: async () => ({ added: body.photos.length, same: 1, changed: 0, over: 0, skipped: 0,
                    newly_found: 1, newly_photographed: 0, found_on: { x: n === 1 ? "2027-05-16" : "2027-05-15" },
                    photographed: ["x"], html: "html " + n }) };
            };
            const progress = [];
            const photos = Array.from({ length: 1200 }, (_, i) => ({ code: String(i) }));
            const t = await R.save("/recap/", photos, ["x"], "token", (n, all) => progress.push([n, all]));
            return [sent, progress, t.added, t.same, t.newly_found, t.found_on, t.photographed, t.html, R.saidOfSave(t)];
        })()""")
        sent, progress, added, same, newly, found_on, photographed, html, said = out
        self.assertEqual(sent, [["/recap/", 500, ["x"], "token"], ["/recap/", 500, ["x"], "token"], ["/recap/", 200, ["x"], "token"]])
        self.assertEqual(progress, [[500, 1200], [1000, 1200], [1200, 1200]])
        self.assertEqual((added, same, newly, found_on, photographed, html), (1200, 3, 3, {"x": "2027-05-15"}, ["x"], "html 3"))
        self.assertEqual(said, "Added 1,200 photos to your recap. 3 photos were already in it. 3 birds are new on your found list.")

    def test_a_refusal_or_no_signal_stops_the_saving(self):
        out = self.run_recap("""(async () => {
            const tries = [];
            globalThis.fetch = async () => { tries.push(1); return { ok: false, json: async () => ({ error: "Too far." }) }; };
            const refused = await R.save("/r/", [{}], [], "t").catch(e => [e.message, !!e.offline]);
            globalThis.fetch = async () => { throw new TypeError("Failed to fetch"); };
            const offline = await R.save("/r/", [{}], [], "t").catch(e => [e.message, !!e.offline]);
            return [refused, offline, tries.length];
        })()""")
        self.assertEqual(out, [["Too far.", False], ["No signal, so nothing more was saved. Try again when it's back.", True], 1])
