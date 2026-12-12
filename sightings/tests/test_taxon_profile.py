"""A bird's iNaturalist name, photo and links, for its page without a search."""
from unittest import mock

import requests
from django.test import SimpleTestCase

from sightings.services import inaturalist
from sightings.services.inaturalist import get_taxon_profile, photo_credit


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


def taxon(name, iconic="Aves", **extra):
    return {"id": 5212, "name": name, "iconic_taxon_name": iconic, "preferred_common_name": "Red-tailed Hawk",
            "default_photo": {"medium_url": "https://example.org/medium.jpg",
                              "attribution": "(c) Ann Lee, some rights reserved (CC BY-NC)"},
            "wikipedia_url": "https://en.wikipedia.org/wiki/Red-tailed_hawk", **extra}


class TaxonProfileTests(SimpleTestCase):
    def setUp(self):
        inaturalist._taxa.clear()
        self.addCleanup(inaturalist._taxa.clear)

    def lookup(self, *results, sci="Buteo jamaicensis"):
        with mock.patch.object(inaturalist.requests, "get", return_value=FakeResponse({"results": list(results)})) as get:
            answer = get_taxon_profile(sci)
        self.params = get.call_args.kwargs["params"]
        return answer

    def test_finds_the_bird_by_its_exact_name(self):
        answer = self.lookup(taxon("Buteo jamaicensis calurus"), taxon("Buteo jamaicensis"))
        self.assertEqual(answer, {"taxon_id": 5212, "common_name": "Red-tailed Hawk",
                                  "photo_url": "https://example.org/medium.jpg",
                                  "photo_credit": "\u00a9 Ann Lee (CC BY-NC)",
                                  "wikipedia_url": "https://en.wikipedia.org/wiki/Red-tailed_hawk"})
        self.assertEqual(self.params["q"], "Buteo jamaicensis")

    def test_only_birds_count(self):
        self.assertIsNone(self.lookup(taxon("Buteo jamaicensis", iconic="Insecta")))

    def test_no_match_gives_nothing(self):
        self.assertIsNone(self.lookup(taxon("Buteo lineatus")))

    def test_a_bird_without_a_photo_still_has_a_name(self):
        answer = self.lookup(taxon("Buteo jamaicensis", default_photo=None))
        self.assertEqual((answer["photo_url"], answer["photo_credit"]), ("", ""))
        self.assertEqual(answer["common_name"], "Red-tailed Hawk")

    def test_credits_are_short_and_keep_the_licence(self):
        for attribution, credit in (
            ("(c) Ann Lee, all rights reserved", "\u00a9 Ann Lee"),
            ("(c) Ann Lee, some rights reserved (CC BY-NC), uploaded by Ann Lee", "\u00a9 Ann Lee (CC BY-NC)"),
            ("Ann Lee, no rights reserved (CC0)", "Ann Lee, no rights reserved (CC0)"),
            ("no rights reserved, uploaded by Ann Lee", "no rights reserved, uploaded by Ann Lee"),
            (None, ""),
        ):
            with self.subTest(attribution):
                self.assertEqual(photo_credit(attribution), credit)

    def test_answers_are_kept_and_failures_give_nothing(self):
        self.lookup(taxon("Buteo jamaicensis"))
        with mock.patch.object(inaturalist.requests, "get") as get:
            self.assertIsNotNone(get_taxon_profile("Buteo jamaicensis"))
        get.assert_not_called()
        with (mock.patch.object(inaturalist.requests, "get", side_effect=requests.Timeout("slow")),
              self.assertLogs("core.lookups", "WARNING")):
            self.assertIsNone(get_taxon_profile("Buteo lineatus"))
