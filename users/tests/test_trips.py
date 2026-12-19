"""Creating a trip from a search, and adding a search to a trip as another shoot."""
from datetime import date

from django.test import TestCase
from django.urls import reverse

from birds.tests.helpers import StubbedSourcesMixin
from users.models import Shoot, Trip
from users.tests.test_accounts import make_user

SAVE = reverse("users:trip_save")
CAPE_MAY = {"place_name": "Cape May, New Jersey, United States", "lat": "38.93", "lon": "-74.92",
            "radius": "5", "date": "2026-12-10"}
RESULTS = reverse("birds:results") + ("?lat=38.93&lon=-74.92&display_name=Cape+May%2C+New+Jersey%2C+United+States"
                                      "&radius=5&target_date=2026-12-10")


class SaveTripTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.client.force_login(self.user)

    def test_saves_the_place_the_radius_and_the_day(self):
        response = self.client.post(SAVE, CAPE_MAY)
        self.assertRedirects(response, RESULTS, fetch_redirect_response=False)
        trip = Trip.objects.get()
        shoot = trip.shoots.get()
        self.assertEqual((shoot.lat, shoot.lon, shoot.radius, shoot.date), (38.93, -74.92, 5, date(2026, 12, 10)))
        self.assertEqual((trip.date, trip.end_date), (date(2026, 12, 10), None))
        self.assertEqual(trip.short_name, "Cape May, New Jersey")
        self.assertEqual(shoot.results_url, RESULTS)

    def test_saving_twice_keeps_one(self):
        self.client.post(SAVE, CAPE_MAY)
        self.client.post(SAVE, CAPE_MAY)
        self.assertEqual(Trip.objects.count(), 1)

    def test_fetch_gets_an_answer_not_a_page(self):
        response = self.client.post(SAVE, CAPE_MAY, HTTP_ACCEPT="application/json")
        self.assertEqual(response.json()["saved"], True)
        self.assertEqual(response.json()["url"], Trip.objects.get().url)

    def test_a_trip_needs_a_real_place_radius_and_day(self):
        for field, value in (("lat", "95"), ("radius", "0"), ("radius", "five"), ("date", "soon"), ("place_name", " ")):
            with self.subTest(field=field, value=value):
                self.assertEqual(self.client.post(SAVE, {**CAPE_MAY, field: value}).status_code, 400)
        self.assertFalse(Trip.objects.exists())

    def test_deleting_takes_only_your_own(self):
        mine = Trip.objects.plan(user=self.user, place_name="Mine", lat=1, lon=2, radius=5, date="2026-12-10")
        theirs = Trip.objects.plan(user=make_user("bo@example.com"), place_name="Theirs", lat=1, lon=2,
                                     radius=5, date="2026-12-10")
        self.client.post(reverse("users:trip_delete", args=[theirs.pk]))
        self.client.post(reverse("users:trip_delete", args=[mine.pk]))
        self.assertEqual(list(Trip.objects.values_list("place_name", flat=True)), ["Theirs"])


class SignedOutSaveTests(TestCase):
    def test_goes_to_sign_in_and_back_to_the_results(self):
        response = self.client.post(SAVE, CAPE_MAY)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith("/accounts/login/?next=%2Fresults%2F"))
        self.assertFalse(Trip.objects.exists())


class ResultsSaveButtonTests(StubbedSourcesMixin, TestCase):
    def test_signed_out_save_trip_leads_to_sign_in(self):
        response = self.client.get(RESULTS)
        self.assertContains(response, 'class="btn btn-quiet save-trip" href="/accounts/login/?next=')

    def test_signed_in_save_trip_is_a_form(self):
        self.client.force_login(make_user())
        response = self.client.get(RESULTS)
        self.assertContains(response, f'action="{SAVE}" id="save-trip"')
        self.assertContains(response, ">Create trip</button>")
        self.assertNotContains(response, 'id="add-to-trip"')   # no trips to add it to

    def test_a_saved_trip_leads_to_its_plan(self):
        user = make_user()
        trip = Trip.objects.plan(user=user, place_name="Cape May", lat=38.93, lon=-74.92, radius=5, date="2026-12-10")
        self.client.force_login(user)
        response = self.client.get(RESULTS)
        self.assertContains(response, f'href="{trip.url}"')
        self.assertContains(response, "Open your trip plan</a>")
        self.assertNotContains(response, ">Create trip</button>")
        self.assertNotContains(response, 'id="add-to-trip"')   # it's in a trip already

    def test_add_to_trip_lists_upcoming_trips_the_one_they_came_from_first(self):
        user = make_user()
        coming = Trip.objects.plan(user, "Magee Marsh, Ohio, United States", 41.6, -83.2, 2, date(2099, 5, 10))
        came_from = Trip.objects.plan(user, "Brigantine, New Jersey, United States", 39.4, -74.4, 5, date(2099, 6, 1))
        Trip.objects.plan(user, "Over, New Jersey, United States", 39.0, -74.5, 5, date(2020, 6, 1))
        self.client.force_login(user)
        html = self.client.get(RESULTS).content.decode()
        self.assertIn(">Create trip</button>", html)
        self.assertIn('<details class="add-to-trip" id="add-to-trip">', html)   # closed
        menu = html[html.index('id="add-to-trip"'):html.index("</details>", html.index('id="add-to-trip"'))]
        self.assertLess(menu.index("Magee Marsh"), menu.index("Brigantine"))
        self.assertNotIn("Over,", menu)
        self.assertIn(f'action="{reverse("users:shoot_add", args=[coming.pk])}"', menu)
        # From that trip's Add a shoot: it's first, said so, and the menu is open
        html = self.client.get(RESULTS + f"&trip={came_from.pk}").content.decode()
        menu = html[html.index('id="add-to-trip"'):html.index("</details>", html.index('id="add-to-trip"'))]
        self.assertIn('id="add-to-trip" open>', html)
        self.assertLess(menu.index("Brigantine"), menu.index("Magee Marsh"))
        self.assertIn('Brigantine, New Jersey <span class="add-to-this">This trip</span>', menu)


class AddShootTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.client.force_login(self.user)
        self.trip = Trip.objects.plan(self.user, "Cape May, New Jersey, United States", 38.93, -74.92, 5,
                                      date(2026, 12, 10), date(2026, 12, 11))
        self.add = reverse("users:shoot_add", args=[self.trip.pk])

    def brigantine(self, day):
        return {"place_name": "Brigantine, New Jersey, United States", "lat": "39.45", "lon": "-74.38",
                "radius": "10", "date": day}

    def test_adds_a_shoot_and_the_trip_grows_to_take_it(self):
        response = self.client.post(self.add, self.brigantine("2026-12-13"))
        self.assertEqual(response.status_code, 302)
        self.trip.refresh_from_db()
        self.assertEqual([(s.short_name, s.date) for s in self.trip.shoots.all()],
                         [("Cape May, New Jersey", date(2026, 12, 10)), ("Brigantine, New Jersey", date(2026, 12, 13))])
        self.assertEqual((self.trip.date, self.trip.last_day), (date(2026, 12, 10), date(2026, 12, 13)))
        # A shoot before the rest: the trip starts with it, and takes its name
        self.client.post(self.add, self.brigantine("2026-12-08"))
        self.trip.refresh_from_db()
        self.assertEqual((self.trip.date, self.trip.short_name), (date(2026, 12, 8), "Brigantine, New Jersey"))

    def test_adding_it_twice_keeps_one(self):
        self.client.post(self.add, self.brigantine("2026-12-12"))
        response = self.client.post(self.add, self.brigantine("2026-12-12"), HTTP_ACCEPT="application/json")
        self.assertEqual(response.json(), {"added": True, "id": self.trip.pk, "url": self.trip.url})
        self.assertEqual(self.trip.shoots.count(), 2)

    def test_a_trip_stays_within_two_weeks(self):
        response = self.client.post(self.add, self.brigantine("2026-12-24"), HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("A trip can be up to 14 days", response.json()["error"])
        self.assertIn("that would make it 15", response.json()["error"])
        self.assertEqual(self.trip.shoots.count(), 1)
        self.client.post(self.add, self.brigantine("2026-12-23"))   # 14 days: fine
        self.assertEqual(self.trip.shoots.count(), 2)

    def test_needs_a_real_place_and_your_own_trip(self):
        self.assertEqual(self.client.post(self.add, {**self.brigantine("2026-12-12"), "lat": "95"}).status_code, 400)
        theirs = Trip.objects.plan(make_user("bo@example.com"), "Theirs", 1, 2, 5, date(2026, 12, 10))
        response = self.client.post(reverse("users:shoot_add", args=[theirs.pk]), self.brigantine("2026-12-12"))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(Shoot.objects.count(), 2)
        self.client.logout()
        response = self.client.post(self.add, self.brigantine("2026-12-12"))
        self.assertTrue(response["Location"].startswith("/accounts/login/"))

    def test_removing_a_shoot_and_keeping_the_last(self):
        self.client.post(self.add, self.brigantine("2026-12-13"))
        cape_may, brigantine = self.trip.shoots.all()
        delete = lambda s: reverse("users:shoot_delete", args=[self.trip.pk, s.pk])  # noqa: E731
        self.client.post(delete(cape_may))
        self.trip.refresh_from_db()
        self.assertEqual((self.trip.date, self.trip.end_date, self.trip.short_name),
                         (date(2026, 12, 13), None, "Brigantine, New Jersey"))
        response = self.client.post(delete(brigantine), follow=True)
        self.assertContains(response, "This is the trip&#x27;s only shoot.")
        self.assertEqual(self.trip.shoots.count(), 1)

    def test_changing_a_shoots_days_keeps_the_trip_within_two_weeks(self):
        self.client.post(self.add, self.brigantine("2026-12-13"))
        brigantine = self.trip.shoots.last()
        days = reverse("users:shoot_days", args=[self.trip.pk, brigantine.pk])
        response = self.client.post(days, {"first": "2026-12-20", "last": "2026-12-24"}, follow=True)
        self.assertContains(response, "that would make it 15. Nothing was changed.")
        self.client.post(days, {"first": "2026-12-20", "last": "2026-12-23"})
        self.trip.refresh_from_db()
        self.assertEqual((self.trip.date, self.trip.last_day), (date(2026, 12, 10), date(2026, 12, 23)))
