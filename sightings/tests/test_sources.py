"""Data sources behind scoring: eBird recent sightings, iNaturalist history, eBird taxonomy."""
import math
from datetime import date, timedelta
from unittest import mock

import requests
from django.test import SimpleTestCase, override_settings

from core.lookups import FAILURE_BACKOFF_SECONDS, HEADERS, LookupCache
from core.testing import fake_response
from sightings.services import ebird, taxonomy
from sightings.services.ebird import (
    EBIRD_URL,
    compute_recent_score,
    fetch_recent_sightings,
    fetch_species_nearby,
    get_ebird_metadata,
    get_species_nearby,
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

    @mock.patch("core.lookups.requests.get")
    def test_fetch_raises_on_http_errors(self, get):
        get.return_value = fake_response(error=requests.HTTPError("401 Unauthorized"))
        with self.assertRaises(requests.HTTPError):
            fetch_recent_sightings(38.9, -74.9)


def sighting(loc, name, lat, lon, day, count=1, private=False):
    return {"locId": loc, "locName": name, "lat": lat, "lng": lon, "obsDt": f"{day} 07:30",
            "howMany": count, "locationPrivate": private, "speciesCode": "coohaw"}


CAPE_MAY = (38.935, -74.906)


class SpeciesNearbyTests(SimpleTestCase):
    def setUp(self):
        patcher = mock.patch.object(ebird, "_species_nearby", LookupCache(ttl=3600))
        patcher.start()
        self.addCleanup(patcher.stop)

    @override_settings(EBIRD_API_KEY="test-key")
    @mock.patch("core.lookups.requests.get")
    def test_public_hotspots_nearest_first_with_their_latest_report(self, get):
        get.return_value = fake_response([
            sighting("L2", "Higbee Beach", 38.96, -74.96, "2026-12-01", count=2),
            sighting("L1", "Cape May Point State Park", 38.932, -74.958, "2026-12-03", count=None),
            sighting("L2", "Higbee Beach", 38.96, -74.96, "2026-12-06", count=3),
            sighting("L9", "Someone's yard", 38.94, -74.91, "2026-12-07", private=True),
        ])
        spots = fetch_species_nearby("coohaw", *CAPE_MAY, radius_km=80, days=60)
        self.assertEqual([s["name"] for s in spots], ["Cape May Point State Park", "Higbee Beach"])
        self.assertEqual((spots[1]["last_seen"], spots[1]["count"], spots[1]["loc_id"]), ("2026-12-06", 3, "L2"))
        self.assertIsNone(spots[0]["count"])
        self.assertAlmostEqual(spots[0]["distance_km"], 4.5, delta=0.2)
        args, kwargs = get.call_args
        self.assertEqual(args, (f"{EBIRD_URL}/coohaw",))
        self.assertEqual(kwargs["headers"], {**HEADERS, "X-eBirdApiToken": "test-key"})
        params = kwargs["params"]
        self.assertEqual((params["dist"], params["back"], params["hotspot"]), (50, 30, "true"))
        self.assertEqual(params["maxResults"], 1000)

    @mock.patch("core.lookups.requests.get")
    def test_nothing_reported_is_an_empty_list(self, get):
        get.return_value = fake_response([])
        self.assertEqual(fetch_species_nearby("coohaw", *CAPE_MAY), [])

    @mock.patch("core.lookups.requests.get")
    def test_answers_are_kept_and_failures_are_none(self, get):
        get.return_value = fake_response([sighting("L1", "Cape May Point State Park", 38.932, -74.958, "2026-12-03")])
        first = get_species_nearby("coohaw", *CAPE_MAY)
        self.assertIs(get_species_nearby("coohaw", *CAPE_MAY), first)
        self.assertEqual(get.call_count, 1)
        get.return_value = fake_response(error=requests.HTTPError("503"))
        self.assertIsNone(get_species_nearby("rethaw", *CAPE_MAY))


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
