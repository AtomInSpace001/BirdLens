"""A trip in a calendar app: the file, and the private link to it."""
import re
from datetime import UTC, date, datetime, timedelta

from django.test import SimpleTestCase, TestCase
from django.urls import resolve, reverse

from users import calendar
from users.models import Shoot, Trip
from users.tests.test_accounts import make_user

DUVALL = ("Duvall, King County, Washington, United States", 47.742, -121.985)


def read(ics: str) -> list[dict]:
    """The file's events as {name: value}, as a calendar app reads them."""
    lines = re.sub(r"\r\n[ \t]", "", ics).split("\r\n")
    events, reminder = [], False
    for line in lines:
        name, _, value = line.partition(":")
        if line == "BEGIN:VEVENT":
            events.append({})
        elif line in ("BEGIN:VALARM", "END:VALARM"):
            reminder = not reminder
        elif events:
            events[-1].setdefault(f"ALARM-{name}" if reminder else name, value)
    return events


def moment(value: str) -> datetime:
    return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)


class CalendarMixin:
    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client.force_login(self.user)
        self.trip = Trip.objects.plan(self.user, *DUVALL, 2, date(2027, 1, 9), date(2027, 1, 10))
        self.file_url = reverse("users:trip_calendar", args=[self.trip.pk])

    def events(self, url=None):
        response = self.client.get(url or self.file_url)
        self.assertEqual(response.status_code, 200)
        return read(response.content.decode())


class FileTests(CalendarMixin, TestCase):
    def test_an_event_for_each_morning_and_evening_at_the_right_time(self):
        events = self.events()
        self.assertEqual([e["SUMMARY"] for e in events], ["Morning shoot: Duvall\\, King County",
                                                          "Evening shoot: Duvall\\, King County"] * 2)
        # By NOAA's solar calculator: first light 7:20 AM and dark by 5:11 PM, UTC-8
        morning, evening = events[:2]
        for value, known in ((morning["DTSTART"], datetime(2027, 1, 9, 15, 20, tzinfo=UTC)),
                             (evening["DTEND"], datetime(2027, 1, 10, 1, 11, tzinfo=UTC))):
            self.assertLess(abs(moment(value) - known), timedelta(minutes=3))
        self.assertLess(moment(morning["DTEND"]), moment(evening["DTSTART"]))
        self.assertRegex(morning["DESCRIPTION"], r"^First light 7:\d\d AM\\, sunrise 7:\d\d AM\\, golden until \d+:\d\d AM\.\\nWithin 2 miles\.")
        self.assertRegex(evening["DESCRIPTION"], r"^Golden from \d+:\d\d PM\\, sunset 4:\d\d PM\\, dark by 5:\d\d PM\.")
        self.assertEqual(morning["GEO"], "47.742000;-121.985000")
        self.assertEqual(morning["ALARM-TRIGGER"], "-PT1H")
        self.assertEqual(morning["URL"], f"http://testserver{self.trip.url}")

    def test_summer_time_counts(self):
        self.trip.shoots.update(date=date(2027, 7, 1), end_date=None)
        dawn = moment(self.events()[0]["DTSTART"])   # NOAA: 4:33 AM, UTC-7
        self.assertLess(abs(dawn - datetime(2027, 7, 1, 11, 33, tzinfo=UTC)), timedelta(minutes=3))

    def test_only_the_outings_each_shoot_is_for_in_order(self):
        self.trip.shoots.update(outings=Shoot.EVENINGS, end_date=None)
        Shoot.objects.create(trip=self.trip, place_name="Carnation", lat=47.65, lon=-121.91, radius=5,
                             date=date(2027, 1, 9), outings=Shoot.MORNINGS)
        self.assertEqual([e["SUMMARY"] for e in self.events()], ["Morning shoot: Carnation", "Evening shoot: Duvall\\, King County"])

    def test_a_later_copy_replaces_the_first(self):
        first, again = self.events(), self.events()
        self.assertEqual([e["UID"] for e in first], [e["UID"] for e in again])
        self.assertEqual(len({e["UID"] for e in first}), 4)
        Trip.objects.update(created_at=self.trip.created_at - timedelta(hours=1))   # as if an hour had gone by
        self.assertGreater(int(self.events()[0]["SEQUENCE"]), int(first[0]["SEQUENCE"]))

    def test_its_the_owners_only(self):
        self.client.logout()
        self.assertRedirects(self.client.get(self.file_url), f"{reverse('account_login')}?next={self.file_url}",
                             fetch_redirect_response=False)
        self.client.force_login(make_user("other@example.com"))
        self.assertEqual(self.client.get(self.file_url).status_code, 404)

    def test_its_named_for_the_trip_and_never_kept(self):
        response = self.client.get(self.file_url)
        self.assertEqual(response["Content-Type"], "text/calendar; charset=utf-8")
        self.assertEqual(response["Content-Disposition"], 'inline; filename="lebird-duvall-2027-01-09.ics"')
        self.assertIn("no-store", response["Cache-Control"])


class LinkTests(CalendarMixin, TestCase):
    def press(self, do):
        response = self.client.post(reverse("users:trip_calendar_link", args=[self.trip.pk]), {"do": do})
        self.assertRedirects(response, self.trip.url + "#trip-calendar", fetch_redirect_response=False)
        self.trip.refresh_from_db()
        return self.trip.calendar_token and reverse("trip_calendar_feed", args=[self.trip.calendar_token])

    def status(self, url):
        return self.client_class().get(url).status_code   # signed out, as a calendar app is

    def test_none_until_its_made(self):
        self.assertIsNone(self.trip.calendar_token)
        page = self.client.get(self.trip.url)
        self.assertContains(page, "Make a calendar link")
        self.assertNotContains(page, "webcal:")
        for guess in ("None", "0", "a" * 32):
            self.assertEqual(self.status(reverse("trip_calendar_feed", args=[guess])), 404)

    def test_anyone_with_the_link_gets_the_trip(self):
        url = self.press("make")
        response = self.client_class().get(url)
        self.assertEqual([e["UID"] for e in read(response.content.decode())], [e["UID"] for e in self.events()])
        self.assertEqual(response["Cache-Control"], "private, max-age=900")
        self.assertEqual(response["X-Robots-Tag"], "noindex, nofollow")
        self.assertNotIn(self.user.email, response.content.decode())
        page = self.client.get(self.trip.url)
        self.assertContains(page, f'href="webcal://testserver{url}"')
        self.assertContains(page, f'value="http://testserver{url}"')

    def test_a_new_link_or_stopping_it_ends_the_old_one(self):
        first = self.press("make")
        second = self.press("make")
        self.assertEqual((self.status(first), self.status(second)), (404, 200))
        self.assertIsNone(self.press("stop"))
        self.assertEqual(self.status(second), 404)

    def test_deleting_the_trip_ends_it(self):
        url = self.press("make")
        self.trip.delete()
        self.assertEqual(self.status(url), 404)

    def test_only_the_owner_makes_or_stops_it(self):
        url = self.press("make")
        self.client.force_login(make_user("other@example.com"))
        response = self.client.post(reverse("users:trip_calendar_link", args=[self.trip.pk]), {"do": "stop"})
        self.assertEqual((response.status_code, self.status(url)), (404, 200))

    def test_a_past_trips_link_can_still_be_stopped(self):
        self.trip.shoots.update(date=date(2026, 1, 9), end_date=None)
        self.trip.refresh_span()
        self.assertNotContains(self.client.get(self.trip.url), "trip-calendar")
        self.press("make")
        page = self.client.get(self.trip.url)
        self.assertContains(page, "Stop the link")
        self.assertNotContains(page, "Make a new link")

    def test_google_calendar_may_read_it_and_a_script_not_too_often(self):
        # Google Calendar won't open an address robots.txt keeps out
        robots = self.client.get("/robots.txt").content.decode()
        self.assertNotIn("/calendar", robots)
        self.assertTrue(resolve(reverse("trip_calendar_feed", args=["x"])).func.is_limited)


class NorthTests(SimpleTestCase):
    def windows(self, lat, lon, day):
        from birds.services.solar import get_sun_times
        mins = get_sun_times(lat, lon, day)["_mins"]
        return calendar._window("morning", mins), calendar._window("evening", mins)

    def test_no_events_where_the_sun_doesnt_rise_or_set(self):
        self.assertEqual(self.windows(71.29, -156.79, date(2027, 6, 21)), (None, None))   # Utqiagvik's midnight sun

    def test_a_night_that_never_gets_dark_starts_at_sunrise_and_ends_at_sunset(self):
        morning, evening = self.windows(64.84, -147.72, date(2027, 6, 21))   # Fairbanks
        self.assertTrue(morning[2].startswith("Sunrise "), morning)
        self.assertLess(morning[0], morning[1])
        self.assertGreater(evening[1], 1440)   # after midnight, so the next day
        self.assertNotIn("dark by", evening[2])

    def test_a_sun_that_stays_low_is_golden_until_noon_and_from_it(self):
        morning, evening = self.windows(64.84, -147.72, date(2027, 12, 21))
        self.assertEqual(morning[1], evening[0])
        self.assertLess(morning[0], morning[1])
        self.assertLess(evening[0], evening[1])


class FormatTests(SimpleTestCase):
    def written(self, **more):
        event = {"uid": "a@lebird", "start": datetime(2027, 1, 9, 15, tzinfo=UTC), "end": datetime(2027, 1, 9, 17, tzinfo=UTC),
                 "summary": "Morning shoot: Duvall", "place": "Duvall", "lat": 47.7, "lon": -121.9, "notes": "Golden.",
                 "url": "https://example.org/trip/", **more}
        return calendar.ics("Trip", [event], made=datetime(2027, 1, 1, tzinfo=UTC), version=3)

    def test_lines_end_and_fold_as_the_standard_says(self):
        place = "Parque Nacional Volcán Poás, Señal Ñandú, " * 6
        text = self.written(place=place)
        self.assertTrue(text.endswith("END:VCALENDAR\r\n"))
        self.assertNotIn("\n", text.replace("\r\n", ""))
        self.assertTrue(all(len(line.encode()) <= 75 for line in text.split("\r\n")))
        self.assertEqual(read(text)[0]["LOCATION"], place.replace(",", "\\,"))

    def test_text_cannot_add_lines_of_its_own(self):
        event = read(self.written(summary="A; B, C\\D\r\nX-EVIL:1\x07", notes="One\nTwo"))[0]
        self.assertEqual(event["SUMMARY"], "A\\; B\\, C\\\\D\\nX-EVIL:1")
        self.assertEqual(event["DESCRIPTION"], "One\\nTwo")
        self.assertNotIn("X-EVIL", event)
