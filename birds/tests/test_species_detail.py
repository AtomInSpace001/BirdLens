"""Species detail: one bird's scores, links and recent sightings near the search."""
import re
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from urllib.parse import parse_qs, urlsplit

from unittest import mock

from django.test import TestCase
from django.urls import reverse

from birds import views
from birds.field_guide import best_weeks_words
from sightings.services.local_rates import searched_cells, week_window
from users.models import UserBird
from users.tests.test_accounts import make_user

from .helpers import StubbedSourcesMixin, assert_inline_scripts_parse, ebird_record, inat_result

SEARCH = {
    "lat": "38.935",
    "lon": "-74.906",
    "display_name": "Cape May, New Jersey",
    "radius": "10",
    "target_date": date.today().isoformat(),
}
HAWK = ("Accipiter cooperii", "Cooper's Hawk")
SWAN = ("Cygnus olor", "Mute Swan")
BUNTING = ("Passerina ciris", "Painted Bunting")
CROW = "Corvus brachyrhynchos"


def species_url(sci):
    return reverse("birds:species_detail", args=[sci])


class SpeciesDetailTests(StubbedSourcesMixin, TestCase):
    ebird_records = [
        ebird_record(*HAWK, days_ago=1, loc="Higbee Beach WMA", how_many=2),
        ebird_record(*HAWK, days_ago=4, loc="Cape May Point State Park", how_many=None),
        ebird_record(*SWAN, days_ago=0, loc="Lily Lake"),
        ebird_record(*BUNTING, days_ago=2, loc="The Beanery"),
    ]
    inat_all = [
        inat_result(*HAWK, count=90, taxon_id=5108),
        inat_result(*SWAN, count=200, taxon_id=6921),
        inat_result("Corvus brachyrhynchos", "American Crow", count=20, taxon_id=8021),
    ]
    inat_season = [inat_result(*HAWK, count=30, taxon_id=5108)]

    def get(self, sci=HAWK[0], **params):
        response = self.client.get(species_url(sci), {**SEARCH, **params})
        self.assertEqual(response.status_code, 200)
        return response

    def test_shows_names_and_photo(self):
        response = self.get()
        self.assertTemplateUsed(response, "species_detail.html")
        self.assertContains(response, '<h1 class="display">Cooper&#x27;s Hawk</h1>', html=False)
        self.assertContains(response, '<p class="sci">Accipiter cooperii</p>')
        self.assertContains(response, "https://static.inaturalist.org/photos/5108/medium.jpg")
        # The big photo is iNaturalist's 1024-pixel copy, with the 500-pixel one for small screens
        self.assertContains(response, 'src="https://static.inaturalist.org/photos/5108/large.jpg"')
        self.assertContains(response, 'srcset="https://static.inaturalist.org/photos/5108/medium.jpg 500w, '
                                      'https://static.inaturalist.org/photos/5108/large.jpg 1024w"')

    def test_the_photo_credits_its_photographer(self):
        self.assertContains(self.get(), 'Photo: <a href="https://www.inaturalist.org/photos/5108" target="_blank" '
                                        'rel="noopener">© Ann Lee (CC BY-NC)</a>, iNaturalist</figcaption>')

    def test_no_photo_means_no_credit(self):
        self.assertNotContains(self.get(sci=BUNTING[0]), "<figcaption")

    def test_links_to_inaturalist_and_wikipedia(self):
        response = self.get()
        self.assertContains(response, 'href="https://www.inaturalist.org/taxa/5108"')
        self.assertContains(response, 'href="https://en.wikipedia.org/wiki/Accipiter_cooperii"')

    def test_links_to_ebird_even_without_the_others(self):
        link = f'href="{reverse("birds:species_ebird", args=[HAWK[0]])}" target="_blank" rel="noopener">Open in eBird</a>'
        self.assertContains(self.get(), link)
        self.mocks["get_taxon_profile"].return_value = None
        self.assertContains(self.client.get(species_url(HAWK[0])), link)

    def test_last_seen_says_how_near(self):
        self.assertRegex(self.get().content.decode(), r"<dt>Last seen</dt><dd>[^<]+, within 10 miles</dd>")

    def test_the_best_time_of_day_is_said_once(self):
        html = self.get().content.decode()
        self.assertNotIn("<dt>Best time</dt>", html)
        self.assertIn('id="time-notes"', html)

    def test_presence_sentence_reflects_the_data(self):
        self.assertContains(self.get(), "Seen near here recently and in past years.")
        self.assertContains(self.get("Corvus brachyrhynchos"), "Recorded here in past years, but not seen recently.")
        self.assertContains(self.get("Genus unknownus"), "Few records near here.")

    def test_unusual_visitor_gets_a_note(self):
        self.assertContains(self.get(BUNTING[0]), "Unusual here.")
        self.assertNotContains(self.get(), "Unusual here.")

    def test_scores_are_shown(self):
        response = self.get()
        self.assertGreater(response.context["expected_score"], 0)
        self.assertEqual(response.context["confidence"], "High")
        self.assertContains(response, "<dt>Score</dt>")

    def test_back_link_returns_to_the_same_search(self):
        html = self.get().content.decode()
        start = html.index('class="back-link"')
        href = html[html.index('href="', start) + 6:html.index('"', html.index('href="', start) + 6)]
        parts = urlsplit(href.replace("&amp;", "&"))
        self.assertEqual(parts.path, reverse("birds:results"))
        params = parse_qs(parts.query)
        for key, value in SEARCH.items():
            self.assertEqual(params[key], [value])

    def test_search_radius_is_used_for_lookups(self):
        self.get()
        self.assertEqual(self.mocks["fetch_recent_sightings"].call_args.args, (38.935, -74.906, 16))

    def test_without_a_place_it_shows_the_name_and_skips_lookups(self):
        response = self.client.get(species_url(HAWK[0]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Accipiter cooperii")
        self.mocks["fetch_recent_sightings"].assert_not_called()
        self.mocks["fetch_species_counts"].assert_not_called()

    def test_upstream_failures_still_render(self):
        self.mocks["fetch_recent_sightings"].side_effect = OSError("eBird down")
        self.mocks["fetch_species_counts"].side_effect = OSError("iNaturalist down")
        response = self.get()
        self.assertContains(response, "Few records near here.")

    def test_page_scripts_parse_with_quotes_in_the_name(self):
        # "Cooper's Hawk" puts an apostrophe into the inline script
        assert_inline_scripts_parse(self, self.get().content.decode())

    def test_far_off_trip_does_not_claim_recent_or_missing_sightings(self):
        far = (date.today() + timedelta(days=90)).isoformat()
        response = self.get(target_date=far)
        self.assertContains(response, "Recorded near here in past years.")
        self.assertNotContains(response, "not seen recently")
        self.assertNotContains(response, "Unusual here.")
        self.assertFalse(response.context["has_recent"])


class ScoreRoundingTests(StubbedSourcesMixin, TestCase):
    ebird_records = [ebird_record(*SWAN, days_ago=0)]
    inat_all = [inat_result(*SWAN, count=200, taxon_id=6921)]
    local_rates = {"Mute Swan": {"rate": 0.4383, "checklists": 4521}}
    taxonomy = {"Mute Swan": SWAN[0]}

    def test_scores_round_once(self):
        # 0.65 x 0.4383 + 0.10 x 1.0 + 0.25 x 1.0 = 0.634895. Rounding to 0.635 first showed 0.64.
        response = self.client.get(species_url(SWAN[0]), SEARCH)
        self.assertRegex(response.content.decode(), r"<dt>Score</dt>\s*<dd>0\.63\s")
        rows = response.context["score_parts"]["rows"]
        self.assertEqual([r["adds"] for r in rows if r["counted"]], [Decimal("0.28"), Decimal("0.10"), Decimal("0.25")])
        # Beside the score, what it's made of
        html = response.content.decode()
        for label, adds in (("Past eBird checklists", "+0.28"), ("iNaturalist records", "+0.10"), ("Recent sightings", "+0.25")):
            self.assertIn(f'<li><span>{label}</span><span class="num">{adds}</span></li>', html)
        card = self.client.get(reverse("birds:birds_data"), SEARCH).json()["cards"][0]
        self.assertEqual(f"{card['expected_score']:.2f}", "0.63")


class SpeciesPageMatchesListTests(StubbedSourcesMixin, TestCase):
    """A bird's page must show the same score as its tile in the species list."""

    ebird_records = SpeciesDetailTests.ebird_records
    inat_all = SpeciesDetailTests.inat_all
    inat_season = SpeciesDetailTests.inat_season
    local_rates = {
        "Cooper's Hawk": {"rate": 0.12, "checklists": 340},
        "Snowy Owl": {"rate": 0.004, "checklists": 340},
        "American Crow": {"rate": 0.0, "checklists": 340},
    }
    taxonomy = {"Cooper's Hawk": HAWK[0], "Snowy Owl": "Bubo scandiacus", "American Crow": CROW}

    def page(self, sci):
        response = self.client.get(species_url(sci), SEARCH)
        self.assertEqual(response.status_code, 200)
        return response

    def test_every_species_matches_its_tile(self):
        cards = self.client.get(reverse("birds:birds_data"), SEARCH).json()["cards"]
        self.assertEqual(len(cards), 5)
        for card in cards:
            context = self.page(card["scientific_name"]).context
            for key in ("expected_score", "confidence", "common_name",
                        "has_recent", "has_historical", "rarity_event", "category", "photo_appeal"):
                self.assertEqual(context[key], card[key], f"{key} differs for {card['scientific_name']}")

    def test_local_checklist_share_is_shown(self):
        response = self.page(HAWK[0])
        self.assertContains(response, "12% of 340 reported it")

    def test_tiny_shares_read_as_under_one_percent(self):
        self.assertContains(self.page("Bubo scandiacus"), "under 1% of 340 reported it")

    def test_no_local_reports_reads_as_none(self):
        response = self.page(CROW)
        self.assertEqual(response.context["expected_score"], 0.0)
        inat = self.rows(response)["iNaturalist records"]
        self.assertEqual(inat["weight"], "not counted")
        self.assertIn("no local eBird checklist reported it", inat["detail"])
        self.assertContains(response, "None of 340 reported it")

    def rows(self, response):
        return {row["label"]: row for row in response.context["score_parts"]["rows"]}

    def test_score_parts_add_up_to_the_score_on_every_page(self):
        cards = self.client.get(reverse("birds:birds_data"), SEARCH).json()["cards"]
        for card in cards:
            parts = self.page(card["scientific_name"]).context["score_parts"]
            adds = sum(row["adds"] for row in parts["rows"] if row["counted"])
            shown = Decimal(str(card["expected_score"])).quantize(Decimal("0.01"), ROUND_HALF_UP)
            self.assertEqual(adds, shown, card["scientific_name"])

    def test_with_enough_local_checklists_inaturalist_counts_ten_percent(self):
        rows = self.rows(self.page(HAWK[0]))
        checklists = rows["eBird checklists, past years"]
        self.assertEqual((checklists["value"], checklists["weight"]), ("0.12", "65%"))
        self.assertEqual(rows["iNaturalist records"]["weight"], "10%")
        recent = rows["Recent eBird sightings"]
        self.assertEqual(recent["weight"], "25%")
        self.assertTrue(recent["detail"].startswith("Last seen "))

    def test_inaturalist_wording_counts_and_ranks_read_naturally(self):
        rows = {name: self.rows(self.page(sci))["iNaturalist records"]["detail"]
                for name, sci in (("crow", CROW), ("hawk", HAWK[0]))}
        # The crow has the fewest iNaturalist records of these birds
        self.assertTrue(rows["crow"].startswith("20 records nearby, fewer than any other bird here"), rows["crow"])
        self.assertNotIn("0% of birds", rows["crow"])

    def test_breakdown_explains_where_the_checklists_come_from(self):
        start, end = week_window(date.today())
        note = self.page(HAWK[0]).context["score_parts"]["local_note"]
        cells = searched_cells(38.935, -74.906, 16)  # 10 miles
        self.assertGreater(len(cells), 1)
        self.assertIn(f"the {len(cells)} grid squares your search touches", note)
        self.assertIn(f"{start.strftime('%B')} {start.day} to {end.strftime('%B')} {end.day}", note)
        self.assertIn("2010 to 2025", note)

    def test_a_thin_place_says_its_shares_come_from_around_it(self):
        self.mocks["get_local_checklists"].return_value = 6
        rates = {"Cooper's Hawk": (0.2, 0.12, 1), "American Crow": (0.1, 0.16, 0)}
        self.mocks["get_area_rates"].return_value = (50, {
            name: {"rate": rate, "area_rate": area, "own_detections": mine, "own_checklists": 6, "checklists": 119}
            for name, (rate, area, mine) in rates.items()}, frozenset())
        response = self.page(HAWK[0])
        row = self.rows(response)["eBird checklists, past years"]
        self.assertEqual(row["detail"], "12% of 119 reported it within 50 miles, and 1 of the 6 here")
        self.assertEqual(row["value"], "0.20")
        self.assertEqual(self.rows(self.page(CROW))["eBird checklists, past years"]["detail"],
                         "16% of 119 reported it within 50 miles, and none of the 6 here")
        note = response.context["score_parts"]["local_note"]
        self.assertIn("only 6 eBird checklists near here", note)
        self.assertIn("the 119 within 50 miles", note)

    def test_far_off_dates_leave_recent_sightings_out(self):
        far = {**SEARCH, "target_date": (date.today() + timedelta(days=60)).isoformat()}
        recent = self.rows(self.client.get(species_url(HAWK[0]), far))["Recent eBird sightings"]
        self.assertEqual(recent["weight"], "not counted")
        self.assertIn("four weeks away", recent["detail"])

    def test_bird_known_only_from_local_data_uses_its_common_name(self):
        context = self.page("Bubo scandiacus").context
        self.assertEqual(context["common_name"], "Snowy Owl")
        self.assertTrue(context["has_historical"])

    def test_opening_a_bird_from_the_list_reuses_its_lookups(self):
        self.client.get(reverse("birds:birds_data"), SEARCH)
        self.page(HAWK[0])
        self.page(SWAN[0])
        for name in ("fetch_recent_sightings", "fetch_species_counts"):
            self.assertEqual(self.mocks[name].call_count, 1, name)

    def test_a_failed_lookup_is_not_reused(self):
        self.mocks["fetch_species_counts"].side_effect = OSError("iNaturalist down")
        self.page(HAWK[0])
        self.mocks["fetch_species_counts"].side_effect = None
        self.assertEqual(self.page(HAWK[0]).context["taxon_id"], 5108)
        self.assertEqual(self.mocks["fetch_species_counts"].call_count, 2)


def guide_url(sci):
    return reverse("birds:species_guide", args=[sci])


SOUNDS = {"source": "xeno-canto", "sounds": [{
    "label": "Song", "file": "https://xeno-canto.org/1/download", "page": "https://xeno-canto.org/1",
    "recordist": "Ann Recordist", "place": "Cape May, United States", "catalogue": "XC1",
    "licence": "CC BY-NC-SA 4.0", "licence_url": "https://creativecommons.org/licenses/by-nc-sa/4.0/",
    "length": "0:30",
}]}
WIKI = {"title": "Cooper's hawk", "url": "https://en.wikipedia.org/wiki/Cooper%27s_hawk",
        "habitat": "Woodland.", "behavior": "Ambush hunter.", "diet": "Birds.", "voice": None}
# A bird around in autumn: 30 of 100 checklists in weeks 36-44
YEAR = [{"wk": wk, "checklists": 100, "detections": 30 if 36 <= wk <= 44 else 1} for wk in range(1, 53)]


def day_parts(rates, season="fall", area="here"):
    """get_time_of_day's answer, 200 checklists in each part of the day."""
    keys = ["before_sunrise", "early", "mid_morning", "midday", "late", "after_sunset"]
    labels = ["Before sunrise", "First 2 hours after sunrise", "Mid-morning", "Midday",
              "Last 2 hours before sunset", "After sunset"]
    return {"season": season, "area": area, "parts": [
        {"key": k, "label": label, "checklists": 200, "detections": round(r * 200), "rate": r, "thin": False}
        for k, label, r in zip(keys, labels, rates)]}


HAWK_DAY = day_parts([0.0, 0.1, 0.3, 0.2, 0.1, 0.0])
SQUARES = [{"corners": [[38.9, -75.0], [38.9, -74.8], [39.1, -74.8], [39.1, -75.0]], "checklists": 400,
            "detections": 60, "rate": 0.15, "thin": False, "here": True}]
# get_best_places' answer: a hotspot with the bird on 30% of its checklists in week 39
BEST_PLACE = {"loc_id": "L1", "name": "Cape May Point SP", "state": "New Jersey", "state_code": "US-NJ",
              "lat": 38.93, "lon": -74.96, "week": 39, "weeks": (37, 42), "detections": 120, "checklists": 400,
              "score": 0.25}
# The hotspot files: Higbee Beach, 5 km from the search, reports it on 15 of 100 checklists
NAMED = {"L2": {"name": "Higbee Beach", "lat": 38.96, "lon": -74.96, "state_code": "US-NJ", "state": "New Jersey"}}
RATES = {"L2": {"checklists": 100, "detections": 15}}
HOTSPOTS = [{"loc_id": "L2", "name": "Higbee Beach", "lat": 38.96, "lon": -74.96, "distance_km": 5.4,
             "checklists": 100, "rate": 0.15}]


def named(loc, name, north_km=0.0, east_km=0.0):
    """hotspot_names' entry for a hotspot this far from the search."""
    return {loc: {"name": name, "lat": 38.935 + north_km / 111.2, "lon": -74.906 + east_km / 86.5,
                  "state_code": "US-NJ", "state": "New Jersey"}}


class SpeciesGuideTests(StubbedSourcesMixin, TestCase):
    sounds = SOUNDS
    wiki_sections = WIKI
    local_year = YEAR
    national_year = YEAR
    time_of_day = HAWK_DAY
    local_squares = SQUARES
    species_code = "coohaw"
    hotspot_rates = RATES
    named_hotspots = NAMED
    taxonomy = {"Cooper's Hawk": HAWK[0]}

    def guide(self, sci=HAWK[0], **params):
        query = {"common_name": HAWK[1], "radius": "10", "target_date": "2026-09-14",
                 "lat": "38.935", "lon": "-74.906", **params}
        response = self.client.get(guide_url(sci), {k: v for k, v in query.items() if v is not None})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_answers_with_season_sounds_and_wikipedia(self):
        guide = self.guide()
        self.assertEqual(guide["sounds"], SOUNDS)
        self.assertEqual(guide["wiki"], WIKI)
        season = guide["season"]
        self.assertEqual(len(season["weeks"]), 52)
        self.assertEqual(season["trip_week"], 38)
        self.assertEqual(season["peak"], 0.3)
        self.assertTrue(season["summary"].startswith("Best here from"), season["summary"])
        self.assertTrue(season["trip_note"].startswith("Your trip is in its best season here"))

    def test_lookups_use_the_search_and_the_birds_names(self):
        self.guide()
        self.mocks["get_sounds"].assert_called_once_with(HAWK[0])
        self.mocks["get_wiki_sections"].assert_called_once_with(HAWK[1], HAWK[0])
        lat, lon, radius_km, names = self.mocks["get_local_year"].call_args.args
        self.assertEqual((lat, lon, radius_km), (38.935, -74.906, 16))
        self.assertEqual(names, {"Cooper's Hawk"})

    def test_older_dataset_names_are_looked_up_too(self):
        # The dataset predates the split that made Willet "Saltmarsh Willet"
        self.client.get(guide_url("Tringa semipalmata"), {"common_name": "Saltmarsh Willet", "lat": "39", "lon": "-74"})
        self.assertEqual(self.mocks["get_local_year"].call_args.args[3], {"Saltmarsh Willet", "Willet"})

    def test_without_a_place_the_year_is_across_its_range(self):
        guide = self.guide(lat=None, lon=None)
        self.assertIsNone(guide["season"])
        self.mocks["get_local_year"].assert_not_called()
        self.mocks["get_national_season"].assert_called_once_with({"Cooper's Hawk"})
        national = guide["national_season"]
        self.assertTrue(national["summary"].startswith("Best across its US range from"), national["summary"])
        self.assertEqual(national["trip_note"], "")
        self.assertEqual(guide["sounds"], SOUNDS)

    def test_with_a_place_there_is_no_range_year(self):
        self.assertIsNone(self.guide()["national_season"])
        self.mocks["get_national_season"].assert_not_called()

    def test_without_a_place_it_names_the_best_places_across_the_us(self):
        self.mocks["get_best_places"].return_value = {"places": [BEST_PLACE]}
        guide = self.guide(lat=None, lon=None)
        self.mocks["get_best_places"].assert_called_once_with({"Cooper's Hawk"})
        found = guide["best_places"]
        self.assertEqual(found["apart_miles"], 37)
        place = found["places"][0]
        day = views._next_week_day(39, date.today())
        self.assertEqual(place, {
            "name": "Cape May Point SP", "state": "New Jersey", "loc_id": "L1", "lat": 38.93, "lon": -74.96,
            "rate": 0.3, "checklists": 400, "date": day.isoformat(),
            **best_weeks_words((37, 42), 39, day.isocalendar()[0]),
        })
        self.assertIn("September", place["peak"])

    def test_with_a_place_there_are_no_best_places(self):
        self.assertIsNone(self.guide()["best_places"])
        self.mocks["get_best_places"].assert_not_called()

    def test_a_bird_ebird_hides_gets_no_best_places_either(self):
        guide = self.guide(sci="Strix nebulosa", common_name="Great Gray Owl", lat=None, lon=None)
        self.assertIsNone(guide["best_places"])
        self.mocks["get_best_places"].assert_not_called()

    def test_without_places_to_rank_it_doesnt_look(self):
        self.mocks["places_available"].return_value = False
        self.assertIsNone(self.guide(lat=None, lon=None)["best_places"])
        self.mocks["places_available"].assert_called_once_with({"Cooper's Hawk"})
        self.mocks["get_best_places"].assert_not_called()

    def test_best_places_fail_on_their_own(self):
        self.mocks["get_best_places"].side_effect = RuntimeError("broke")
        guide = self.guide(lat=None, lon=None)
        self.assertIsNone(guide["best_places"])
        self.assertIsNotNone(guide["national_season"])

    def test_time_of_day_comes_with_its_words(self):
        tod = self.guide()["time_of_day"]
        self.assertEqual(tod["parts"], HAWK_DAY["parts"])
        self.assertEqual(tod["headline"], "Mid-morning")
        self.assertEqual(tod["where"], "here in fall")
        self.assertFalse(tod["best_season"])
        self.assertTrue(tod["summary"].startswith("Best in mid-morning here in fall: reported on 30%"), tod["summary"])
        lat, lon, names, day = self.mocks["get_time_of_day"].call_args.args
        self.assertEqual((lat, lon, names, day), (38.935, -74.906, {"Cooper's Hawk"}, date(2026, 9, 14)))

    def test_the_best_chance_time_is_in_its_best_season_whatever_the_trip(self):
        # The trip is in fall, its best season: the same parts, said to be its best season's
        best = self.guide()["best_time"]
        self.assertEqual((best["parts"], best["best_season"]), (HAWK_DAY["parts"], True))
        self.assertEqual((best["headline"], best["where"]), ("Mid-morning", "here in fall, its best season"))
        # A summer trip, while it's still about (10 in 100, a third of its fall peak): the
        # time of day section keeps the trip's summer; the best chance is fall's
        self.mocks["get_local_year"].return_value = [{**w, "detections": 10 if 23 <= w["wk"] <= 35 else w["detections"]}
                                                     for w in YEAR]
        summer = day_parts([0.0, 0.3, 0.1, 0.05, 0.05, 0.0], season="summer")
        self.mocks["get_time_of_day"].side_effect = lambda lat, lon, names, day: (
            summer if day.month in (6, 7, 8) else HAWK_DAY)
        guide = self.guide(target_date="2026-07-15")
        self.assertEqual((guide["time_of_day"]["season"], guide["time_of_day"]["best_season"]), ("summer", False))
        self.assertEqual((guide["best_time"]["season"], guide["best_time"]["best_season"]), ("fall", True))
        self.assertEqual(guide["best_time"]["headline"], "Mid-morning")

    def test_with_too_few_checklists_in_its_season_the_best_chance_keeps_the_trips(self):
        few = day_parts([0.0] * 6)
        for part in few["parts"]:
            part.update(checklists=3, detections=0, thin=True)
        self.mocks["get_time_of_day"].side_effect = lambda lat, lon, names, day: (
            few if day.month in (8, 9, 10, 11) else day_parts([0.0, 0.1, 0.3, 0.2, 0.1, 0.0], season="winter"))
        best = self.guide(target_date="2026-01-15")["best_time"]
        self.assertEqual((best["season"], best["best_season"]), ("winter", False))

    def test_without_a_place_time_of_day_reads_its_range(self):
        self.guide(lat=None, lon=None)
        self.assertEqual(self.mocks["get_time_of_day"].call_args.args[:2], (None, None))

    def test_out_of_season_it_gives_the_time_of_day_in_its_best_season(self):
        # A fall bird asked about in January: nothing then, so its peak week's season
        winter = day_parts([0.0] * 6, season="winter")
        self.mocks["get_time_of_day"].side_effect = lambda lat, lon, names, day: (
            winter if day.month in (12, 1, 2) else HAWK_DAY)
        guide = self.guide(target_date="2026-01-15")
        tod = guide["time_of_day"]
        self.assertEqual(guide["best_time"], tod)
        self.assertTrue(tod["best_season"])
        self.assertEqual(tod["season"], "fall")
        self.assertTrue(tod["summary"].startswith("Best in mid-morning here in fall, its best season:"), tod["summary"])
        self.assertEqual(self.mocks["get_time_of_day"].call_args.args[3], date(2026, 9, 3))   # peak week 36

    def test_a_few_strays_in_the_trips_season_dont_count(self):
        # Reported a little in winter (1 in 100), but its season is fall (30 in 100)
        trace = day_parts([0.0, 0.0, 0.0, 0.0, 0.0, 0.01], season="winter")
        self.mocks["get_time_of_day"].side_effect = lambda lat, lon, names, day: (
            trace if day.month in (12, 1, 2) else HAWK_DAY)
        tod = self.guide(target_date="2026-01-15")["time_of_day"]
        self.assertEqual((tod["season"], tod["best_season"]), ("fall", True))

    def test_without_a_place_its_season_is_its_ranges(self):
        winter = day_parts([0.0] * 6, season="winter", area="range")
        self.mocks["get_time_of_day"].side_effect = lambda lat, lon, names, day: (
            winter if day.month in (12, 1, 2) else HAWK_DAY)
        tod = self.guide(lat=None, lon=None, target_date="2026-01-15")["time_of_day"]
        self.assertTrue(tod["best_season"])
        self.mocks["get_local_year"].assert_not_called()
        self.mocks["get_national_season"].assert_called_once_with({"Cooper's Hawk"})

    def test_in_season_it_keeps_the_trips_season(self):
        self.guide()
        self.assertEqual(self.mocks["get_time_of_day"].call_count, 1)

    def test_no_time_of_day_data_means_null(self):
        self.mocks["get_time_of_day"].return_value = None
        self.mocks["get_local_year"].return_value = None
        guide = self.guide()
        self.assertIsNone(guide["time_of_day"])
        self.assertIsNone(guide["best_time"])

    def test_a_bad_place_is_ignored(self):
        self.assertIsNone(self.guide(lat="north", lon="-74")["season"])
        self.assertIsNone(self.guide(lat="95", lon="-74")["season"])
        self.mocks["get_local_year"].assert_not_called()

    def test_outside_the_local_data_there_is_no_season(self):
        self.mocks["get_local_year"].return_value = None
        guide = self.guide()
        self.assertIsNone(guide["season"])
        self.assertEqual(guide["wiki"], WIKI)

    def test_each_part_fails_on_its_own(self):
        for name, part in (("get_sounds", "sounds"), ("get_wiki_sections", "wiki"), ("get_local_year", "season"),
                           ("get_time_of_day", "time_of_day")):
            with self.subTest(part):
                self.mocks[name].side_effect = RuntimeError(f"{part} broke")
                guide = self.guide()
                self.assertIsNone(guide[part])
                others = {"sounds", "wiki", "season", "time_of_day"} - {part}
                self.assertTrue(all(guide[other] for other in others), guide)
                self.mocks[name].side_effect = None

    def test_where_nearby_in_its_best_weeks(self):
        spots = self.guide()["spots"]
        self.assertFalse(spots["sensitive"])
        self.assertEqual(spots["hotspots"], HOTSPOTS)
        squares = spots["squares"]
        self.assertEqual(squares["squares"], SQUARES)
        # Weeks 36-44 tie at 30%: the first is its peak, pooled with the weeks around it
        self.assertEqual((squares["week"], squares["best_weeks"]), (36, True))
        self.assertEqual((squares["from"], squares["to"]), ("August 17", "September 13"))
        lat, lon, names, wk = self.mocks["get_local_squares"].call_args.args
        self.assertEqual((lat, lon, names, wk), (38.935, -74.906, {"Cooper's Hawk"}, 36))
        # The hotspots are those of the same weeks, not the trip's (week 38)
        self.mocks["get_hotspot_rates"].assert_called_once_with({"Cooper's Hawk"}, 36)
        self.assertEqual({k: spots[k] for k in ("week", "best_weeks", "from", "to", "km")},
                         {"week": 36, "best_weeks": True, "from": "August 17", "to": "September 13", "km": 50})
        # A shoot planned from the list is for the next of its best weeks
        self.assertEqual(spots["day"], views._next_week_day(36, date.today()).isoformat())

    def test_a_plain_radius_reads_its_own_circle(self):
        self.assertEqual(self.guide()["spots"]["squares"]["km"], 50)
        self.mocks["wide_radius_miles"].assert_not_called()
        self.assertEqual(self.mocks["get_local_year"].call_args.args[2], 16)   # 10 miles
        self.assertEqual(self.mocks["get_local_squares"].call_args.kwargs["extent_km"], 50)

    def test_a_wide_area_reads_the_circle_its_checklists_size(self):
        guide = self.guide(area="wide")
        self.mocks["wide_radius_miles"].assert_called_once_with(38.935, -74.906)
        self.assertEqual(self.mocks["get_local_year"].call_args.args[2], 121)   # 75 miles
        self.assertEqual(self.mocks["get_local_squares"].call_args.kwargs["extent_km"], 121)
        self.assertEqual(guide["spots"]["squares"]["km"], 121)
        self.assertTrue(guide["season"]["summary"].startswith("Best here from"), guide["season"]["summary"])
        self.assertEqual(guide["spots"]["km"], 121)

    def test_hotspots_reach_as_far_as_the_map(self):
        self.mocks["hotspot_names"].return_value = {**NAMED, **named("L3", "Far Marsh", north_km=100)}
        self.mocks["get_hotspot_rates"].return_value = {**RATES, "L3": {"checklists": 100, "detections": 50}}
        self.assertEqual([h["name"] for h in self.guide()["spots"]["hotspots"]], ["Higbee Beach"])
        self.assertEqual([h["name"] for h in self.guide(area="wide")["spots"]["hotspots"]], ["Far Marsh", "Higbee Beach"])

    def test_a_wide_area_without_the_data_to_size_it_keeps_the_radius(self):
        self.mocks["wide_radius_miles"].return_value = None
        self.guide(area="wide")
        self.assertEqual(self.mocks["get_local_year"].call_args.args[2], 16)

    def test_a_wide_area_needs_a_place(self):
        self.guide(lat=None, lon=None, area="wide")
        self.mocks["wide_radius_miles"].assert_not_called()

    def test_reads_the_places_year_once_for_every_part(self):
        self.mocks["get_time_of_day"].return_value = None
        self.guide()
        self.assertEqual(self.mocks["get_local_year"].call_count, 1)

    def test_a_bird_with_no_best_weeks_maps_the_trips_weeks(self):
        self.mocks["get_local_year"].return_value = [{"wk": wk, "checklists": 100, "detections": 0}
                                                     for wk in range(1, 53)]
        spots = self.guide()["spots"]
        self.assertEqual((spots["squares"]["week"], spots["squares"]["best_weeks"]), (38, False))
        self.assertEqual((spots["week"], spots["best_weeks"], spots["day"]), (38, False, "2026-09-14"))
        self.mocks["get_hotspot_rates"].assert_called_once_with({"Cooper's Hawk"}, 38)

    def test_a_bird_ebird_hides_gets_no_places(self):
        guide = self.guide(sci="Strix nebulosa", common_name="Great Gray Owl")
        self.assertEqual(guide["spots"], {"sensitive": True, "squares": None, "hotspots": None, "km": 50})
        self.mocks["get_local_squares"].assert_not_called()
        self.mocks["get_hotspot_rates"].assert_not_called()
        self.assertIsNotNone(guide["time_of_day"])

    def test_without_a_place_there_is_no_where_nearby(self):
        self.assertIsNone(self.guide(lat=None, lon=None)["spots"])
        self.mocks["get_hotspot_rates"].assert_not_called()

    def test_hotspots_come_most_likely_first(self):
        self.mocks["hotspot_names"].return_value = {
            **named("L10", "Busy", east_km=3), **named("L11", "Likely", north_km=20), **named("L12", "Thin", east_km=1),
            **named("L13", "Never", east_km=2), **named("L14", "Far", north_km=60), **named("L17", "Tie", east_km=9),
            **named("L15", "Marsh Farm (Limited access)", east_km=4), **named("L16", "Unnamed", east_km=5)}
        rates = {
            "L10": {"checklists": 400, "detections": 80},
            "L11": {"checklists": 50, "detections": 30},
            "L12": {"checklists": 49, "detections": 40},      # one short of a share worth showing
            "L13": {"checklists": 300, "detections": 0},      # never reported in these weeks
            "L14": {"checklists": 100, "detections": 90},     # beyond 50 km
            "L15": {"checklists": 100, "detections": 50},     # the public can't get in
            "L17": {"checklists": 100, "detections": 20},     # Busy's share, from fewer checklists
            "L99": {"checklists": 100, "detections": 90},     # not in the names file
        }
        self.mocks["get_hotspot_rates"].return_value = rates
        hotspots = self.guide()["spots"]["hotspots"]
        self.assertEqual([(h["name"], h["rate"], h["checklists"]) for h in hotspots],
                         [("Likely", 0.6, 50), ("Busy", 0.2, 400), ("Tie", 0.2, 100)])
        self.assertAlmostEqual(hotspots[1]["distance_km"], 3.0, delta=0.1)
        # The files' answer is cached: it's left as it was
        self.assertEqual(rates["L10"], {"checklists": 400, "detections": 80})

    def test_lists_at_most_twenty_hotspots(self):
        self.mocks["hotspot_names"].return_value = {k: v for i in range(25) for k, v in named(f"L{i}", f"Spot {i}", east_km=i).items()}
        self.mocks["get_hotspot_rates"].return_value = {f"L{i}": {"checklists": 100, "detections": 50 - i} for i in range(25)}
        hotspots = self.guide()["spots"]["hotspots"]
        self.assertEqual([h["name"] for h in hotspots], [f"Spot {i}" for i in range(20)])

    def test_without_the_hotspot_files_there_are_no_hotspots(self):
        for mocked in ("get_hotspot_rates", "hotspot_names"):
            with self.subTest(mocked):
                self.mocks[mocked].return_value = None
                spots = self.guide()["spots"]
                self.assertIsNone(spots["hotspots"])
                self.assertEqual(spots["squares"]["squares"], SQUARES)
                self.mocks[mocked].return_value = {"get_hotspot_rates": RATES, "hotspot_names": NAMED}[mocked]

    def test_where_nearby_parts_fail_on_their_own(self):
        self.mocks["get_hotspot_rates"].side_effect = RuntimeError("file broke")
        spots = self.guide()["spots"]
        self.assertIsNone(spots["hotspots"])
        self.assertEqual(spots["squares"]["squares"], SQUARES)
        self.mocks["get_hotspot_rates"].side_effect = None
        self.mocks["get_local_squares"].side_effect = RuntimeError("file broke")
        spots = self.guide()["spots"]
        self.assertIsNone(spots["squares"])
        self.assertEqual(spots["hotspots"], HOTSPOTS)

    def test_hotspots_name_your_other_wanted_birds_there(self):
        user = make_user()
        self.client.force_login(user)
        for sci, common, more in (("Tringa semipalmata", "Willet", {}), ("Arenaria interpres", "Ruddy Turnstone", {}),
                                  ("Calidris alba", "Sanderling", {}), ("Calidris canutus", "Red Knot", {}),
                                  ("Calidris alpina", "Dunlin", {}),
                                  (HAWK[0], HAWK[1], {}),                                 # this page's bird
                                  ("Limosa fedoa", "Marbled Godwit", {"found_on": date(2026, 5, 1)}),  # found already
                                  ("Strix nebulosa", "Great Gray Owl", {})):               # eBird hides where
            UserBird.objects.create(user=user, scientific_name=sci, common_name=common, saved=True, **more)
        self.mocks["get_rates_at"].return_value = ({"L2": 100}, {
            ("L2", "Willet"): 50, ("L2", "Ruddy Turnstone"): 40, ("L2", "Sanderling"): 35, ("L2", "Red Knot"): 35,
            ("L2", "Dunlin"): 4})   # under 5%: not worth naming
        hotspot = self.guide()["spots"]["hotspots"][0]
        self.assertEqual(hotspot["also"], [{"sci": "Tringa semipalmata", "common": "Willet", "rate": 0.5},
                                           {"sci": "Arenaria interpres", "common": "Ruddy Turnstone", "rate": 0.4},
                                           {"sci": "Calidris canutus", "common": "Red Knot", "rate": 0.35}])
        self.assertEqual(hotspot["also_more"], 1)   # Sanderling
        (loc_ids, names, wk), _ = self.mocks["get_rates_at"].call_args
        self.assertEqual((loc_ids, names), (["L2"], {"Willet", "Ruddy Turnstone", "Sanderling", "Red Knot", "Dunlin"}))
        self.assertEqual(wk, self.guide()["spots"]["week"])

    def test_hotspots_look_as_before_without_wanted_birds(self):
        self.assertEqual(self.guide()["spots"]["hotspots"], HOTSPOTS)   # signed out
        self.client.force_login(make_user())
        self.assertEqual(self.guide()["spots"]["hotspots"], HOTSPOTS)   # nothing on the list
        self.mocks["get_rates_at"].assert_not_called()
        UserBird.objects.create(user=make_user("bo@example.com"), scientific_name="Calidris alba",
                                common_name="Sanderling", saved=True)
        self.client.force_login(UserBird.objects.get().user)
        self.mocks["get_rates_at"].return_value = None   # the files can't be read
        self.assertEqual(self.guide()["spots"]["hotspots"], HOTSPOTS)

    def test_the_range_year_fails_on_its_own(self):
        self.mocks["get_national_season"].side_effect = RuntimeError("broke")
        guide = self.guide(lat=None, lon=None)
        self.assertIsNone(guide["national_season"])
        self.assertEqual(guide["time_of_day"]["headline"], "Mid-morning")


class MissingInSpringTests(StubbedSourcesMixin, TestCase):
    """The data has no Greater Sage-Grouse from February to May: that isn't 0%."""
    GROUSE = "Centrocercus urophasianus"
    inat_all = [inat_result(GROUSE, "Greater Sage-Grouse", count=200, taxon_id=1264)]
    taxonomy = {"Greater Sage-Grouse": GROUSE, "Common Raven": "Corvus corax"}
    local_checklists = 400
    local_year = YEAR

    def setUp(self):
        super().setUp()
        self.mocks["get_local_rates"].side_effect = lambda lat, lon, km, day: {
            "Greater Sage-Grouse": {"rate": 0.04 if day.month > 5 else 0.0, "checklists": 340},
            "Common Raven": {"rate": 0.6, "checklists": 340}}

    def checklists_row(self, day):
        response = self.client.get(species_url(self.GROUSE), {**SEARCH, "target_date": day})
        row = next(r for r in response.context["score_parts"]["rows"] if r["label"] == "eBird checklists, past years")
        return row["detail"]

    def test_in_spring_it_goes_by_august(self):
        self.assertEqual(self.checklists_row("2027-04-15"),
                         "4% of 340 reported it in August, as it's missing from the data for your dates")
        self.assertEqual(self.checklists_row("2027-07-15"), "4% of 340 reported it")
        # Neither last on the list, by April's 0%, nor first, by iNaturalist alone
        cards = self.client.get(reverse("birds:birds_data"), {**SEARCH, "target_date": "2027-04-15"}).json()["cards"]
        self.assertEqual([c["common_name"] for c in cards], ["Common Raven", "Greater Sage-Grouse"])
        self.assertGreater(cards[1]["expected_score"], 0)

    def test_in_a_thin_place_it_goes_by_the_area_in_august(self):
        self.mocks["get_local_checklists"].return_value = 10
        area = {name: {"rate": rate, "checklists": 900, "own_detections": 0, "own_checklists": 10, "area_rate": rate}
                for name, rate in (("Greater Sage-Grouse", 0.05), ("Common Raven", 0.5))}
        self.mocks["get_area_rates"].return_value = (40, area, frozenset(area))
        self.assertEqual(self.checklists_row("2027-04-15"),
                         "5% of 900 reported it within 40 miles in August, as it's missing from the data for your dates")

    def test_without_augusts_either_the_checklists_dont_count(self):
        self.mocks["get_local_checklists"].return_value = 10   # and no area
        self.assertEqual(self.checklists_row("2027-04-15"), "It's missing from the data for your dates")

    def test_the_guide_says_so(self):
        params = {"common_name": "Greater Sage-Grouse", "lat": "40.73", "lon": "-106.28", "target_date": "2027-04-15"}
        season = self.client.get(guide_url(self.GROUSE), params).json()["season"]
        self.assertEqual(season["missing"], "February to May")
        self.assertIn("Those weeks are left blank", season["missing_note"])


class NextWeekDayTests(TestCase):
    """The day a best place's link plans a trip for: its peak week's next Thursday."""

    def test_a_week_still_to_come_this_year(self):
        self.assertEqual(views._next_week_day(39, date(2026, 6, 1)), date(2026, 9, 24))

    def test_while_its_weeks_are_under_way_it_is_today(self):
        self.assertEqual(views._next_week_day(39, date(2026, 9, 30)), date(2026, 9, 30))

    def test_once_they_are_over_it_is_next_year(self):
        self.assertEqual(views._next_week_day(39, date(2026, 10, 20)), date(2027, 9, 30))

    def test_in_early_january_last_years_week_52_is_still_under_way(self):
        self.assertEqual(views._next_week_day(52, date(2027, 1, 2)), date(2027, 1, 2))
        self.assertEqual(views._next_week_day(1, date(2026, 12, 20)), date(2027, 1, 7))


class SpeciesFieldGuidePageTests(StubbedSourcesMixin, TestCase):
    inat_all = [inat_result(*HAWK, count=90, taxon_id=5108)]

    def test_sections_appear_in_trip_planning_order(self):
        html = self.client.get(species_url(HAWK[0]), SEARCH).content.decode()
        order = [">Your best chance</h2>", ">When to see it here</h2>", ">What time of day</h2>", ">Listen</h2>",
                 ">In the field</h2>", ">Where to look</h3>", ">What it does</h3>", ">Photographing it</h3>",
                 ">About this species</h2>"]
        positions = [html.index(heading) for heading in order]
        self.assertEqual(positions, sorted(positions))

    def test_family_notes_are_shown(self):
        response = self.client.get(species_url(HAWK[0]), SEARCH)
        notes = response.context["field_notes"]
        self.assertEqual(notes["family"], "Accipitridae")
        self.assertContains(response, notes["approach"])
        self.assertContains(response, "LeBird field notes for Hawks, Eagles, and Kites: general guidance for the family")

    def test_birds_without_family_notes_get_their_groups(self):
        response = self.client.get(species_url("Coccyzus americanus"), SEARCH)
        self.assertIsNone(response.context["field_notes"]["family"])
        self.assertContains(response, "general guidance for birds of this kind")

    def test_every_sound_player_carries_the_playback_note(self):
        self.assertContains(self.client.get(species_url(HAWK[0]), SEARCH),
                            "Don't play recordings to call birds in")

    def test_without_a_place_the_year_is_across_the_us(self):
        response = self.client.get(species_url(HAWK[0]))
        self.assertNotContains(response, ">When to see it here</h2>")
        self.assertContains(response, ">When to see it across the US</h2>")
        self.assertNotContains(response, 'id="season-trip-mark"')
        self.assertContains(response, "Photographing it")
        self.assertContains(response, "<dt>Light</dt><dd>Forgiving: low sun behind you")
        assert_inline_scripts_parse(self, response.content.decode())

    def test_with_a_place_the_picker_waits_behind_change_place(self):
        html = self.client.get(species_url(HAWK[0]), SEARCH).content.decode()
        self.assertIn('id="change-place" aria-expanded="false" aria-controls="place-picker"', html)
        self.assertIn('id="place-picker" autocomplete="off" novalidate hidden>', html)

    def test_the_best_chance_doesnt_ask_for_a_day(self):
        html = self.client.get(species_url(HAWK[0]), SEARCH).content.decode()
        self.assertIn("Near <strong>Cape May, New Jersey</strong>, within 10 miles.\n", html)
        self.assertNotIn('id="place-date"', html)
        # Another place keeps the page's day, for the rest of the page
        self.assertIn(f'var day = "{SEARCH["target_date"]}";', html)
        self.assertIn("<dt>Best hotspot</dt>", html)

    def test_a_wide_area_names_its_miles_and_has_no_score(self):
        html = self.client.get(species_url(HAWK[0]), {**SEARCH, "area": "wide"}).content.decode()
        self.mocks["wide_radius_miles"].assert_called_once_with(38.935, -74.906)
        self.assertIn("Around <strong>Cape May, New Jersey</strong>, within 75 miles", html)
        self.assertIn(">When to see it within 75 miles</h2>", html)
        self.assertIn("12-mile grid squares within 75 miles of Cape May, New Jersey", html)
        self.assertNotIn("the farthest eBird looks", html)   # the hotspots reach as far as the map
        # A score is for a planner's radius, so a wide area doesn't look one up
        self.assertNotIn("<dt>Score</dt>", html)
        self.mocks["fetch_species_counts"].assert_not_called()
        self.mocks["fetch_recent_sightings"].assert_not_called()
        self.assertIn('params.set("area", "wide")', html)
        self.assertIn("radius: 75 * LeBirdMap.KM_PER_MILE * 1000", html)
        assert_inline_scripts_parse(self, html)

    def test_a_wide_area_stays_off_the_links_that_carry_the_radius(self):
        html = self.client.get(species_url(HAWK[0]), {**SEARCH, "area": "wide"}).content.decode()
        hrefs = re.findall(r'href="([^"]*)"', html)
        self.assertTrue([h for h in hrefs if "radius=10" in h])
        self.assertEqual([h for h in hrefs if "area=" in h], [])

    def test_a_plain_radius_isnt_a_wide_area(self):
        html = self.client.get(species_url(HAWK[0]), SEARCH).content.decode()
        self.mocks["wide_radius_miles"].assert_not_called()
        self.assertIn("Near <strong>Cape May, New Jersey</strong>, within 10 miles", html)
        self.assertNotIn('params.set("area"', html)
        self.assertIn("<dt>Score</dt>", html)

    def test_a_wide_area_without_the_data_to_size_it_is_a_plain_radius(self):
        self.mocks["wide_radius_miles"].return_value = None
        html = self.client.get(species_url(HAWK[0]), {**SEARCH, "area": "wide"}).content.decode()
        self.assertIn("Near <strong>Cape May, New Jersey</strong>, within 10 miles", html)

    def test_the_picker_offers_a_wide_area(self):
        html = self.client.get(species_url(HAWK[0])).content.decode()
        self.assertIn('data-radius="wide" aria-pressed="false">Wide area</button>', html)
        self.assertIn('id="place-wide-help" hidden>', html)

    def test_picking_a_place_waits_for_show(self):
        # It fills the box, and a state or county selects "Wide area", so both can still be changed
        html = self.client.get(species_url(HAWK[0])).content.decode()
        picker = html.split('form.addEventListener("submit"', 1)
        self.assertIn('if (!chosen) selectRadius(AREAS[p.kind] ? "wide" : startRadius);', picker[0])
        self.assertNotRegex(picker[0], r"[^.\w]go\(p")
        self.assertIn("if (known) { go(known.lat, known.lon, known.name, known.kind); return; }", picker[1])

    def test_without_a_place_the_picker_is_open(self):
        html = self.client.get(species_url(HAWK[0])).content.decode()
        self.assertIn('id="place-picker" autocomplete="off" novalidate>', html)
        self.assertNotIn('id="change-place"', html)
        self.assertIn("Pick a place to see its best weeks and time of day there.", html)

    def test_where_nearby_maps_with_leaflet(self):
        response = self.client.get(species_url(HAWK[0]), SEARCH)
        self.assertContains(response, ">Where nearby</h2>")
        self.assertContains(response, "leaflet-1.9.4/leaflet.js")
        self.assertContains(response, 'id="nearby-map"')
        self.assertNotContains(response, "Owls are easily disturbed")

    def test_a_bird_ebird_hides_says_so_instead_of_a_map(self):
        self.mocks["get_taxonomy"].return_value = {"Great Gray Owl": "Strix nebulosa"}
        response = self.client.get(species_url("Strix nebulosa"), SEARCH)
        self.assertTrue(response.context["sensitive"])
        self.assertContains(response, "Hidden by eBird to protect it.", count=1)
        for gone in ('id="nearby-map"', "leaflet.js", 'id="place-picker"', ">When to see it here</h2>", 'id="time-status"'):
            self.assertNotContains(response, gone)
        # Its family's notes on the time of day still help
        self.assertContains(response, response.context["field_notes"]["best_time"])
        assert_inline_scripts_parse(self, response.content.decode())

    def test_a_bird_ebird_hides_has_no_place_to_pick_either(self):
        self.mocks["get_taxonomy"].return_value = {"Great Gray Owl": "Strix nebulosa"}
        response = self.client.get(species_url("Strix nebulosa"))
        self.assertContains(response, "Hidden by eBird to protect it.", count=1)
        self.assertNotContains(response, 'id="place-picker"')
        self.assertNotContains(response, ">When to see it across the US</h2>")

    def test_owls_get_a_word_about_their_roosts(self):
        response = self.client.get(species_url("Megascops asio"), SEARCH)
        self.assertContains(response, "Owls are easily disturbed at their roosts")
        self.assertContains(response, 'id="nearby-map"')

    def test_a_bird_not_among_the_places_birds_keeps_its_name_and_photo(self):
        self.mocks["get_taxonomy"].return_value = {"Broad-winged Hawk": "Buteo platypterus"}
        self.mocks["get_taxon_profile"].return_value = {
            "taxon_id": 5108, "common_name": "Broad-winged Hawk", "wikipedia_url": "https://en.wikipedia.org/wiki/B",
            "photo_url": "https://inaturalist-open-data.s3.amazonaws.com/photos/2/medium.jpg"}
        response = self.client.get(species_url("Buteo platypterus"), SEARCH)
        self.assertContains(response, '<h1 class="display">Broad-winged Hawk</h1>', html=True)
        self.assertContains(response, "photos/2/medium.jpg")
        self.assertContains(response, "https://www.inaturalist.org/taxa/5108")

    def test_a_bird_given_another_photo_shows_it_with_its_credit(self):
        def another(metadata):
            metadata[HAWK[0]].update(photo_url="https://inaturalist-open-data.s3.amazonaws.com/photos/77/medium.jpg",
                                     photo_credit="\u00a9 Bo Ek (CC BY)")
            return True
        self.mocks["add_usable_photos"].side_effect = another
        response = self.client.get(species_url(HAWK[0]), SEARCH)
        self.assertContains(response, "photos/77/large.jpg")
        self.assertContains(response, 'href="https://www.inaturalist.org/photos/77" target="_blank" rel="noopener">\u00a9 Bo Ek (CC BY)</a>')

    def test_missing_photos_are_looked_for_again_soon(self):
        for found, seconds in ((True, 15 * 60), (False, 2 * 60)):
            with self.subTest(found=found), mock.patch("birds.views.cache") as cache:
                cache.get.return_value = None
                self.mocks["add_usable_photos"].return_value = found
                self.client.get(species_url(HAWK[0]), SEARCH)
                self.assertEqual(cache.set.call_args.args[2], seconds)

    def test_a_bird_among_the_places_birds_needs_no_more_lookups(self):
        self.client.get(species_url(HAWK[0]), SEARCH)
        self.mocks["get_taxon_profile"].assert_not_called()

    def test_without_a_place_there_is_no_where_nearby(self):
        response = self.client.get(species_url(HAWK[0]))
        self.assertNotContains(response, ">Where nearby</h2>")
        self.assertNotContains(response, "leaflet.js")

    def test_the_family_notes_stand_in_when_there_are_no_times(self):
        response = self.client.get(species_url(HAWK[0]), SEARCH)
        notes = response.context["field_notes"]
        self.assertContains(response, f"LeBird field notes for {notes['about']}: {notes['best_time']}")

    def test_page_asks_for_its_guide_with_the_search(self):
        html = self.client.get(species_url(HAWK[0]), SEARCH).content.decode()
        self.assertIn(guide_url(HAWK[0]), html)
        self.assertIn('params.set("lat", "38.935")', html)

    def test_with_a_place_it_links_to_the_best_places_anywhere(self):
        response = self.client.get(species_url(HAWK[0]), SEARCH)
        self.assertContains(response, f'href="{species_url(HAWK[0])}#where-to-go">Best places to see it anywhere</a>')
        self.assertNotContains(response, 'id="where-to-go"')
        self.assertNotContains(response, 'id="best-place"')

    def test_without_a_place_it_says_where_to_go(self):
        response = self.client.get(species_url(HAWK[0]))
        self.assertContains(response, ">Where to go</h2>")
        self.assertContains(response, 'id="where-to-go"')
        self.assertContains(response, 'id="best-place"')
        self.assertNotContains(response, "Best places to see it anywhere")
        assert_inline_scripts_parse(self, response.content.decode())

    def test_where_to_go_starts_with_three_places(self):
        html = self.client.get(species_url(HAWK[0])).content.decode()
        self.assertIn('id="places-more" aria-expanded="false" aria-controls="places" hidden', html)
        self.assertIn("PLACES_SHOWN = 3;", html)
        self.assertIn('LeBirdFx.fold(listEl, document.getElementById("places-more"), PLACES_SHOWN);', html)

    def test_without_places_to_rank_there_is_nowhere_to_go(self):
        # A bird the data leaves out (Rock Pigeon), or a server without the hotspot files
        self.mocks["places_available"].return_value = False
        for query in ({}, SEARCH):
            response = self.client.get(species_url(HAWK[0]), query)
            self.assertNotContains(response, 'id="where-to-go"')
            self.assertNotContains(response, 'id="best-place"')
            self.assertNotContains(response, "Best places to see it anywhere")
            self.assertNotContains(response, ">Across the US</h2>")   # nor a migration map here
            assert_inline_scripts_parse(self, response.content.decode())
        self.mocks["places_available"].assert_called_with({"Cooper's Hawk"})

    def test_a_bird_ebird_hides_has_no_places_to_go(self):
        self.mocks["get_taxonomy"].return_value = {"Great Gray Owl": "Strix nebulosa"}
        for query in ({}, SEARCH):
            response = self.client.get(species_url("Strix nebulosa"), query)
            self.assertNotContains(response, ">Where to go</h2>")
            self.assertNotContains(response, 'id="best-place"')
            self.assertNotContains(response, "Best places to see it anywhere")


class GeneralSpeciesPageTests(StubbedSourcesMixin, TestCase):
    """A bird's page without a search, as the hotspot map's bird lists open it."""
    taxonomy = {"Red-tailed Hawk": "Buteo jamaicensis", "Red-tailed Hawk (Harlan's)": "Buteo jamaicensis"}
    taxon_profile = {"taxon_id": 5212, "common_name": "Red-tailed Hawk",
                     "photo_url": "https://inaturalist-open-data.s3.amazonaws.com/photos/1/medium.jpg",
                     "wikipedia_url": "https://en.wikipedia.org/wiki/Red-tailed_hawk"}

    def page(self, sci="Buteo jamaicensis"):
        response = self.client.get(species_url(sci))
        self.assertEqual(response.status_code, 200)
        return response

    def test_shows_the_bird_with_its_photo_and_links(self):
        response = self.page()
        self.assertContains(response, '<h1 class="display">Red-tailed Hawk</h1>', html=True)
        self.assertContains(response, self.taxon_profile["photo_url"])
        self.assertContains(response, "https://www.inaturalist.org/taxa/5212")
        self.assertContains(response, self.taxon_profile["wikipedia_url"])
        self.assertContains(response, "Family: Hawks, Eagles, and Kites")
        self.mocks["get_taxon_profile"].assert_called_once_with("Buteo jamaicensis")

    def test_no_search_means_no_scores_or_place_sections(self):
        response = self.page()
        for text in ("<dt>Score</dt>", "Few records near here", ">When to see it here</h2>", "How the score adds up"):
            self.assertNotContains(response, text)
        self.assertContains(response, ">Your best chance</h2>")
        self.assertContains(response, 'id="place-input"')
        self.mocks["fetch_recent_sightings"].assert_not_called()
        self.mocks["fetch_species_counts"].assert_not_called()

    def test_still_a_field_guide(self):
        response = self.page()
        for heading in (">Listen</h2>", ">In the field</h2>", ">Where to look</h3>", ">What it does</h3>",
                        ">Photographing it</h3>", ">About this species</h2>"):
            self.assertContains(response, heading)
        assert_inline_scripts_parse(self, response.content.decode())

    def test_uses_the_ebird_name(self):
        self.mocks["get_taxon_profile"].return_value = {**self.taxon_profile, "common_name": "Red-tail"}
        self.assertEqual(self.page().context["common_name"], "Red-tailed Hawk")

    def test_falls_back_to_inaturalists_name_then_the_scientific_name(self):
        self.mocks["get_taxonomy"].return_value = {}
        self.assertEqual(self.page().context["common_name"], "Red-tailed Hawk")
        self.mocks["get_taxon_profile"].return_value = None
        response = self.page()
        self.assertContains(response, '<h1 class="display">Buteo jamaicensis</h1>', html=True)
        self.assertContains(response, "No photo of this species yet")

    def test_back_link_returns_to_the_map(self):
        self.assertContains(self.page(), f'href="{reverse("birds:map")}">Back to the hotspot map</a>')


class SpeciesEbirdLinkTests(TestCase):
    """The "Compare on eBird" link: forwards to eBird's page for the bird."""

    def follow(self, code):
        with mock.patch("birds.views.get_species_code", return_value=code) as lookup:
            response = self.client.get(reverse("birds:species_ebird", args=["Setophaga coronata"]))
        lookup.assert_called_once_with("Setophaga coronata")
        return response

    def test_goes_to_the_birds_ebird_page(self):
        response = self.follow("yerwar")
        self.assertRedirects(response, "https://ebird.org/species/yerwar", fetch_redirect_response=False)

    def test_without_a_species_code_goes_to_ebirds_species_search(self):
        response = self.follow(None)
        self.assertRedirects(response, "https://ebird.org/explore", fetch_redirect_response=False)
