"""Saving a search as a trip."""
from datetime import date

from django.test import TestCase
from django.urls import reverse

from birds.tests.helpers import StubbedSourcesMixin
from users.models import Trip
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
        self.assertEqual((trip.lat, trip.lon, trip.radius, trip.date), (38.93, -74.92, 5, date(2026, 12, 10)))
        self.assertEqual(trip.short_name, "Cape May, New Jersey")
        self.assertEqual(trip.results_url, RESULTS)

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
        mine = Trip.objects.create(user=self.user, place_name="Mine", lat=1, lon=2, radius=5, date="2026-12-10")
        theirs = Trip.objects.create(user=make_user("bo@example.com"), place_name="Theirs", lat=1, lon=2,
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
        self.assertContains(response, ">Save trip</button>")

    def test_a_saved_trip_leads_to_its_plan(self):
        user = make_user()
        trip = Trip.objects.create(user=user, place_name="Cape May", lat=38.93, lon=-74.92, radius=5, date="2026-12-10")
        self.client.force_login(user)
        response = self.client.get(RESULTS)
        self.assertContains(response, f'href="{trip.url}"')
        self.assertContains(response, "Open your trip plan</a>")
        self.assertNotContains(response, ">Save trip</button>")
