"""Photo ID's pages and calls: both pages with and without the models, the
bird finder and identify calls (sizes, formats, limits, CSRF), the sort
page's rank call, and the model files it downloads."""
import base64
import json
import re
import time
from datetime import date
from pathlib import Path
from unittest import mock

import numpy as np
from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from birds.tests.helpers import assert_inline_scripts_parse
from core.limits import store, visitor
from photo_id import views
from photo_id.services import ranking

from .fixtures import finder_output
from .helpers import DOWNY, GENERIC_AXES, VERSION, PhotoIdFolder, axis

PAGE = reverse("photo_id:identify")
FIND = reverse("photo_id:find")
IDENTIFY = reverse("photo_id:identify_photo")
RANK = reverse("photo_id:rank")
SORT = reverse("photo_id:sort")


def pixels(width, height, colour=(90, 120, 60)) -> bytes:
    """Raw RGB pixels, row by row, as the browser sends them."""
    return bytes(colour) * (width * height)


# A black 4 x 4 PNG: an image file, which the views no longer read
PNG_4 = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAADElEQVR42mNgIB0AAAA0AAFIo31vAAAAAElFTkSuQmCC")


def unit_summary() -> np.ndarray:
    """A photo summary of length 1 that's closest to Downy Woodpecker and to
    "a photo of a bird"."""
    v = axis(DOWNY) * 0.8 + axis(GENERIC_AXES[0]) * 0.6
    return (v / np.linalg.norm(v)).astype("<f4")


def b64(vector) -> str:
    return base64.b64encode(np.asarray(vector, dtype="<f4").tobytes()).decode()


class ViewTestCase(PhotoIdFolder, TestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        store.clear()
        self._photos = mock.patch.object(views, "get_taxon_profile", return_value={
            "photo_url": "https://example.org/b.jpg", "photo_credit": "© Ann Lee (CC BY)"})
        self._photos.start()
        self._rates = mock.patch.object(ranking, "get_local_rates", return_value={})
        self.rates = self._rates.start()

    def tearDown(self):
        self._rates.stop()
        self._photos.stop()
        super().tearDown()

    def post_image(self, url, body, content_type="application/octet-stream", **extra):
        return self.client.post(url, data=body, content_type=content_type, **extra)


class PageTests(ViewTestCase):
    def test_the_page_offers_a_photo_and_its_scripts_parse(self):
        response = self.client.get(PAGE)
        self.assertContains(response, "What bird is this?")
        self.assertContains(response, 'id="pid-drop"')
        self.assertContains(response, reverse("photo_id:sort"))
        self.assertContains(response, 'aria-current="page">Photo ID</a>', html=False)
        assert_inline_scripts_parse(self, response.content.decode())

    def test_without_the_models_the_page_says_photo_id_isnt_set_up(self):
        (self.folder / "manifest.json").unlink()
        response = self.client.get(PAGE)
        self.assertContains(response, "Photo ID isn't set up on this server")
        self.assertNotContains(response, 'id="pid-drop"')


def json_block(html: str, element_id: str):
    match = re.search(rf'<script id="{element_id}" type="application/json">(.*?)</script>', html, re.S)
    return json.loads(match.group(1))


class SortPageTests(ViewTestCase):
    def test_the_sort_page_offers_a_folder_and_its_scripts_parse(self):
        response = self.client.get(SORT)
        self.assertContains(response, "Sort a folder of photos by bird")
        self.assertContains(response, 'id="srt-pick"')
        html = response.content.decode()
        config = json_block(html, "srt-config")
        self.assertEqual(config["version"], VERSION)
        self.assertEqual(config["vision"], {"url": reverse("photo_id:model_file", args=["vision.onnx"]),
                                            "bytes": len(b"vision model")})
        self.assertEqual(config["detector"]["url"], reverse("photo_id:model_file", args=["detector.onnx"]))
        # Through static(), so production's hashed file names are used
        self.assertTrue(config["ort"]["wasm"].startswith("/static/vendor/onnxruntime-web-1.31.1/ort-wasm-simd-threaded.asyncify."))
        self.assertTrue(config["ort"]["wasm"].endswith(".wasm"))
        self.assertEqual(config["rankUrl"], RANK)
        self.assertEqual(config["ebirdUrl"], reverse("birds:species_ebird", args=["SCI"]))
        self.assertEqual(config["batch"], views.MAX_RANK_PHOTOS)
        self.assertFalse(config["signedIn"])
        self.assertIn(["Downy Woodpecker", "Dryobates pubescens"], json_block(html, "srt-birds"))
        assert_inline_scripts_parse(self, html)

    def test_the_sort_page_is_cross_origin_isolated_for_threads(self):
        response = self.client.get(SORT)
        self.assertEqual(response["Cross-Origin-Embedder-Policy"], "credentialless")
        self.assertEqual(response["Cross-Origin-Opener-Policy"], "same-origin")

    def test_the_vendored_runtime_keeps_no_source_map_comment(self):
        # Production's static files storage fails on a source map that isn't there
        folder = Path(settings.BASE_DIR) / "static" / "vendor" / "onnxruntime-web-1.31.1"
        for path in folder.glob("*.*js"):
            self.assertNotIn(b"sourceMappingURL", path.read_bytes(), path.name)

    def test_with_one_of_your_trips_it_saves_to_the_trips_recap(self):
        from users.models import Trip
        from users.tests.test_accounts import make_user
        user = make_user()
        trip = Trip.objects.plan(user=user, place_name="Cape May, New Jersey, United States", lat=38.9372, lon=-74.9651,
                                 radius=10, date=date(2027, 5, 14), end_date=date(2027, 5, 16))
        theirs = Trip.objects.plan(user=make_user("bo@example.com"), place_name="Duvall, Washington", lat=47.742,
                                   lon=-121.985, radius=5, date=date(2027, 1, 9))
        self.client.force_login(user)
        html = self.client.get(SORT + f"?trip={trip.pk}").content.decode()
        self.assertIn("Add a folder of photos to your trip recap", html)
        self.assertIn(f'href="{trip.url}#trip-recap">Your trip to Cape May, New Jersey</a>', html)
        self.assertIn("js/trip-recap.js", html)
        self.assertIn('id="srt-save"', html)
        shoot = trip.shoots.get()
        self.assertEqual(json_block(html, "srt-config")["trip"], {
            "name": "Cape May, New Jersey", "first": "2027-05-14", "last": "2027-05-16", "url": trip.url,
            "recapUrl": reverse("users:trip_photos", args=[trip.pk]),
            "shoots": [{"id": shoot.pk, "first": "2027-05-14", "last": "2027-05-16", "lat": 38.9, "lon": -75.0,
                        "at": [38.9372, -74.9651], "miles": 10}]})
        assert_inline_scripts_parse(self, html)
        # Someone else's trip, or none, or signed out: the plain sort
        for query in (f"?trip={theirs.pk}", "?trip=x", ""):
            with self.subTest(query):
                html = self.client.get(SORT + query).content.decode()
                self.assertIsNone(json_block(html, "srt-config")["trip"])
                self.assertIn("Sort a folder of photos by bird", html)
                self.assertNotIn('id="srt-save"', html)
        self.client.logout()
        self.assertIsNone(json_block(self.client.get(SORT + f"?trip={trip.pk}").content.decode(), "srt-config")["trip"])

    def test_without_the_models_the_sort_page_says_photo_id_isnt_set_up(self):
        (self.folder / "manifest.json").unlink()
        response = self.client.get(SORT)
        self.assertContains(response, "Photo ID isn't set up on this server")
        self.assertNotContains(response, 'id="srt-pick"')
        self.assertNotContains(response, "srt-config")


class FindTests(ViewTestCase):
    def test_birds_come_back_as_shares_of_the_copys_size(self):
        self.detector.output = finder_output()
        response = self.post_image(FIND + "?w=400&h=300", pixels(400, 300))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "private, no-store")
        birds = response.json()["birds"]
        self.assertEqual(len(birds), 2)
        self.assertEqual(birds[0], {"score": 0.72, "box": [0.17, 0.5133, 0.25, 0.5667]})

    def test_each_pixel_reaches_the_finder_where_it_was(self):
        body = bytearray(pixels(400, 300))
        body[(1 * 400 + 2) * 3:(1 * 400 + 2) * 3 + 3] = bytes([250, 10, 20])   # row 1, column 2
        self.assertEqual(self.post_image(FIND + "?w=400&h=300", bytes(body)).status_code, 200)
        images = self.detector.fed[0]["images"]   # blue, green, red, channels first
        self.assertEqual(list(images[0, :, 1, 2]), [20, 10, 250])
        self.assertEqual(list(images[0, :, 0, 0]), [60, 120, 90])

    def test_anything_but_the_right_number_of_pixels_is_refused(self):
        self.assertEqual(self.post_image(FIND + "?w=400&h=300", b"not a photo").status_code, 400)
        self.assertEqual(self.post_image(FIND + "?w=400&h=300", pixels(400, 299)).status_code, 400)
        self.assertEqual(self.post_image(FIND, pixels(400, 300)).status_code, 400)
        self.assertEqual(self.post_image(FIND + "?w=x&h=300", pixels(400, 300)).status_code, 400)
        self.assertEqual(self.post_image(FIND + "?w=700&h=20", pixels(700, 20)).status_code, 400)
        self.assertEqual(self.post_image(FIND + "?w=0&h=0", b"").status_code, 400)
        self.assertEqual(self.post_image(FIND + "?w=4&h=4", PNG_4, "image/png").status_code, 400)
        self.assertEqual(self.post_image(FIND, b"x" * (views.MAX_FIND_BYTES + 1)).status_code, 413)
        self.assertEqual(self.detector.fed, [])

    def test_a_640_pixel_square_fits(self):
        self.assertEqual(self.post_image(FIND + "?w=640&h=640", pixels(640, 640)).status_code, 200)

    def test_without_the_models_the_call_says_so(self):
        (self.folder / "manifest.json").unlink()
        self.assertEqual(self.post_image(FIND + "?w=400&h=300", pixels(400, 300)).status_code, 503)


class IdentifyTests(ViewTestCase):
    def test_the_likeliest_birds_with_their_pages_and_photos(self):
        response = self.post_image(IDENTIFY + "?date=2026-12-07&box=0.9", pixels(224, 224))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "private, no-store")
        data = response.json()
        self.assertEqual(data["verdict"], "sure")
        self.assertEqual(data["model"], VERSION)
        first = data["guesses"][0]
        self.assertEqual(first["common"], "Downy Woodpecker")
        self.assertEqual(first["url"], reverse("birds:species_detail", args=["Dryobates pubescens"]))
        self.assertEqual(first["ebird"], reverse("birds:species_ebird", args=["Dryobates pubescens"]))
        self.assertEqual(first["photo"], "https://example.org/b.jpg")
        self.assertEqual(first["photo_credit"], "© Ann Lee (CC BY)")
        self.assertEqual(self.vision.fed[0]["pixels"].shape, (1, 3, 224, 224))

    def test_the_sort_page_leaves_out_the_reference_photos(self):
        response = self.post_image(IDENTIFY + "?date=2026-12-07&box=0.9&refs=0", pixels(224, 224))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("photo", response.json()["guesses"][0])
        views.get_taxon_profile.assert_not_called()

    def test_the_place_is_rounded_to_about_10_km_again(self):
        self.post_image(IDENTIFY + "?lat=47.6789&lon=-122.0123&date=2026-12-07", pixels(224, 224))
        self.rates.assert_called_once_with(47.7, -122.0, ranking.RADIUS_KM, date(2026, 12, 7))

    def test_a_day_in_the_future_or_a_place_off_the_map_is_ignored(self):
        data = self.post_image(IDENTIFY + "?lat=47.6&lon=-122.0&date=2099-01-01", pixels(224, 224)).json()
        self.assertEqual(data["place"], "none")
        data = self.post_image(IDENTIFY + "?lat=95&lon=-122.0&date=2026-12-07", pixels(224, 224)).json()
        self.assertEqual(data["place"], "none")
        self.rates.assert_not_called()

    def test_only_the_framed_224_pixel_square_is_accepted(self):
        self.assertEqual(self.post_image(IDENTIFY, pixels(225, 224)).status_code, 413)
        self.assertEqual(self.post_image(IDENTIFY, pixels(223, 224)).status_code, 400)
        self.assertEqual(self.post_image(IDENTIFY, PNG_4, "image/png").status_code, 400)
        self.assertEqual(self.post_image(IDENTIFY, b"x" * (views.MAX_IDENTIFY_BYTES + 1)).status_code, 413)
        self.assertEqual(self.vision.fed, [])

    def test_a_busy_server_says_to_try_again(self):
        with mock.patch.object(views.model, "embed", side_effect=views.model.Busy):
            response = self.post_image(IDENTIFY, pixels(224, 224))
        self.assertEqual(response.status_code, 503)
        self.assertIn("busy", response.json()["error"])

    def test_photos_are_limited_per_hour(self):
        with self.settings(PHOTO_ID_HOURLY_LIMIT=2):
            self.assertEqual(self.post_image(FIND + "?w=400&h=300", pixels(400, 300)).status_code, 200)
            self.assertEqual(self.post_image(IDENTIFY, pixels(224, 224)).status_code, 200)
            response = self.post_image(IDENTIFY, pixels(224, 224))
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response["Cache-Control"], "no-store")

    def test_calls_need_the_pages_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.post(IDENTIFY, data=pixels(224, 224), content_type="application/octet-stream").status_code, 403)
        page = client.get(PAGE)
        token = page.cookies["csrftoken"].value
        response = client.post(IDENTIFY, data=pixels(224, 224), content_type="application/octet-stream", HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 200)


class ClientAddressTests(TestCase):
    def request(self, forwarded=None):
        extra = {"REMOTE_ADDR": "10.0.0.9"}
        if forwarded:
            extra["HTTP_X_FORWARDED_FOR"] = forwarded
        request = RequestFactory().post("/", **extra)
        request.user = AnonymousUser()
        return request

    def test_with_no_proxy_the_forwarded_header_is_ignored(self):
        with self.settings(TRUSTED_PROXY_HOPS=0):
            self.assertEqual(visitor(self.request("6.6.6.6")), "ip10.0.0.9")

    def test_behind_one_proxy_the_address_it_added_counts(self):
        with self.settings(TRUSTED_PROXY_HOPS=1):
            # Whatever the visitor sent comes first; the proxy adds the real address last
            self.assertEqual(visitor(self.request("6.6.6.6, 203.0.113.7")), "ip203.0.113.7")
            self.assertEqual(visitor(self.request()), "ip10.0.0.9")

    def test_fewer_addresses_than_proxies_falls_back_to_the_connection(self):
        with self.settings(TRUSTED_PROXY_HOPS=2):
            self.assertEqual(visitor(self.request("203.0.113.7")), "ip10.0.0.9")

    def test_a_port_the_proxy_adds_is_dropped(self):
        # Azure App Service adds the visitor's port, a new one on each connection;
        # with it kept, every connection would get a fresh hourly limit
        with self.settings(TRUSTED_PROXY_HOPS=1):
            self.assertEqual(visitor(self.request("203.0.113.7:54321")), "ip203.0.113.7")
            self.assertEqual(visitor(self.request("203.0.113.7:61000")), "ip203.0.113.7")
            self.assertEqual(visitor(self.request("[2001:db8::1]:443")), "ip2001:db8::")
            self.assertEqual(visitor(self.request("2001:db8::1")), "ip2001:db8::")

    def test_an_entry_that_isnt_an_address_counts_as_the_connection(self):
        with self.settings(TRUSTED_PROXY_HOPS=1):
            self.assertEqual(visitor(self.request("6.6.6.6, not-an-address")), "ip10.0.0.9")

    def test_sign_in_limits_also_drop_the_port(self):
        # allauth reads the same header (ALLAUTH_TRUSTED_PROXY_COUNT follows
        # TRUSTED_PROXY_HOPS) and must cope with Azure's port too, or refuse sign-ins
        from allauth.account.adapter import get_adapter
        with self.settings(ALLAUTH_TRUSTED_PROXY_COUNT=1):
            self.assertEqual(get_adapter().get_client_ip(self.request("6.6.6.6, 203.0.113.7:54321")), "203.0.113.7")


class RankTests(ViewTestCase):
    def rank(self, photos, version=VERSION):
        return self.client.post(RANK, data={"model": version, "photos": photos}, content_type="application/json")

    def photo(self, **fields):
        return {"id": "p1", "embedding": b64(unit_summary()), "box": 0.9, "lat": 47.61, "lon": -122.33,
                "date": "2026-12-07", **fields}

    def test_summaries_are_ranked_like_one_photo(self):
        response = self.rank([self.photo(), self.photo(id="p2", box=None)])
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["model"], VERSION)
        self.assertEqual([r["id"] for r in data["results"]], ["p1", "p2"])
        self.assertEqual(data["results"][0]["guesses"][0]["common"], "Downy Woodpecker")
        self.assertTrue(data["results"][0]["found_bird"])
        self.assertFalse(data["results"][1]["found_bird"])
        self.assertNotIn("photo", data["results"][0]["guesses"][0])   # the sort page shows the person's own photos
        self.rates.assert_called_with(47.6, -122.3, ranking.RADIUS_KM, date(2026, 12, 7))

    def test_a_different_model_means_reload(self):
        response = self.rank([self.photo()], version="older")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["model"], VERSION)

    def test_summaries_must_be_768_numbers_of_length_1(self):
        short = b64(unit_summary()[:767])
        long_ = b64(unit_summary() * 2)
        nan = unit_summary().copy()
        nan[3] = np.nan
        for embedding in (short, long_, b64(nan), "@@not base64@@"):
            self.assertEqual(self.rank([self.photo(embedding=embedding)]).status_code, 400, embedding[:20])

    def test_1_to_25_photos_at_a_time(self):
        self.assertEqual(self.rank([]).status_code, 400)
        self.assertEqual(self.rank([self.photo()] * 26).status_code, 400)
        self.assertEqual(self.rank("all of them").status_code, 400)
        self.assertEqual(self.client.post(RANK, data="{not json", content_type="application/json").status_code, 400)
        big = self.client.post(RANK, data="x" * (views.MAX_RANK_BYTES + 1), content_type="application/json")
        self.assertEqual(big.status_code, 413)

    def test_summaries_are_limited_per_hour(self):
        with self.settings(PHOTO_ID_RANK_HOURLY_LIMIT=3):
            self.assertEqual(self.rank([self.photo(), self.photo()]).status_code, 200)
            self.assertEqual(self.rank([self.photo(), self.photo()]).status_code, 429)


class ModelFileTests(ViewTestCase):
    def test_the_browsers_model_files_are_served_to_keep(self):
        response = self.client.get(reverse("photo_id:model_file", args=["vision.onnx"]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"vision model")
        self.assertEqual(response["Cache-Control"], "public, max-age=31536000, immutable")
        self.assertEqual(response["Content-Type"], "application/octet-stream")
        response.close()

    @override_settings(LEBIRD_MONTHLY_GB=1)
    def test_the_big_one_stops_near_the_months_ceiling(self):
        store.set(time.strftime("sent:%Y-%m", time.gmtime()), 8 * 10 ** 8)
        refused = self.client.get(reverse("photo_id:model_file", args=["vision.onnx"]))
        self.assertEqual((refused.status_code, refused["Cache-Control"]), (429, "no-store"))
        self.assertIn("Choose “On the LeBird server” instead", refused.json()["error"])
        self.assertContains(self.client.get(SORT), "On the LeBird server")   # as the message calls it
        finder = self.client.get(reverse("photo_id:model_file", args=["detector.onnx"]))
        self.assertEqual(finder.status_code, 200)   # that way of sorting needs this one
        finder.close()

    def test_nothing_else_in_the_folder_is_served(self):
        for name in ("labels.json", "manifest.json", "text.npy", "elsewhere.onnx"):
            self.assertEqual(self.client.get(reverse("photo_id:model_file", args=[name])).status_code, 404, name)
        self.assertEqual(self.client.get("/photo-id/model/..%2Fmanifest.json").status_code, 404)
