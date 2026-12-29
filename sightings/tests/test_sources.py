"""Data sources behind scoring: eBird recent sightings, iNaturalist history, eBird taxonomy."""
import math
from datetime import date, timedelta
from unittest import mock

import requests
from django.test import SimpleTestCase, override_settings

from core.lookups import FAILURE_BACKOFF_SECONDS, HEADERS
from core.testing import fake_response
from sightings.services import taxonomy
from sightings.services.ebird import (
    EBIRD_NOTABLE_URL,
    EBIRD_URL,
    compute_recent_score,
    fetch_notable_sightings,
    fetch_recent_sightings,
    get_ebird_metadata,
    get_notable,
)
from sightings.services.inaturalist import (
    INAT_SPECIES_COUNTS_URL,
    compute_baseline_score,
    fetch_species_counts,
    get_inat_metadata,
    season_for_date,
    species_counts,
)


def record(sci, days_ago, common="Bird", code="x"):
    seen = date.today() - timedelta(days=days_ago)
    return {"sciName": sci, "comName": common, "obsDt": f"{seen.isoformat()} 08:00", "speciesCode": code}


class EbirdTests(SimpleTestCase):
    def test_recent_score_decays_over_two_weeks(self):
        scores = compute_recent_score([record("A a", 0), record("B b", 14)])
        self.assertAlmostEqual(scores["A a"], 1.0)
        self.assertAlmostEqual(scores["B b"], math.exp(-1))

    def test_subspecies_groups_merge_into_the_species(self):
        scores = compute_recent_score([
            record("Junco hyemalis [oreganus Group]", 7),
            record("Junco hyemalis", 2),
        ])
        self.assertEqual(list(scores), ["Junco hyemalis"])
        self.assertAlmostEqual(scores["Junco hyemalis"], math.exp(-2 / 14))

    def test_records_without_a_valid_date_are_skipped(self):
        bad = {"sciName": "A a", "obsDt": "sometime"}
        self.assertEqual(compute_recent_score([bad, {"obsDt": "2026-01-01"}]), {})
        self.assertEqual(get_ebird_metadata([bad]), {})

    def test_metadata_keeps_the_latest_sighting(self):
        meta = get_ebird_metadata([
            record("Junco hyemalis [oreganus Group]", 1, common="Dark-eyed Junco (Oregon)", code="orejun"),
            record("Junco hyemalis", 5, common="Dark-eyed Junco", code="daejun"),
        ])
        self.assertEqual(meta["Junco hyemalis"], {
            "common_name": "Dark-eyed Junco (Oregon)",
            "last_seen_date": date.today() - timedelta(days=1),
        })

    @override_settings(EBIRD_API_KEY="test-key")
    @mock.patch("core.lookups.requests.get")
    def test_fetch_sends_the_key_and_search_area(self, get):
        get.return_value = fake_response([record("A a", 0)])
        self.assertEqual(len(fetch_recent_sightings(38.9, -74.9, 16)), 1)
        args, kwargs = get.call_args
        self.assertEqual(args, (EBIRD_URL,))
        self.assertEqual(kwargs["headers"], {**HEADERS, "X-eBirdApiToken": "test-key"})
        self.assertEqual((kwargs["params"]["dist"], kwargs["params"]["back"]), (16, 14))

    @override_settings(EBIRD_API_KEY="test-key")
    @mock.patch("core.lookups.requests.get")
    def test_fetch_asks_no_farther_than_ebird_reaches(self, get):
        # A wide area's 75 miles is 121 km; eBird answers up to 50
        get.return_value = fake_response([])
        fetch_recent_sightings(38.9, -74.9, 121)
        self.assertEqual(get.call_args.kwargs["params"]["dist"], 50)

    @mock.patch("core.lookups.requests.get")
    def test_fetch_raises_on_http_errors(self, get):
        get.return_value = fake_response(error=requests.HTTPError("401 Unauthorized"))
        with self.assertRaises(requests.HTTPError):
            fetch_recent_sightings(38.9, -74.9)


def notable(sci, days_ago, hour="08:00", loc="Marymoor Park", count=2, reviewed=False, valid=False, private=False):
    seen = date.today() - timedelta(days=days_ago)
    record = {"sciName": sci, "comName": "Bird", "obsDt": f"{seen.isoformat()} {hour}", "locName": loc,
              "obsReviewed": reviewed, "obsValid": valid, "locationPrivate": private}
    if count is not None:
        record["howMany"] = count
    return record


class NotableTests(SimpleTestCase):
    def test_keeps_each_birds_latest_report(self):
        found = get_notable([notable("A a", 3, loc="Old"), notable("A a", 1, loc="New"), notable("B b", 2)])
        self.assertEqual(found["A a"], {"common_name": "Bird", "day": date.today() - timedelta(days=1),
                                        "place": "New", "count": 2, "confirmed": False})
        self.assertEqual(set(found), {"A a", "B b"})

    def test_on_the_same_day_a_later_report_then_a_confirmed_one(self):
        later = get_notable([notable("A a", 0, hour="07:00", loc="Early"), notable("A a", 0, hour="09:00", loc="Late")])
        self.assertEqual(later["A a"]["place"], "Late")
        tie = get_notable([notable("A a", 0, loc="Waiting"), notable("A a", 0, loc="Accepted", reviewed=True, valid=True)])
        self.assertEqual((tie["A a"]["place"], tie["A a"]["confirmed"]), ("Accepted", True))

    def test_leaves_out_reports_its_reviewers_turned_down(self):
        found = get_notable([notable("A a", 0, reviewed=True, valid=False), notable("A a", 5, loc="Earlier")])
        self.assertEqual(found["A a"]["place"], "Earlier")
        self.assertEqual(get_notable([notable("B b", 0, reviewed=True, valid=False)]), {})

    def test_private_places_counts_and_subspecies(self):
        found = get_notable([notable("Junco hyemalis [oreganus Group]", 0, private=True, count=None),
                             notable("C c", 0, loc="  Marymoor   Park "), {"sciName": "D d", "obsDt": "soon"}])
        self.assertEqual((found["Junco hyemalis"]["place"], found["Junco hyemalis"]["count"]), ("", None))
        self.assertEqual(found["C c"]["place"], "Marymoor Park")
        self.assertNotIn("D d", found)

    @override_settings(EBIRD_API_KEY="test-key")
    @mock.patch("core.lookups.requests.get")
    def test_fetch_asks_for_the_search_area_over_two_weeks(self, get):
        get.return_value = fake_response([notable("A a", 0)])
        self.assertEqual(len(fetch_notable_sightings(38.9, -74.9, 121)), 1)
        args, kwargs = get.call_args
        self.assertEqual(args, (EBIRD_NOTABLE_URL,))
        self.assertEqual(kwargs["headers"], {**HEADERS, "X-eBirdApiToken": "test-key"})
        self.assertEqual((kwargs["params"]["dist"], kwargs["params"]["back"]), (50, 14))
        self.assertNotIn("detail", kwargs["params"])   # the simple answer: no observers' names


def taxon_result(name, count, common="", photo=None):
    return {"count": count, "taxon": {"name": name, "preferred_common_name": common, "id": 7,
                                      "default_photo": photo, "wikipedia_url": ""}}


class InaturalistTests(SimpleTestCase):
    def test_seasons(self):
        months = {1: "Winter", 3: "Spring", 7: "Summer", 10: "Fall", 12: "Winter"}
        for month, season in months.items():
            self.assertEqual(season_for_date(date(2026, month, 15)), season)

    def test_baseline_weights_all_years_and_the_season(self):
        scores = compute_baseline_score(
            [taxon_result("A a", 10), taxon_result("B b", 3), {"count": 5, "taxon": None}],
            [taxon_result("A a", 4), taxon_result("Season only", 9)],
        )
        self.assertEqual(set(scores), {"A a", "B b"})
        self.assertAlmostEqual(scores["A a"], 0.6 * math.log(11) + 0.4 * math.log(5))
        self.assertAlmostEqual(scores["B b"], 0.6 * math.log(4))

    def test_metadata_prefers_the_medium_photo(self):
        meta = get_inat_metadata([
            taxon_result("A a", 3, common="Alpha",
                         photo={"medium_url": "m.jpg", "url": "s.jpg", "license_code": "cc-by"}),
            taxon_result("B b", 2, photo={"url": "s.jpg", "license_code": "cc0"}),
            taxon_result("C c", 1, photo=None),
            {"count": 1, "taxon": {"name": ""}},
        ])
        self.assertEqual(set(meta), {"A a", "B b", "C c"})
        self.assertEqual(meta["A a"]["photo_url"], "m.jpg")
        self.assertEqual(meta["A a"]["common_name"], "Alpha")
        self.assertEqual(meta["A a"]["local_count"], 3)
        self.assertEqual(meta["B b"]["photo_url"], "s.jpg")
        self.assertEqual(meta["C c"]["photo_url"], "")

    @mock.patch("core.lookups.requests.get")
    def test_fetch_asks_for_all_years_then_the_season(self, get):
        get.side_effect = [
            fake_response({"results": [taxon_result("A a", 10)]}),
            fake_response({"results": [taxon_result("A a", 4)]}),
        ]
        all_years, season = fetch_species_counts(38.9, -74.9, 16, target_date=date(2026, 12, 6))
        self.assertEqual((all_years[0]["count"], season[0]["count"]), (10, 4))
        first, second = (c.kwargs["params"] for c in get.call_args_list)
        self.assertEqual(get.call_args_list[0].args, (INAT_SPECIES_COUNTS_URL,))
        self.assertNotIn("month", first)
        self.assertEqual(second["month"], "1,2,12")
        self.assertEqual((first["radius"], first["iconic_taxa"]), (16, "Aves"))

    @mock.patch("core.lookups.requests.get")
    def test_the_last_five_years_on_a_leap_day(self, get):
        get.return_value = fake_response({"results": []})
        for today, since in ((date(2028, 2, 29), "2023-02-28"), (date(2026, 12, 6), "2021-12-06")):
            with mock.patch("sightings.services.inaturalist.date", wraps=date) as day:
                day.today.return_value = today
                species_counts(38.9, -74.9, 16)
            params = get.call_args.kwargs["params"]
            self.assertEqual((params["d1"], params["d2"]), (since, today.isoformat()))


class TaxonomyTests(SimpleTestCase):
    def setUp(self):
        for name in ("_taxonomy", "_codes"):
            patcher = mock.patch.object(taxonomy, name, {})
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(taxonomy, "_failed_at", None)
        patcher.start()
        self.addCleanup(patcher.stop)

    @mock.patch("core.lookups.requests.get")
    def test_species_codes_come_with_the_taxonomy(self, get):
        get.return_value = fake_response([
            {"comName": "Cooper's Hawk", "sciName": "Accipiter cooperii", "speciesCode": "coohaw", "category": "species"},
            {"comName": "Dark-eyed Junco (Oregon)", "sciName": "Junco hyemalis [oreganus Group]",
             "speciesCode": "orejun", "category": "issf"},
        ])
        self.assertEqual(taxonomy.get_species_code("Accipiter cooperii"), "coohaw")
        self.assertIsNone(taxonomy.get_species_code("Junco hyemalis [oreganus Group]"))
        self.assertIsNone(taxonomy.get_species_code("Nowhere bird"))
        self.assertEqual(get.call_count, 1)

    @mock.patch("core.lookups.requests.get")
    def test_fetched_once_and_cached(self, get):
        get.return_value = fake_response([
            {"comName": "American Robin", "sciName": "Turdus migratorius"},
            {"comName": "", "sciName": "Nameless"},
        ])
        self.assertEqual(taxonomy.get_taxonomy(), {"American Robin": "Turdus migratorius"})
        taxonomy.get_taxonomy()
        self.assertEqual(get.call_count, 1)

    @mock.patch("core.lookups.requests.get")
    def test_failure_returns_empty_and_retries_later(self, get):
        get.side_effect = requests.ConnectionError("eBird unreachable")
        with self.assertLogs("sightings.services.taxonomy", "WARNING"):
            self.assertEqual(taxonomy.get_taxonomy(), {})
        taxonomy.get_taxonomy()
        self.assertEqual(get.call_count, 1)   # not again straight away
        taxonomy._failed_at -= FAILURE_BACKOFF_SECONDS + 1
        get.side_effect = None
        get.return_value = fake_response([{"comName": "American Robin", "sciName": "Turdus migratorius"}])
        self.assertEqual(taxonomy.get_taxonomy(), {"American Robin": "Turdus migratorius"})
