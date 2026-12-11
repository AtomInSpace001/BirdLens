"""Place history that follows a signed-in person between devices."""
import json
from datetime import datetime, timezone

from django.test import Client, TestCase
from django.urls import reverse

from birds.tests.helpers import assert_inline_scripts_parse
from users import places
from users.models import PlaceSearch
from users.tests.test_accounts import make_user

URL = reverse("users:places")
DEC_1 = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp() * 1000)
DEC_5 = int(datetime(2026, 12, 5, tzinfo=timezone.utc).timestamp() * 1000)


def entry(name="Purdue University", lat=40.42, lon=-86.92, count=1, last=DEC_1, **extra):
    return {"name": name, "lat": lat, "lon": lon, "count": count, "last": last, **extra}


class MergeTests(TestCase):
    def setUp(self):
        self.user = make_user()

    def test_a_browsers_places_join_the_account(self):
        merged = places.merge(self.user, [entry(radius=2, date="2026-12-10")])
        self.assertEqual(merged, [{"name": "Purdue University", "lat": 40.42, "lon": -86.92, "count": 1,
                                   "last": DEC_1, "radius": 2, "date": "2026-12-10"}])

    def test_sending_the_same_list_again_changes_nothing(self):
        places.merge(self.user, [entry(count=3)])
        places.merge(self.user, [entry(count=3)])
        self.assertEqual(PlaceSearch.objects.get().count, 3)

    def test_two_devices_keep_the_larger_count_and_the_latest_search(self):
        places.merge(self.user, [entry(count=4, last=DEC_1, radius=5)])
        places.merge(self.user, [entry(count=2, last=DEC_5, lat=40.43, radius=None)])
        place = PlaceSearch.objects.get()
        self.assertEqual((place.count, place.lat, place.radius), (4, 40.43, 5))
        self.assertEqual(int(place.last_used.timestamp() * 1000), DEC_5)

    def test_an_older_search_never_moves_a_place(self):
        places.merge(self.user, [entry(last=DEC_5, lat=40.43)])
        places.merge(self.user, [entry(last=DEC_1, lat=10.0)])
        self.assertEqual(PlaceSearch.objects.get().lat, 40.43)

    def test_my_location_stays_on_its_device(self):
        places.merge(self.user, [entry(name="My location", lat=40.0, lon=-86.0)])
        self.assertFalse(PlaceSearch.objects.exists())

    def test_broken_entries_are_skipped(self):
        bad = [
            "Purdue", None, entry(name=""), entry(name="x" * 301), entry(lat=95), entry(lon="east"),
            entry(last="yesterday"), entry(last=0), {"lat": 1, "lon": 2, "last": DEC_1},
        ]
        places.merge(self.user, bad + [entry(name="Celery Bog")])
        self.assertEqual(list(PlaceSearch.objects.values_list("name", flat=True)), ["Celery Bog"])

    def test_a_cleared_history_stays_cleared(self):
        self.user.places_cleared_at = datetime(2026, 12, 3, tzinfo=timezone.utc)
        places.merge(self.user, [entry(name="Before", last=DEC_1), entry(name="After", last=DEC_5)])
        self.assertEqual(list(PlaceSearch.objects.values_list("name", flat=True)), ["After"])

    def test_keeps_the_ten_latest_then_the_most_searched(self):
        recent = [entry(name=f"Recent {i}", last=DEC_5 + i, count=1) for i in range(10)]
        older = [entry(name=f"Older {i}", last=DEC_1 + i, count=i + 1) for i in range(25)]
        places.merge(self.user, recent + older)
        kept = set(PlaceSearch.objects.values_list("name", flat=True))
        self.assertEqual(len(kept), places.MAX_PLACES)
        self.assertTrue({f"Recent {i}" for i in range(10)} <= kept)
        self.assertIn("Older 24", kept)
        self.assertNotIn("Older 0", kept)

    def test_another_persons_places_are_their_own(self):
        places.merge(self.user, [entry()])
        self.assertEqual(places.merge(make_user("bo@example.com"), []), [])


class SyncEndpointTests(TestCase):
    def test_signed_out_there_is_nothing_to_sync(self):
        response = self.client.post(URL, json.dumps({"places": [entry()]}), content_type="application/json")
        self.assertEqual(response.json(), {"signed_in": False, "places": []})
        self.assertFalse(PlaceSearch.objects.exists())

    def test_signed_in_the_account_list_comes_back(self):
        self.client.force_login(make_user())
        response = self.client.post(URL, json.dumps({"places": [entry()]}), content_type="application/json")
        self.assertEqual([p["name"] for p in response.json()["places"]], ["Purdue University"])
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(self.client.get(URL).json()["places"][0]["name"], "Purdue University")

    def test_needs_json(self):
        self.client.force_login(make_user())
        self.assertEqual(self.client.post(URL, "places=1", content_type="text/plain").status_code, 400)

    def test_needs_the_pages_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(make_user())
        response = client.post(URL, json.dumps({"places": [entry()]}), content_type="application/json")
        self.assertEqual(response.status_code, 403)

    def test_clearing_forgets_every_place(self):
        user = make_user()
        places.merge(user, [entry()])
        self.client.force_login(user)
        response = self.client.post(reverse("users:places_clear"))
        self.assertRedirects(response, reverse("users:account") + "#places", fetch_redirect_response=False)
        self.assertFalse(PlaceSearch.objects.exists())
        user.refresh_from_db()
        self.assertIsNotNone(user.places_cleared_at)


class PlaceSearchPagesTests(TestCase):
    """The planner and the map share the place search, which syncs when signed in."""

    def test_signed_in_pages_sync_and_redraw(self):
        self.client.force_login(make_user())
        for url in ("/", "/map/"):
            with self.subTest(url):
                response = self.client.get(url)
                self.assertContains(response, f'var SYNC_URL = "{URL}"')
                self.assertContains(response, "Places.onChange(")
                assert_inline_scripts_parse(self, response.content.decode())

    def test_signed_out_pages_dont(self):
        self.assertContains(self.client.get("/"), "var SYNC_URL = null")
