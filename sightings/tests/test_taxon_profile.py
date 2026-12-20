"""A bird's iNaturalist name, photo and links, for its page without a search."""
from unittest import mock

import requests
from django.core.cache import cache
from django.test import SimpleTestCase

from core import lookups
from core.testing import fake_response
from sightings.services import inaturalist
from sightings.services.inaturalist import (
    add_usable_photos,
    get_bird_photos,
    get_inat_metadata,
    get_taxon_profile,
    get_usable_photos,
    photo_credit,
)


def taxon(name, iconic="Aves", **extra):
    return {"id": 5212, "name": name, "iconic_taxon_name": iconic, "preferred_common_name": "Red-tailed Hawk",
            "default_photo": {"medium_url": "https://example.org/medium.jpg", "license_code": "cc-by-nc",
                              "attribution": "(c) Ann Lee, some rights reserved (CC BY-NC)"},
            "wikipedia_url": "https://en.wikipedia.org/wiki/Red-tailed_hawk", **extra}


def photo(number, licence, name="Ann Lee"):
    rights = f"some rights reserved ({licence.upper()})" if licence else "all rights reserved"
    return {"url": f"https://static.inaturalist.org/photos/{number}/square.jpg", "license_code": licence,
            "attribution": f"(c) {name}, {rights}, uploaded by {name}"}


def photos_answer(**by_id):
    """iNaturalist's answer about birds' photos: t5212=[photo(...), ...]."""
    return fake_response({"results": [{"id": int(key[1:]), "taxon_photos": [{"photo": p} for p in photos]}
                                     for key, photos in by_id.items()]})


class FreshCachesMixin:
    def setUp(self):
        for clear in (inaturalist._taxa.clear, cache.clear):
            clear()
            self.addCleanup(clear)


class UsablePhotoTests(FreshCachesMixin, SimpleTestCase):
    """Only photos whose licence lets LeBird show them, with another of the
    bird's photos standing in for one that's all rights reserved."""

    def ask(self, ids, answer):
        kwargs = {"side_effect": answer} if isinstance(answer, (Exception, list)) else {"return_value": answer}
        with mock.patch.object(lookups.requests, "get", **kwargs) as get:
            found = get_usable_photos(ids)
        self.get = get
        return found

    def test_takes_the_first_photo_with_a_licence(self):
        found = self.ask([1], photos_answer(t1=[photo(10, None), photo(11, "cc-by-nc-nd"), photo(12, "cc-by", "Bo Ek"),
                                                photo(13, "cc0")]))
        self.assertEqual(found, {1: {"photo_url": "https://static.inaturalist.org/photos/12/medium.jpg",
                                     "photo_credit": "\u00a9 Bo Ek (CC-BY)"}})

    def test_a_bird_with_no_usable_photo_has_none_and_isnt_asked_about_again(self):
        nothing = {"photo_url": "", "photo_credit": ""}
        self.assertEqual(self.ask([1, 2], photos_answer(t1=[photo(10, None)])), {1: nothing, 2: nothing})
        self.assertEqual(self.ask([1, 2], photos_answer()), {1: nothing, 2: nothing})
        self.get.assert_not_called()

    def test_asks_for_thirty_birds_at_a_time(self):
        self.ask(range(1, 66), photos_answer())
        asked = sorted(len(call.args[0].rsplit("/", 1)[1].split(",")) for call in self.get.call_args_list)
        self.assertEqual(asked, [5, 30, 30])
        self.assertIn("license_code", self.get.call_args.kwargs["params"]["fields"])

    def test_a_failure_leaves_the_bird_out_and_pauses(self):
        self.assertEqual(self.ask([1], requests.Timeout("slow")), {})
        self.assertEqual(self.ask([1], photos_answer(t1=[photo(10, "cc0")])), {})
        self.get.assert_not_called()

    def test_a_bird_s_photos_are_its_first_four_it_may_show(self):
        answer = photos_answer(t1=[photo(10, None), photo(11, "cc-by"), photo(12, "cc0"), photo(13, "cc-by-nd"),
                                   photo(14, "cc-by-sa"), photo(15, "cc-by-nc"), photo(16, "cc-by")])
        with mock.patch.object(lookups.requests, "get", return_value=answer):
            found = get_bird_photos(1)
        self.assertEqual([p["photo_url"].split("/")[-2] for p in found], ["11", "12", "14", "15"])
        self.assertEqual(found[2]["photo_credit"], "\u00a9 Ann Lee (CC-BY-SA)")
        # The card's one photo is the first of them, without asking again
        self.assertEqual(self.ask([1], photos_answer())[1], found[0])
        self.get.assert_not_called()

    def test_a_bird_s_photos_are_none_when_inaturalist_cant_be_asked(self):
        with mock.patch.object(lookups.requests, "get", side_effect=requests.Timeout("slow")):
            self.assertIsNone(get_bird_photos(1))

    def test_a_places_birds_keep_licensed_photos_and_get_another_for_the_rest(self):
        birds = [{"count": 1, "taxon": {"id": i, "name": name, "default_photo": p}} for i, name, p in (
            (1, "Licensed bird", photo(10, "cc-by-sa")), (2, "Reserved bird", photo(20, None)), (3, "No photo", None))]
        metadata = get_inat_metadata(birds)
        self.assertEqual([m["photo_url"] for m in metadata.values()],
                         ["https://static.inaturalist.org/photos/10/medium.jpg", "", ""])
        with mock.patch.object(lookups.requests, "get",
                               return_value=photos_answer(t2=[photo(20, None), photo(21, "cc-by-nc")])) as get:
            self.assertTrue(add_usable_photos(metadata))
        self.assertTrue(get.call_args.args[0].endswith("/2,3"))
        self.assertEqual([m["photo_url"] for m in metadata.values()],
                         ["https://static.inaturalist.org/photos/10/medium.jpg",
                          "https://static.inaturalist.org/photos/21/medium.jpg", ""])
        self.assertEqual(metadata["Reserved bird"]["photo_credit"], "\u00a9 Ann Lee (CC-BY-NC)")

    def test_when_inaturalist_cant_be_asked_a_reserved_photo_still_isnt_shown(self):
        metadata = get_inat_metadata([{"count": 1, "taxon": {"id": 2, "name": "A a", "default_photo": photo(20, None)}}])
        with mock.patch.object(lookups.requests, "get", side_effect=requests.ConnectionError("down")):
            self.assertFalse(add_usable_photos(metadata))
        self.assertEqual((metadata["A a"]["photo_url"], metadata["A a"]["photo_credit"]), ("", ""))


class TaxonProfileTests(FreshCachesMixin, SimpleTestCase):

    def lookup(self, *results, sci="Buteo jamaicensis"):
        with mock.patch.object(lookups.requests, "get", return_value=fake_response({"results": list(results)})) as get:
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

    def test_a_photo_without_a_licence_is_swapped_for_one_with(self):
        reserved = fake_response({"results": [taxon("Buteo jamaicensis", default_photo=photo(20, None))]})
        with mock.patch.object(lookups.requests, "get",
                               side_effect=[reserved, photos_answer(t5212=[photo(20, None), photo(21, "cc-by")])]):
            answer = get_taxon_profile("Buteo jamaicensis")
        self.assertEqual(answer["photo_url"], "https://static.inaturalist.org/photos/21/medium.jpg")
        self.assertEqual(answer["photo_credit"], "\u00a9 Ann Lee (CC-BY)")
        self.assertEqual(answer["common_name"], "Red-tailed Hawk")

    def test_a_bird_without_a_photo_still_has_a_name(self):
        with mock.patch.object(lookups.requests, "get", side_effect=[
                fake_response({"results": [taxon("Buteo jamaicensis", default_photo=None)]}), photos_answer()]):
            answer = get_taxon_profile("Buteo jamaicensis")
        self.assertEqual((answer["photo_url"], answer["photo_credit"]), ("", ""))
        self.assertEqual(answer["common_name"], "Red-tailed Hawk")

    def test_credits_are_short_and_keep_the_licence(self):
        for attribution, credit in (
            ("(c) Ann Lee, all rights reserved", "\u00a9 Ann Lee"),
            ("(c) Ann Lee, some rights reserved (CC BY-NC), uploaded by Ann Lee", "\u00a9 Ann Lee (CC BY-NC)"),
            ("Ann Lee, no rights reserved (CC0)", "Ann Lee, no rights reserved (CC0)"),
            ("no rights reserved, uploaded by Ann Lee", "Ann Lee, no rights reserved"),
            ("U.S. Geological Survey, no known copyright restrictions (public domain)",
             "U.S. Geological Survey (public domain)"),
            ("\nphoto credit Ann Lee/USFWS, no known copyright restrictions (public domain)",
             "Ann Lee/USFWS (public domain)"),
            (None, ""),
        ):
            with self.subTest(attribution):
                self.assertEqual(photo_credit(attribution), credit)

    def test_answers_are_kept_and_failures_give_nothing(self):
        self.lookup(taxon("Buteo jamaicensis"))
        with mock.patch.object(lookups.requests, "get") as get:
            self.assertIsNotNone(get_taxon_profile("Buteo jamaicensis"))
        get.assert_not_called()
        with (mock.patch.object(lookups.requests, "get", side_effect=requests.Timeout("slow")),
              self.assertLogs("core.lookups", "WARNING")):
            self.assertIsNone(get_taxon_profile("Buteo lineatus"))
