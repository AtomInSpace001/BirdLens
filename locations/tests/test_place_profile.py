"""The "About this place" profile: land cover, terrain, region, public lands
and overview, each from its own service, with every request mocked."""
import tempfile
from datetime import date
from unittest import mock

import requests
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from core import lookups
from core.testing import fake_response
from locations.services import place_profile as pp
from sightings.tests.test_park_checklists import HOLE, OUTER, WEEK_20, write_points

CAPE_MAY = (38.935, -74.906)


def histogram(counts):
    """computeHistograms answer: counts[i] is the pixel count of class i."""
    return {"histograms": [{"size": 12, "min": -0.5, "max": 11.5, "counts": counts}]}


def counts_for(**by_class):
    counts = [0] * 12
    for value, count in by_class.items():
        counts[int(value.lstrip("c"))] = count
    return counts


def land(name, kind="LP", acres=100, access="OA", centre=None, state=None):
    feature = {"attributes": {"Unit_Nm": name, "Des_Tp": kind, "GIS_Acres": acres, "Pub_Access": access,
                              "State_Nm": state}}
    if centre:
        feature["centroid"] = {"x": centre[1], "y": centre[0]}
    return feature


CAPE_MAY_HISTOGRAM = histogram(counts_for(c1=650, c7=270, c4=60, c10=500, c5=12, c8=8))
ELEVATIONS = {"elevation": [3.0] + [0.0] * 8 + [12.0] * 8}
ECOREGION = {"features": [{"attributes": {
    "US_L3NAME": "Atlantic Coastal Pine Barrens", "NA_L1NAME": "EASTERN TEMPERATE FORESTS",
}}]}
LANDS = {"features": [
    land("Cape May National Wildlife Refuge", "NWR", 12663, "RA", centre=(39.151289, -74.803343)),
    land("Cape May National Wildlife Refuge", "NWR", 12659, "RA", centre=(39.0, -74.9)),
    land("Higbee Beach Wildlife Management Area", "SRMA", 1089, centre=(38.954747, -74.954744)),
]}
NOMINATIM = {"name": "Cape May", "extratags": {"wikipedia": "en:Cape May, New Jersey"}}
WIKIPEDIA = {
    "type": "standard",
    "title": "Cape May, New Jersey",
    "extract": "Cape May is a city in the U.S. state of New Jersey. It sits at the tip of the "
               "Cape May Peninsula. It is one of the oldest resorts in the country.",
    "content_urls": {"desktop": {"page": "https://en.wikipedia.org/wiki/Cape_May,_New_Jersey"}},
}


class FakeServices:
    """Stands in for requests.get, answering by URL. A value that is an
    exception is raised instead of returned."""

    def __init__(self, **overrides):
        self.answers = {
            pp.LAND_COVER_URL: CAPE_MAY_HISTOGRAM,
            pp.ELEVATION_URL: ELEVATIONS,
            pp.ECOREGION_URL: ECOREGION,
            pp.PUBLIC_LANDS_URL: LANDS,
            pp.NOMINATIM_REVERSE_URL: NOMINATIM,
            pp.WIKIPEDIA_SUMMARY_URL: WIKIPEDIA,
        }
        names = {
            "land_cover": pp.LAND_COVER_URL, "elevation": pp.ELEVATION_URL,
            "ecoregion": pp.ECOREGION_URL, "lands": pp.PUBLIC_LANDS_URL,
            "nominatim": pp.NOMINATIM_REVERSE_URL, "wikipedia": pp.WIKIPEDIA_SUMMARY_URL,
        }
        for name, answer in overrides.items():
            self.answers[names[name]] = answer
        self.calls = []

    def __call__(self, url, params=None, headers=None, timeout=None, stream=False):
        base = next(u for u in self.answers if url.startswith(u))
        self.calls.append((base, url, params or {}, headers or {}))
        answer = self.answers[base]
        if callable(answer) and not isinstance(answer, dict):
            answer = answer(params or {})
        if isinstance(answer, Exception):
            raise answer
        return fake_response(answer)

    def called(self, base):
        return [c for c in self.calls if c[0] == base]


class ProfileTestCase(SimpleTestCase):
    def setUp(self):
        pp._lookups.clear()
        self.addCleanup(pp._lookups.clear)
        cache.clear()
        self.addCleanup(cache.clear)

    def profile(self, radius_km=8, day=None, **overrides):
        self.services = FakeServices(**overrides)
        with mock.patch.object(lookups.requests, "get", self.services):
            return pp.get_place_profile(*CAPE_MAY, radius_km, day)


class LandCoverTests(ProfileTestCase):
    def test_shares_in_plain_words_largest_first(self):
        parts = self.profile()["land_cover"]["parts"]
        self.assertEqual([p["label"] for p in parts], ["Open water", "Towns and roads", "Marsh and wetland", "Other"])
        self.assertEqual([p["key"] for p in parts], ["water", "built", "wetland", "other"])

    def test_clouds_are_left_out_and_shares_add_to_100(self):
        parts = self.profile()["land_cover"]["parts"]
        # 1,000 clear pixels: 650 water, 270 built, 60 marsh, 12 crops, 8 sand
        self.assertEqual([p["percent"] for p in parts], [65, 27, 6, 2])
        self.assertEqual(sum(p["percent"] for p in parts), 100)

    def test_rounding_never_loses_a_percent(self):
        third = histogram(counts_for(c1=1, c2=1, c11=1))
        parts = self.profile(land_cover=third)["land_cover"]["parts"]
        self.assertEqual(sorted(p["percent"] for p in parts), [33, 33, 34])

    def test_small_classes_fold_into_other(self):
        parts = self.profile()["land_cover"]["parts"]
        self.assertEqual(parts[-1], {"key": "other", "label": "Other", "percent": 2})

    def test_uses_last_years_map(self):
        result = self.profile()["land_cover"]
        self.assertEqual(result["year"], date.today().year - 1)
        (_, _, params, _), = self.services.called(pp.LAND_COVER_URL)
        self.assertIn('"rings"', params["geometry"])

    def test_falls_back_a_year_when_last_years_map_is_missing(self):
        answers = iter([{"histograms": []}, CAPE_MAY_HISTOGRAM])
        result = self.profile(land_cover=lambda params: next(answers))["land_cover"]
        self.assertEqual(result["year"], date.today().year - 2)

    def test_no_map_for_either_year_leaves_it_out(self):
        self.assertIsNone(self.profile(land_cover={"histograms": []})["land_cover"])


class TerrainTests(ProfileTestCase):
    def terrain(self, centre, others):
        return self.profile(elevation={"elevation": [centre] + others})["terrain"]

    def test_flat_coast(self):
        t = self.profile()["terrain"]
        self.assertEqual(t["word"], "Flat")
        self.assertEqual((t["centre_ft"], t["low_ft"], t["high_ft"]), (10, 0, 40))
        self.assertEqual(t["text"], "Flat, near sea level, with ground from 0 to 40 ft across your search area")

    def test_words_follow_the_rise_from_lowest_to_highest_point(self):
        for spread, word in [(29, "Flat"), (30, "Gently rolling"), (99, "Gently rolling"),
                             (100, "Hilly"), (299, "Hilly"), (300, "Mountainous")]:
            with self.subTest(spread=spread):
                pp._lookups.clear()
                self.assertEqual(self.terrain(500.0, [500.0] * 15 + [500.0 + spread])["word"], word)

    def test_height_above_sea_level_in_feet(self):
        t = self.terrain(192.0, [213.0, 196.0] + [200.0] * 14)
        self.assertEqual(t["centre_ft"], 630)
        self.assertIn("about 630 ft above sea level", t["text"])

    def test_samples_the_centre_and_two_rings(self):
        self.profile()
        (_, _, params, _), = self.services.called(pp.ELEVATION_URL)
        self.assertEqual(len(params["latitude"].split(",")), 17)
        self.assertEqual(len(params["longitude"].split(",")), 17)

    def test_missing_heights_leave_it_out(self):
        self.assertIsNone(self.terrain(3.0, [0.0] * 4))


class RegionTests(ProfileTestCase):
    def test_names_the_ecoregion_and_its_broad_region(self):
        self.assertEqual(self.profile()["region"], {
            "name": "Atlantic Coastal Pine Barrens",
            "part_of": "the eastern temperate forests",
            "text": "Atlantic Coastal Pine Barrens, part of the eastern temperate forests",
        })

    def test_broad_regions_keep_their_proper_names(self):
        desert = {"features": [{"attributes": {"US_L3NAME": "Sonoran Basin and Range", "NA_L1NAME": "NORTH AMERICAN DESERTS"}}]}
        self.assertEqual(self.profile(ecoregion=desert)["region"]["text"],
                         "Sonoran Basin and Range, part of the North American deserts")

    def test_outside_the_lower_48_there_is_none(self):
        self.assertIsNone(self.profile(ecoregion={"features": []})["region"])


class PublicLandsTests(ProfileTestCase):
    def lands(self, *features, radius_km=8):
        return self.profile(radius_km=radius_km, lands={"features": list(features)})["public_lands"]

    def test_lists_each_place_once_with_its_kind(self):
        self.assertEqual(self.profile()["public_lands"], [
            # Its second parcel is the one inside the search, so it points there
            {"name": "Cape May National Wildlife Refuge", "type": "National wildlife refuge", "restricted": True,
             "state": None, "lat": 39.0, "lon": -74.9, "spread": False, "checklists": None},
            {"name": "Higbee Beach Wildlife Management Area", "type": "State conservation land", "restricted": False,
             "state": None, "lat": 38.95475, "lon": -74.95474, "spread": False, "checklists": None},
        ])

    def test_asks_for_each_places_centre(self):
        self.profile()
        (_, _, params, _), = self.services.called(pp.PUBLIC_LANDS_URL)
        self.assertEqual((params["returnCentroid"], params["outSR"]), ("true", 4326))

    def test_a_place_without_a_centre_has_no_point(self):
        place, = self.lands(land("Celery Bog", "LP", 30))
        self.assertEqual((place["lat"], place["lon"]), (None, None))

    def test_a_place_spread_far_points_at_a_parcel_in_the_search(self):
        # A wildlife area complex whose biggest parcel is 80 km north of the search
        place, = self.lands(
            land("Coastal Wildlife Area Complex", "SCA", 5000, "RA", centre=(39.65, -74.9)),
            land("Coastal Wildlife Area Complex", "SCA", 300, "RA", centre=(38.96, -74.93)),
            radius_km=16)
        self.assertEqual((place["lat"], place["lon"]), (38.96, -74.93))
        # Its name covers parts far away, so a map opens at this part instead
        self.assertTrue(place["spread"])

    def test_a_centre_far_outside_the_search_is_left_out(self):
        place, = self.lands(land("Coastal Wildlife Area Complex", "SCA", 5000, "RA", centre=(39.65, -74.9)),
                            radius_km=16)
        self.assertEqual((place["lat"], place["lon"]), (None, None))

    # Esri outer rings run clockwise; holes run the other way
    INSIDE = [[-74.92, 38.94], [-74.92, 38.96], [-74.90, 38.96], [-74.90, 38.94], [-74.92, 38.94]]
    FAR = [[-74.5, 39.5], [-74.5, 39.6], [-74.4, 39.6], [-74.4, 39.5], [-74.5, 39.5]]

    def with_outlines(self, *places, outlines=None, radius_km=16):
        def answer(params):
            if params.get("returnGeometry") == "true":
                return outlines
            return {"features": list(places)}
        return self.profile(radius_km=radius_km, lands=answer)["public_lands"]

    def outline(self, name, *rings):
        return {"attributes": {"Unit_Nm": name}, "geometry": {"rings": list(rings)}}

    def test_a_place_with_no_centre_gets_one_from_its_outline(self):
        tiger, bog = self.with_outlines(
            land("Tiger Mountain", "SCA", 3000, "RA"), land("Celery Bog", "LP", 30, centre=(38.95, -74.9)),
            outlines={"features": [self.outline("Tiger Mountain", self.FAR, self.INSIDE)]})
        self.assertEqual((tiger["lat"], tiger["lon"]), (38.95, -74.91))   # the piece inside the search
        self.assertEqual((bog["lat"], bog["lon"]), (38.95, -74.9))
        # A centre it was given is one PAD-US didn't have: no telling how far it spreads
        self.assertEqual((tiger["spread"], bog["spread"]), (True, False))
        outline_call = self.services.called(pp.PUBLIC_LANDS_URL)[1][2]
        self.assertEqual(outline_call["where"], "Unit_Nm IN ('Tiger Mountain')")

    def test_asks_for_every_parcel_name_of_a_place(self):
        place, = self.with_outlines(
            land("Open Space - Silverbell (Rp531, 531)", "LCA", 40),
            land("Open Space - Silverbell (Rp532, 532)", "LCA", 30),
            outlines={"features": [self.outline("Open Space - Silverbell (Rp532, 532)", self.INSIDE)]})
        self.assertEqual((place["lat"], place["lon"]), (38.95, -74.91))
        self.assertEqual(self.services.called(pp.PUBLIC_LANDS_URL)[1][2]["where"],
                         "Unit_Nm IN ('Open Space - Silverbell (Rp531, 531)', 'Open Space - Silverbell (Rp532, 532)')")

    def test_a_hole_in_a_place_is_not_its_point(self):
        hole = list(reversed(self.INSIDE))   # land the place surrounds but doesn't own
        place, = self.with_outlines(land("Tiger Mountain", "SCA", 3000),
                                    outlines={"features": [self.outline("Tiger Mountain", hole)]})
        self.assertEqual(place["lat"], None)

    def test_a_crescent_points_at_its_own_land(self):
        # A U shape whose middle is the gap between its arms
        u = [[-74.92, 38.94], [-74.92, 38.96], [-74.915, 38.96], [-74.915, 38.945],
             [-74.905, 38.945], [-74.905, 38.96], [-74.90, 38.96], [-74.90, 38.94], [-74.92, 38.94]]
        place, = self.with_outlines(land("Tiger Mountain", "SCA", 3000),
                                    outlines={"features": [self.outline("Tiger Mountain", u)]})
        self.assertTrue(pp._inside(place["lon"], place["lat"], [tuple(p) for p in u])
                        or [place["lon"], place["lat"]] in u)

    def test_odd_outlines_only_cost_the_point(self):
        place, = self.with_outlines(land("Tiger Mountain", "SCA", 3000), outlines={"features": [
            self.outline("Tiger Mountain", [[-74.92, 38.94, 5], [None, 38.96], "x"]), "not a feature"]})
        self.assertEqual((place["name"], place["lat"]), ("Tiger Mountain", None))

    def test_a_failed_outline_lookup_leaves_the_place_without_a_point(self):
        place, = self.with_outlines(land("Tiger Mountain", "SCA", 3000, "RA"),
                                    outlines=requests.ConnectionError("down"))
        self.assertEqual((place["name"], place["lat"]), ("Tiger Mountain", None))
        # ...for now: the failure isn't kept as the answer, so the outlines are asked again later
        self.assertNotIn(("land_outlines", CAPE_MAY + (16,), False), pp._lookups._answers)
        self.assertIn(("land_outlines", CAPE_MAY + (16,), False), pp._lookups._failed_at)

    def test_no_time_left_skips_the_outlines_but_keeps_the_list(self):
        answer = {"features": [land("Tiger Mountain", "SCA", 3000)]}
        with mock.patch.object(lookups.requests, "get", FakeServices(lands=answer)) as services:
            lands = pp._public_lands_with_details(*CAPE_MAY, 16, CAPE_MAY + (16,), deadline=pp.time.monotonic())
        self.assertEqual([x["name"] for x in lands], ["Tiger Mountain"])
        self.assertEqual(len(services.called(pp.PUBLIC_LANDS_URL)), 1)

    def test_each_place_keeps_its_own_state(self):
        nj, de = self.lands(land("Higbee Beach", "SCA", 300, centre=(38.95, -74.95), state="NJ"),
                            land("Cape Henlopen", "SP", 200, centre=(38.78, -75.09), state="DE"))
        self.assertEqual((nj["state"], de["state"]), ("NJ", "DE"))

    def test_searches_the_whole_radius(self):
        self.profile(radius_km=16)
        (_, _, params, _), = self.services.called(pp.PUBLIC_LANDS_URL)
        self.assertEqual((params["distance"], params["units"]), (16, "esriSRUnit_Kilometer"))

    def test_leaves_out_places_a_visitor_cant_use(self):
        names = [x["name"] for x in self.lands(
            land("Davis-Monthan Air Force Base", "MIL", 10000, "OA"),   # not a kind of place to visit
            land("Horticultural Park Woods", "LP", 100, "XA"),          # closed
            land("Flap", "LCA", 90, "UK"),                              # access unknown
            land("unknown", "LP", 80),
            land("Purdue Golf", "LREC", 70),
            land("State Trust Land", "SRMA", 60),
            land("Tucson Field Office", "NF", 50),
            land("Silverbell-Goret (Undedicated)", "LCA", 40),
            land("Washington State Department of Natural Resources (WADNR) State Resource Management Area", "SRMA", 2562869),
            land("Celery Bog", "LP", 30),
        )]
        self.assertEqual(names, ["Celery Bog"])

    def test_wild_places_rank_above_bigger_town_parks(self):
        names = [x["name"] for x in self.lands(
            land("Big Town Park", "LP", 300),
            land("Small Woods", "SCA", 100),
            land("Huge Mountain Park", "LREC", 20000),
        )]
        self.assertEqual(names, ["Huge Mountain Park", "Small Woods", "Big Town Park"])

    def test_keeps_six(self):
        lands = self.lands(*(land(f"Park {i}", "LP", 100 - i) for i in range(10)))
        self.assertEqual([x["name"] for x in lands], [f"Park {i}" for i in range(6)])

    def test_tidies_names(self):
        names = [x["name"] for x in self.lands(
            land("Lincoln (Abraham)", "LP", 50),
            land("Open Space - Silverbell-Boyer (Rp531, 531)", "LCA", 40),
            land("Gene C Reid Park", "LP", 30),
            land("Gene C. Reid Park", "LP", 20),
        )]
        self.assertEqual(names, ["Open Space - Silverbell-Boyer", "Lincoln Park", "Gene C Reid Park"])

    def test_none_nearby_is_an_empty_list(self):
        self.assertEqual(self.lands(), [])


class ParkChecklistTests(ProfileTestCase):
    """With a day and the checklist data, each park says how many eBird checklists
    were submitted inside it in the four weeks around that day."""
    QUIET = [[-74.85, 38.90], [-74.85, 38.91], [-74.84, 38.91], [-74.84, 38.90], [-74.85, 38.90]]

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        # In the park: 5 + 11 in the window, 7 outside it; north of the park: 13
        write_points(self.folder, [(38950, -74918, 20, 5), (38950, -74910, 19, 11), (38950, -74918, 30, 7),
                                   (38970, -74910, 20, 13),
                                   (39550, -74450, 20, 50)])   # 75 km away, in FAR

    def lands(self, *places, outlines=None, day=WEEK_20, data=True):
        def answer(params):
            if params.get("returnGeometry") == "true":
                return outlines
            return {"features": list(places)}
        with override_settings(BIRDLENS_DATA_DIR=self.folder if data else self.folder + "-none"):
            return self.profile(radius_km=16, day=day, lands=answer)["public_lands"]

    def outline(self, name, *rings):
        return {"attributes": {"Unit_Nm": name}, "geometry": {"rings": list(rings)}}

    def outline_calls(self):
        return [c for c in self.services.called(pp.PUBLIC_LANDS_URL) if c[2].get("returnGeometry") == "true"]

    TIGER = land("Tiger Mountain", "SCA", 3000, centre=(38.95, -74.91), state="NJ")
    BOG = land("Celery Bog", "LP", 30, centre=(38.905, -74.845), state="NJ")

    def test_each_park_gets_its_checklists(self):
        tiger, bog = self.lands(self.TIGER, self.BOG, outlines={"features": [
            self.outline("Tiger Mountain", OUTER), self.outline("Celery Bog", self.QUIET)]})
        self.assertEqual((tiger["checklists"], bog["checklists"]), (16, 0))

    def test_asks_for_every_parks_outline_at_once_and_closely(self):
        self.lands(self.TIGER, self.BOG, outlines={"features": []})
        (_, _, params, _), = self.outline_calls()
        self.assertEqual(params["where"], "Unit_Nm IN ('Celery Bog', 'Tiger Mountain')")
        self.assertEqual(params["maxAllowableOffset"], pp.OUTLINE_DETAIL)

    def test_a_missing_point_comes_from_the_same_outlines(self):
        tiger, = self.lands(land("Tiger Mountain", "SCA", 3000, state="NJ"),
                            outlines={"features": [self.outline("Tiger Mountain", OUTER)]})
        self.assertEqual((tiger["lat"], tiger["lon"], tiger["checklists"]), (38.95, -74.91, 16))
        self.assertEqual(len(self.outline_calls()), 1)

    def test_pieces_far_from_the_search_are_left_out(self):
        # One PAD-US record whose pieces lie in different counties
        tiger, = self.lands(self.TIGER, outlines={"features": [
            self.outline("Tiger Mountain", OUTER, PublicLandsTests.FAR)]})
        self.assertEqual(tiger["checklists"], 16)

    def test_a_hole_stays_with_the_piece_around_it(self):
        tiger, = self.lands(self.TIGER, outlines={"features": [self.outline("Tiger Mountain", OUTER, HOLE)]})
        self.assertEqual(tiger["checklists"], 5)   # the 11 in the hole are on land the park doesn't own

    def test_a_park_with_only_far_pieces_has_no_count(self):
        tiger, = self.lands(self.TIGER, outlines={"features": [self.outline("Tiger Mountain", PublicLandsTests.FAR)]})
        self.assertIsNone(tiger["checklists"])

    def test_a_park_without_an_outline_has_no_count(self):
        tiger, bog = self.lands(self.TIGER, self.BOG, outlines={"features": [self.outline("Tiger Mountain", OUTER)]})
        self.assertEqual((tiger["checklists"], bog["checklists"]), (16, None))

    def test_parks_outside_the_lower_48_have_no_count(self):
        park, = self.lands(land("Tiger Mountain", "SCA", 3000, centre=(38.95, -74.91), state="AK"),
                           outlines={"features": [self.outline("Tiger Mountain", OUTER)]})
        self.assertIsNone(park["checklists"])

    def test_no_day_means_no_counts_and_no_outlines_for_parks_with_a_point(self):
        tiger, bog = self.lands(self.TIGER, self.BOG, outlines={"features": []}, day=None)
        self.assertEqual((tiger["checklists"], bog["checklists"]), (None, None))
        self.assertEqual(self.outline_calls(), [])

    def test_no_data_means_no_counts_and_no_outlines_for_parks_with_a_point(self):
        tiger, = self.lands(self.TIGER, outlines={"features": [self.outline("Tiger Mountain", OUTER)]}, data=False)
        self.assertIsNone(tiger["checklists"])
        self.assertEqual(self.outline_calls(), [])

    def test_a_failed_outline_lookup_costs_the_counts_not_the_list(self):
        tiger, bog = self.lands(self.TIGER, self.BOG, outlines=requests.ConnectionError("down"))
        self.assertEqual([(p["name"], p["checklists"]) for p in (tiger, bog)],
                         [("Tiger Mountain", None), ("Celery Bog", None)])


class OverviewTests(ProfileTestCase):
    def test_first_two_sentences_of_the_wikipedia_summary(self):
        self.assertEqual(self.profile()["overview"], {
            "title": "Cape May, New Jersey",
            "text": "Cape May is a city in the U.S. state of New Jersey. It sits at the tip of the Cape May Peninsula.",
            "url": "https://en.wikipedia.org/wiki/Cape_May,_New_Jersey",
        })

    def test_asks_wikipedia_for_the_tagged_article(self):
        self.profile()
        (_, url, _, headers), = self.services.called(pp.WIKIPEDIA_SUMMARY_URL)
        self.assertEqual(url, pp.WIKIPEDIA_SUMMARY_URL + "Cape_May%2C_New_Jersey")
        self.assertEqual(headers, lookups.HEADERS)

    def test_tries_the_county_when_the_town_has_no_article(self):
        answers = iter([{"name": "Nowhere", "extratags": {}}, NOMINATIM])
        self.assertIsNotNone(self.profile(nominatim=lambda params: next(answers))["overview"])
        self.assertEqual([c[2]["zoom"] for c in self.services.called(pp.NOMINATIM_REVERSE_URL)], [10, 8])

    def test_a_places_town_is_remembered_past_a_restart(self):
        # Nominatim asks not to be asked the same thing twice
        first = self.profile()["overview"]
        pp._lookups.clear()
        self.assertEqual(self.profile()["overview"], first)
        self.assertEqual(self.services.called(pp.NOMINATIM_REVERSE_URL), [])

    def test_no_article_means_no_overview(self):
        self.assertIsNone(self.profile(nominatim={"extratags": {}})["overview"])
        self.assertEqual(self.services.called(pp.WIKIPEDIA_SUMMARY_URL), [])

    def test_only_english_articles(self):
        self.assertIsNone(self.profile(nominatim={"extratags": {"wikipedia": "es:Cabo May"}})["overview"])

    def test_disambiguation_pages_are_skipped(self):
        self.assertIsNone(self.profile(wikipedia={**WIKIPEDIA, "type": "disambiguation"})["overview"])

    def test_abbreviations_dont_end_a_sentence(self):
        page = {**WIKIPEDIA, "extract": "St. Marks is a town. It is near Mt. Pleasant. Third sentence."}
        self.assertEqual(self.profile(wikipedia=page)["overview"]["text"], "St. Marks is a town. It is near Mt. Pleasant.")


class PrivacyTests(ProfileTestCase):
    def test_every_service_is_told_who_asks_without_an_email(self):
        self.profile()
        for base, _, _, headers in self.services.calls:
            with self.subTest(url=base):
                self.assertEqual(headers, lookups.HEADERS)
        self.assertNotIn("@", lookups.HEADERS["User-Agent"])


class FailureTests(ProfileTestCase):
    def test_one_failing_source_leaves_the_others(self):
        profile = self.profile(ecoregion=requests.ConnectionError("down"))
        self.assertIsNone(profile["region"])
        for part in ("land_cover", "terrain", "public_lands", "overview"):
            self.assertIsNotNone(profile[part], part)

    def test_an_error_answer_counts_as_a_failure(self):
        profile = self.profile(lands={"error": {"code": 400, "message": "Invalid query"}})
        self.assertIsNone(profile["public_lands"])

    def test_everything_failing_still_returns_every_key(self):
        down = requests.Timeout("slow")
        profile = self.profile(land_cover=down, elevation=down, ecoregion=down, lands=down, nominatim=down)
        self.assertEqual(profile, dict.fromkeys(["land_cover", "terrain", "region", "public_lands", "overview"]))

    def test_a_failed_source_is_not_asked_again_for_a_while(self):
        self.profile(ecoregion=requests.ConnectionError("down"))
        profile = self.profile()  # the service is back, but the backoff holds
        self.assertIsNone(profile["region"])
        self.assertEqual(self.services.called(pp.ECOREGION_URL), [])

    def test_asked_again_after_the_backoff(self):
        self.profile(ecoregion=requests.ConnectionError("down"))
        later = lookups.time.monotonic() + lookups.FAILURE_BACKOFF_SECONDS + 1
        with mock.patch.object(lookups.time, "monotonic", return_value=later):
            self.assertIsNotNone(self.profile()["region"])


class CacheTests(ProfileTestCase):
    def test_a_repeat_search_asks_no_service(self):
        first = self.profile()
        second = self.profile()
        self.assertEqual(first, second)
        self.assertEqual(self.services.calls, [])

    def test_a_new_radius_asks_again_for_the_circle_but_not_the_point(self):
        self.profile(radius_km=8)
        self.profile(radius_km=16)
        asked = {c[0] for c in self.services.calls}
        self.assertEqual(asked, {pp.LAND_COVER_URL, pp.ELEVATION_URL, pp.PUBLIC_LANDS_URL})
