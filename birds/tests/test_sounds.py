"""Recordings for the species page: xeno-canto first, iNaturalist without a key."""
import json
from unittest import mock

import requests
from django.test import SimpleTestCase, override_settings

from birds.services import sounds
from birds.services.sounds import get_sounds
from core import lookups
from core.testing import fake_response

SECRET = "xc-secret-key"


def xc(id, type, q="A", length="0:30", **extra):
    return {
        "id": str(id), "type": type, "q": q, "length": length,
        "file": f"https://xeno-canto.org/{id}/download", "url": f"https://xeno-canto.org/{id}",
        "rec": "Ann Recordist", "loc": "Cape May", "cnt": "United States",
        "lic": "//creativecommons.org/licenses/by-nc-sa/4.0/", **extra,
    }


def inat(id, licence="cc-by-nc", file=True):
    return {
        "id": id, "uri": f"https://www.inaturalist.org/observations/{id}",
        "place_guess": "Tippecanoe County, IN", "user": {"login": "birder", "name": "Bea Birder"},
        "sounds": [{"file_url": f"https://static.inaturalist.org/sounds/{id}.m4a" if file else None,
                    "license_code": licence}],
    }


class SoundsTestCase(SimpleTestCase):
    def setUp(self):
        sounds._lookups.clear()
        self.addCleanup(sounds._lookups.clear)
        self.xeno_canto = {"us": [], "anywhere": []}
        self.inaturalist = {"us": [], "anywhere": []}
        self.calls = []
        patcher = mock.patch.object(lookups.requests, "get", side_effect=self.fake_get)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_get(self, url, params=None, headers=None, timeout=None, stream=False):
        self.calls.append((url, dict(params or {})))
        if url == sounds.XENO_CANTO_URL:
            if isinstance(self.xeno_canto, Exception):
                raise self.xeno_canto
            where = "us" if "cnt:" in params["query"] else "anywhere"
            return fake_response({"recordings": self.xeno_canto[where]})
        if url == sounds.INAT_OBSERVATIONS_URL:
            where = "us" if "place_id" in params else "anywhere"
            return fake_response({"results": self.inaturalist[where]})
        raise AssertionError(f"Unexpected request to {url}")


@override_settings(XENO_CANTO_API_KEY=SECRET)
class XenoCantoTests(SoundsTestCase):
    def test_best_song_then_best_call_then_the_next_best(self):
        self.xeno_canto["us"] = [
            xc(1, "call", q="B"),
            xc(2, "song", q="B"),
            xc(3, "song", q="A"),
            xc(4, "flight call", q="A"),
            xc(5, "song", q="A", length="0:20"),
        ]
        result = get_sounds("Buteo platypterus")
        self.assertEqual(result["source"], "xeno-canto")
        # A beats B; between two A songs the newer (higher id) wins
        self.assertEqual([s["catalogue"] for s in result["sounds"]], ["XC5", "XC4", "XC3"])
        self.assertEqual([s["label"] for s in result["sounds"]], ["Song", "Flight call", "Song"])

    def test_long_recordings_rank_below_short_ones(self):
        self.xeno_canto["us"] = [xc(9, "song", length="4:08"), xc(1, "song", length="0:45"), xc(2, "call")]
        self.assertEqual(get_sounds("Junco hyemalis")["sounds"][0]["catalogue"], "XC1")

    def test_credits_and_licence(self):
        self.xeno_canto["us"] = [xc(7, "song"), xc(8, "call"), xc(9, "call")]
        sound = get_sounds("Junco hyemalis")["sounds"][0]
        self.assertEqual(sound["recordist"], "Ann Recordist")
        self.assertEqual(sound["place"], "Cape May, United States")
        self.assertEqual(sound["page"], "https://xeno-canto.org/7")
        self.assertEqual(sound["licence"], "CC BY-NC-SA 4.0")
        self.assertEqual(sound["licence_url"], "https://creativecommons.org/licenses/by-nc-sa/4.0/")

    def test_asks_for_good_us_recordings_then_anywhere(self):
        self.xeno_canto["us"] = [xc(1, "song")]
        self.xeno_canto["anywhere"] = [xc(1, "song"), xc(2, "call")]
        result = get_sounds("Junco hyemalis")
        self.assertEqual([s["catalogue"] for s in result["sounds"]], ["XC1", "XC2"])
        queries = [params["query"] for url, params in self.calls]
        self.assertEqual(queries, ['sp:"Junco hyemalis" q:">C" cnt:"United States"',
                                   'sp:"Junco hyemalis" q:">C"'])

    def test_skips_recordings_without_a_file_or_still_in_question(self):
        self.xeno_canto["us"] = [xc(1, "song", file=""), xc(2, "song", status="mysterious"), xc(3, "call")]
        self.assertEqual([s["catalogue"] for s in get_sounds("Junco hyemalis")["sounds"]], ["XC3"])

    def test_the_key_never_reaches_the_answer(self):
        self.xeno_canto["us"] = [xc(1, "song"), xc(2, "call"), xc(3, "call")]
        result = get_sounds("Junco hyemalis")
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertEqual(self.calls[0][1]["key"], SECRET)

    def test_falls_back_to_inaturalist_when_xeno_canto_fails(self):
        self.xeno_canto = requests.ConnectionError("down")
        self.inaturalist["us"] = [inat(1), inat(2), inat(3)]
        with self.assertLogs("core.lookups", "WARNING"):
            result = get_sounds("Junco hyemalis")
        self.assertEqual(result["source"], "iNaturalist")
        self.assertEqual(len(result["sounds"]), 3)

    def test_falls_back_to_inaturalist_when_xeno_canto_has_nothing(self):
        self.inaturalist["us"] = [inat(1)]
        self.assertEqual(get_sounds("Junco hyemalis")["source"], "iNaturalist")


@override_settings(XENO_CANTO_API_KEY="")
class INaturalistTests(SoundsTestCase):
    def test_without_a_key_xeno_canto_is_never_asked(self):
        self.inaturalist["us"] = [inat(1), inat(2), inat(3)]
        result = get_sounds("Junco hyemalis")
        self.assertEqual(result["source"], "iNaturalist")
        self.assertFalse(any(url == sounds.XENO_CANTO_URL for url, _ in self.calls))

    def test_credits_and_licence(self):
        self.inaturalist["us"] = [inat(11, licence="cc0"), inat(12), inat(13)]
        first, second, _ = get_sounds("Junco hyemalis")["sounds"]
        self.assertEqual(first["label"], "Recording")
        self.assertEqual(first["recordist"], "Bea Birder")
        self.assertEqual(first["place"], "Tippecanoe County, IN")
        self.assertEqual(first["page"], "https://www.inaturalist.org/observations/11")
        self.assertEqual(first["licence"], "CC0")
        self.assertEqual(second["licence"], "CC BY-NC")
        self.assertEqual(first["licence_url"], "https://creativecommons.org/publicdomain/zero/1.0/")
        self.assertEqual(second["licence_url"], "https://creativecommons.org/licenses/by-nc/4.0/")

    def test_skips_sounds_without_a_file_or_open_licence(self):
        self.inaturalist["us"] = [inat(1, file=False), inat(2, licence=None), inat(3)]
        self.assertEqual([s["catalogue"] for s in get_sounds("Junco hyemalis")["sounds"]], ["iNaturalist 3"])

    def test_tops_up_from_outside_the_us_without_repeats(self):
        self.inaturalist["us"] = [inat(1)]
        self.inaturalist["anywhere"] = [inat(1), inat(2), inat(3), inat(4)]
        catalogue = [s["catalogue"] for s in get_sounds("Junco hyemalis")["sounds"]]
        self.assertEqual(catalogue, ["iNaturalist 1", "iNaturalist 2", "iNaturalist 3"])

    def test_no_recordings_anywhere_returns_none(self):
        self.assertIsNone(get_sounds("Junco hyemalis"))

    def test_failures_return_none_and_pause_before_asking_again(self):
        with (mock.patch.object(lookups.requests, "get", side_effect=requests.Timeout("slow")) as get,
              self.assertLogs("core.lookups", "WARNING") as logs):
            self.assertIsNone(get_sounds("Junco hyemalis"))
            self.assertIsNone(get_sounds("Junco hyemalis"))
        self.assertEqual(get.call_count, 1)
        self.assertEqual(len(logs.records), 1)

    def test_answers_are_kept(self):
        self.inaturalist["us"] = [inat(1), inat(2), inat(3)]
        get_sounds("Junco hyemalis")
        get_sounds("Junco hyemalis")
        self.assertEqual(len(self.calls), 1)
