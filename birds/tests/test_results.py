"""Results: the page shell (light and weather) and the species JSON API behind it."""
import json
import math
import re
from datetime import date, timedelta
from urllib.parse import parse_qs, urlsplit

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from birds.services.solar import now_at
from birds.utils import inat_taxa
from birds.views import RADIUS_OPTIONS, _recency_weight
from core.dates import long_date, month_day

from .helpers import (
    PLACE_PROFILE,
    SUN_TIMES,
    WEATHER,
    StubbedSourcesMixin,
    assert_inline_scripts_parse,
    ebird_record,
    inat_result,
    notable_record,
    run_node,
)

PLACE = {"lat": "38.935", "lon": "-74.906", "display_name": "Cape May, New Jersey"}
TODAY = date.today()


def days_from_today(n: int) -> str:
    return (TODAY + timedelta(days=n)).isoformat()

SWAN = ("Cygnus olor", "Mute Swan")
ROBIN = ("Turdus migratorius", "American Robin")
MALLARD = ("Anas platyrhynchos", "Mallard")
BUNTING = ("Passerina ciris", "Painted Bunting")
HAWK = ("Accipiter cooperii", "Cooper's Hawk")

EBIRD = [
    ebird_record(*SWAN, days_ago=0),
    ebird_record(*ROBIN, days_ago=3),
    ebird_record(*MALLARD, days_ago=1),
    ebird_record(*BUNTING, days_ago=0),   # no history here: an unusual visitor
]
INAT_ALL = [
    inat_result(*SWAN, count=200, taxon_id=11),
    inat_result(*ROBIN, count=150, taxon_id=12),
    inat_result(*MALLARD, count=120, taxon_id=13),
    inat_result(*HAWK, count=30, taxon_id=14),  # historical only
]
INAT_SEASON = [
    inat_result(*SWAN, count=80, taxon_id=11),
    inat_result(*MALLARD, count=40, taxon_id=13),
]


class ResultsPageTests(StubbedSourcesMixin, TestCase):
    url = reverse("birds:results")

    def get(self, **params):
        return self.client.get(self.url, {**PLACE, "target_date": "2026-12-06", **params})

    def test_missing_place_shows_a_way_back(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This search is missing a place")
        self.assertContains(response, f'href="{reverse("birds:home")}"')
        self.mocks["get_weather"].assert_not_called()

    def test_invalid_coordinates_show_the_error(self):
        response = self.client.get(self.url, {"lat": "north", "lon": "-74.9"})
        self.assertContains(response, "This search is missing a place")
        self.assertContains(response, "var KEEP_MS = 0,")   # no birds are coming, so the loader goes

    def a_week(self):
        """get_week's answer for a December 6 shoot: its week, December 7 the best."""
        first = date(2026, 12, 6)
        return {"line": "Monday looks best for photos.", "has_best": True, "days": [
            {"day": first + timedelta(days=n), "words": f"Day {n}", "short": f"D{n}", "name": f"Day {n}",
             "morning": {"rain": 10 + n, "quality": "Good"}, "morning_why": "",
             "evening": None if n == 0 else {"rain": 40, "quality": "Fair"}, "evening_why": "Over" if n == 0 else "",
             "cloud": 85, "low_f": 36, "high_f": 44, "is_shoot": n == 0, "best": n == 1,
             "best_part": "morning" if n == 1 else ""}
            for n in range(7)]}

    def test_the_weeks_weather_links_each_other_day(self):
        self.mocks["get_week"].return_value = self.a_week()
        response = self.get(trip="5")
        self.mocks["get_week"].assert_called_once_with(float(PLACE["lat"]), float(PLACE["lon"]), date(2026, 12, 6))
        html = response.content.decode()
        self.assertContains(response, '<h3 class="subheading">The week\'s weather</h3>')
        self.assertContains(response, '<p class="week-line">Monday looks best for photos.</p>')
        # The shoot day: tagged, and no link; its evening is over
        self.assertInHTML('<tr class="is-shoot"><th scope="row"><span class="week-long">Day 0</span>'
                          '<span class="week-short" aria-hidden="true">D0</span><span class="week-tag">Your shoot</span></th>'
                          '<td>10%</td><td><span aria-hidden="true">–</span><span class="sr-only">Over</span></td>'
                          '<td>85%</td><td>36–44</td></tr>', html)
        self.assertNotIn("target_date=2026-12-06&amp;trip", html)
        # Another day: the same search on that day, still for the trip
        self.assertIn("target_date=2026-12-07&amp;trip=5", html)
        self.assertContains(response, '<span class="week-tag week-best">Best morning</span>', count=1)
        self.assertNotIn("{#", html)   # a template note that spans lines would show on the page
        self.assertContains(response, "Best: the week's best morning or evening for photos")

    def test_the_rating_names_the_half_of_the_day_its_for(self):
        self.assertContains(self.get(), " for photography</span>")
        self.mocks["get_weather"].return_value = {**WEATHER, "photo_part": "morning"}
        self.assertContains(self.get(), " for morning photos</span>")

    def test_no_weeks_weather_without_a_forecast(self):
        self.assertNotContains(self.get(), '<div class="week-weather"')

    def test_the_search_loader_waits_for_the_birds(self):
        response = self.get()
        self.assertContains(response, "var KEEP_MS = 1500,")
        self.assertContains(response, ".then(birdsIn);")
        # Other pages let it go when they open
        self.assertContains(self.client.get(reverse("birds:home")), "var KEEP_MS = 0,")

    def test_renders_place_date_and_season(self):
        response = self.get(radius="10")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Birds near Cape May, New Jersey")
        self.assertContains(response, "Winter, December 6, 2026.")
        self.assertEqual(response.context["radius"], 10)

    def test_unknown_radius_uses_the_default(self):
        self.assertEqual(self.get(radius="7").context["radius"], 5)

    def test_bad_date_uses_today(self):
        response = self.get(target_date="not-a-date")
        self.assertEqual(response.context["target_date"], now_at(38.935, -74.906).date().isoformat())

    def test_radius_links_keep_the_place_and_date(self):
        html = self.get(radius="5").content.decode()
        links = re.findall(r'<a class="chip" href="([^"]+)"', html)
        self.assertEqual(len(links), len(RADIUS_OPTIONS) - 1)  # the current radius isn't a link
        for href in links:
            params = parse_qs(urlsplit(href.replace("&amp;", "&")).query)
            self.assertEqual(params["lat"], ["38.935"])
            self.assertEqual(params["lon"], ["-74.906"])
            self.assertEqual(params["display_name"], ["Cape May, New Jersey"])
            self.assertEqual(params["target_date"], ["2026-12-06"])
            self.assertIn(int(params["radius"][0]), RADIUS_OPTIONS)

    def test_says_where_to_stand_and_what_to_set(self):
        response = self.get()
        self.assertContains(response, "The low sun is in the southeast: keep it behind you and face northwest.")
        self.assertContains(response, "1/1000 s for a still bird")

    def test_light_ribbon_data_is_embedded_as_json(self):
        html = self.get().content.decode()
        blob = re.search(r'<script id="gh-data" type="application/json">(.*?)</script>', html, re.S)
        self.assertIsNotNone(blob)
        data = json.loads(blob.group(1))
        mins = SUN_TIMES["_mins"]
        self.assertEqual(data["targetDate"], "2026-12-06")
        self.assertEqual(data["offsetH"], -5)
        self.assertEqual(
            [data[k] for k in ("cd", "sr", "gm", "sn", "ge", "ss", "cu")],
            [mins[k] for k in ("civil_dawn", "sunrise", "golden_morning_end", "solar_noon",
                               "golden_evening_start", "sunset", "civil_dusk")],
        )

    def test_shows_suggested_shooting_windows(self):
        response = self.get()
        labels = [s["label"] for s in response.context["shoot_suggestions"]]
        self.assertIn("All day", labels)
        self.assertContains(response, "All day")

    def test_without_a_forecast_it_suggests_the_golden_hours(self):
        self.mocks["get_weather"].return_value = {}
        response = self.get(target_date=days_from_today(30))
        self.assertEqual(response.status_code, 200)
        labels = [s["label"] for s in response.context["shoot_suggestions"]]
        self.assertEqual(labels, ["Morning golden hour", "Evening golden hour"])

    def test_explains_when_the_forecast_isnt_out_yet(self):
        self.mocks["get_weather"].return_value = {}
        trip = TODAY + timedelta(days=30)
        opens = trip - timedelta(days=6)
        response = self.get(target_date=trip.isoformat())
        self.assertContains(response, "The forecast for this day isn&#x27;t out yet.")
        self.assertContains(response, f"check back from {opens.strftime('%B')} {opens.day}, {opens.year}.")

    def test_explains_missing_weather_for_past_days_and_failures(self):
        self.mocks["get_weather"].return_value = {}
        self.assertContains(self.get(target_date=days_from_today(-3)), "Weather isn&#x27;t available for past dates.")
        today_there = now_at(38.935, -74.906).date().isoformat()
        self.assertContains(self.get(target_date=today_there), "Couldn&#x27;t load the forecast right now.")

    def test_no_weather_note_when_the_forecast_loads(self):
        self.assertEqual(self.get().context["weather_note"], "")

    def test_weather_always_shows_cloud_and_rain_and_the_rest_when_notable(self):
        ordinary = self.get().content.decode()
        for row in ("<dt>Cloud cover</dt>", "<dt>Chance of rain</dt>"):
            self.assertIn(row, ordinary)
        for row in ("<dt>Wind</dt>", "<dt>Humidity</dt>", "<dt>Visibility</dt>", "<dt>Feels like</dt>"):
            self.assertNotIn(row, ordinary)
        self.mocks["get_weather"].return_value = {
            **WEATHER, "wind_mph": 23, "humidity": 95, "visibility_mi": 2.1, "feels_like_f": 38,
            "shows": {"wind": True, "humidity": True, "visibility": True, "feels_like": True}}
        notable = self.get()
        for row in ("<dt>Wind</dt><dd>23 mph NE</dd>", "<dt>Humidity</dt><dd>95%</dd>",
                    "<dt>Visibility</dt><dd>2.1 mi</dd>", "<dt>Feels like</dt><dd>38°F</dd>"):
            self.assertContains(notable, row, html=True)

    def test_windy_forecast_demotes_the_best_times(self):
        self.mocks["get_weather"].return_value = {**WEATHER, "wind_mph": 23, "photo_quality": "Poor"}
        suggestions = self.get().context["shoot_suggestions"]
        self.assertTrue(suggestions)
        self.assertNotIn(1, [s["priority"] for s in suggestions])

    def test_a_thunderstorm_is_no_time_to_start_shooting(self):
        self.assertContains(self.get(), "<dt>Start with</dt>")
        self.mocks["get_weather"].return_value = {**WEATHER, "weather_code": 95, "condition": "Thunderstorm"}
        response = self.get()
        self.assertContains(response, "Thunderstorms are forecast, so stay indoors")
        self.assertNotContains(response, "<dt>Start with</dt>")

    def test_the_weather_credits_open_meteo(self):
        # Its licence (CC BY 4.0) asks for a link beside the data
        self.assertContains(self.get(), 'Weather data by <a href="https://open-meteo.com/"')

    def test_parks_open_the_planner_filled_in(self):
        html = self.get().content.decode()
        self.assertIn('esc(LeBird.plannerUrl(land.name, land.lat, land.lon, tripDate)) + \'">Plan a shoot here</a>', html)
        self.assertNotIn("Find birds here", html)

    def test_history_notice_is_on_the_page(self):
        self.assertContains(self.get(), 'id="history-notice" hidden')

    def test_the_want_to_see_filter_shows_only_birds_on_that_list(self):
        html = self.get().content.decode()
        self.assertIn('id="want-filter" data-cat="wanted" data-filter-type="want"', html)
        self.assertIn("hidden>Want to see</button>", html)   # until the page finds wanted birds here
        script = "var _fType" + html.split("var _fType", 1)[1].split("function showMatching(", 1)[0]
        out = run_node(self, script + """
            function card(classes, cat) { return {classList: {contains: function (c) { return classes.indexOf(c) >= 0; }},
                                                  dataset: {cat: cat, photoAppeal: "normal"}}; }
            _fType = "want"; _fVal = "wanted";
            var shown = [card(["is-wanted"], "songbirds"), card([], "songbirds"), card(["is-found"], "raptors")].map(_cardVisible);
            process.stdout.write(JSON.stringify(shown));
        """)
        self.assertEqual(out, [True, False, False])

    def test_page_scripts_parse(self):
        assert_inline_scripts_parse(self, self.get().content.decode())

    def test_what_holds_for_most_cards_is_said_once(self):
        html = self.get().content.decode()
        script = "function pipsFor(" + html.split("function pipsFor(", 1)[1].split("function buildCard(", 1)[0]
        out = run_node(self, """
            var CONF = {high: 3, medium: 2, low: 1}, sayNotReported, usualPips, out = [];
            """ + script + """
            function card(confidence, recent) { return {confidence: confidence, has_recent: recent, has_historical: true}; }
            [[card("High", true), card("High", false), card("Medium", false)],
             [card("Medium", false), card("Medium", false), card("Low", false)]].forEach(function (cards) {
                sayNotReported = true;
                out.push({notes: sayOnce(cards), cards: cards.map(evidence), lower: cards.map(function (c) { return pipsFor(c) < usualPips; })});
            });
            process.stdout.write(JSON.stringify(out));
        """)
        self.assertEqual(out, [
            {"notes": [], "cards": ["", "Not reported in the last two weeks", "Not reported in the last two weeks"],
             "lower": [False, False, True]},
            # Little data: nearly every card would repeat itself
            {"notes": ["Most birds here have medium confidence, so a card says so only when it's low.",
                       "None was reported in the last two weeks."],
             "cards": ["", "", ""], "lower": [False, False, True]},
        ])

    def test_about_this_place_loads_on_its_own(self):
        response = self.get(radius="10")
        self.assertContains(response, 'id="place-profile"')
        self.assertContains(response, "Looking up this place")
        # The trip's date, so each park's checklists are counted for the weeks around it
        self.assertContains(response, reverse("birds:place_profile") +
                            "?lat=38.935&lon=-74.906&radius=10&target_date=2026-12-06")
        # Looked up by its own request, never while the page renders
        self.mocks["get_place_profile"].assert_not_called()

    def test_parks_show_their_checklists_when_counted(self):
        html = self.get().content.decode()
        self.assertIn('class="land-count"', html)
        self.assertIn("land.checklists != null", html)


    def test_about_this_place_links_to_it_on_google_maps(self):
        self.assertContains(
            self.get(),
            '<a class="place-map-link" href="https://www.google.com/maps/search/?api=1&amp;query=38.935%2C-74.906"'
            ' target="_blank" rel="noopener">')

class PlaceProfileApiTests(StubbedSourcesMixin, TestCase):
    url = reverse("birds:place_profile")

    def test_returns_the_profile_and_the_radius(self):
        response = self.client.get(self.url, {"lat": "38.935", "lon": "-74.906", "radius": "5"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"radius_miles": 5, **PLACE_PROFILE})

    def test_radius_is_converted_to_kilometres(self):
        self.client.get(self.url, {"lat": "38.935", "lon": "-74.906", "radius": "20", "target_date": "2026-05-10"})
        self.mocks["get_place_profile"].assert_called_once_with(38.935, -74.906, 32, date(2026, 5, 10))

    def test_unknown_radius_uses_the_default(self):
        data = self.client.get(self.url, {"lat": "38.935", "lon": "-74.906", "radius": "7"}).json()
        self.assertEqual(data["radius_miles"], 5)

    def test_rejects_missing_or_invalid_coordinates(self):
        for params in ({}, {"lat": "38.9"}, {"lat": "x", "lon": "y"}, {"lat": "95", "lon": "-74.9"},
                       {"lat": "38.9", "lon": "-200"}):
            with self.subTest(params=params):
                self.assertEqual(self.client.get(self.url, params).status_code, 400)
        self.mocks["get_place_profile"].assert_not_called()


class SpeciesApiTests(StubbedSourcesMixin, TestCase):
    url = reverse("birds:birds_data")
    ebird_records = EBIRD
    inat_all = INAT_ALL
    inat_season = INAT_SEASON

    def get(self, **params):
        response = self.client.get(self.url, {**PLACE, "radius": "5", "target_date": TODAY.isoformat(), **params})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def card(self, data, sci):
        return next(c for c in data["cards"] if c["scientific_name"] == sci)

    def test_requires_coordinates(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"error": "Missing or invalid lat/lon"})

    def test_rejects_invalid_coordinates(self):
        response = self.client.get(self.url, {"lat": "x", "lon": "y"})
        self.assertEqual(response.status_code, 400)

    def test_radius_is_converted_to_kilometres(self):
        self.get(radius="10")
        lat, lon, radius_km = self.mocks["fetch_recent_sightings"].call_args.args
        self.assertEqual((lat, lon, radius_km), (38.935, -74.906, 16))
        self.assertEqual(self.mocks["fetch_species_counts"].call_args.kwargs["target_date"], TODAY)

    def test_returns_every_species_from_both_sources(self):
        data = self.get()
        names = {c["scientific_name"] for c in data["cards"]}
        self.assertEqual(names, {SWAN[0], ROBIN[0], MALLARD[0], BUNTING[0], HAWK[0]})
        self.assertEqual(data["total_species"], 5)

    def test_says_how_to_photograph_the_birds_likely_here(self):
        advice = self.get()["photo_advice"]
        self.assertIn("Ducks, Geese, and Waterfowl", advice)
        self.assertIn("How to approach them", advice)

    def test_a_birds_name_cant_bring_html_into_the_advice(self):
        self.mocks["fetch_recent_sightings"].return_value = [ebird_record("Anas evil", "<img src=x onerror=alert(1)>")]
        advice = self.get()["photo_advice"]
        self.assertIn("&lt;img", advice)
        self.assertNotIn("<img", advice)

    def test_cards_are_ranked_by_expected_score(self):
        scores = [c["expected_score"] for c in self.get()["cards"]]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_card_shape(self):
        card = self.card(self.get(), SWAN[0])
        self.assertEqual(set(card), {
            "common_name", "scientific_name", "photo_url", "photo_credit", "expected_score", "last_seen_date",
            "confidence", "has_historical", "has_recent", "rarity_event", "vagrant", "flagged",
            "category", "photo_appeal", "detail_url",
        })
        self.assertEqual(card["common_name"], "Mute Swan")
        self.assertEqual(card["photo_url"], "https://static.inaturalist.org/photos/11/medium.jpg")
        self.assertEqual(card["photo_credit"], "\u00a9 Ann Lee (CC BY-NC)")
        self.assertEqual(card["last_seen_date"], long_date(date.today()))
        self.assertTrue(card["has_recent"])
        self.assertTrue(card["has_historical"])
        self.assertEqual(card["confidence"], "High")
        self.assertEqual(card["category"], "waterbird")

    def test_detail_link_carries_the_search(self):
        card = self.card(self.get(), BUNTING[0])
        parts = urlsplit(card["detail_url"])
        self.assertEqual(parts.path, reverse("birds:species_detail", args=[BUNTING[0]]))
        params = parse_qs(parts.query)
        self.assertEqual(params["display_name"], ["Cape May, New Jersey"])
        self.assertEqual(params["radius"], ["5"])
        self.assertEqual(params["target_date"], [TODAY.isoformat()])

    def test_detail_link_survives_special_characters_in_the_place_name(self):
        data = self.get(display_name="Forsythe NWR & Brigantine #2")
        params = parse_qs(urlsplit(self.card(data, SWAN[0])["detail_url"]).query)
        self.assertEqual(params["display_name"], ["Forsythe NWR & Brigantine #2"])
        self.assertEqual(params["radius"], ["5"])

    def test_species_with_no_history_is_an_unusual_visitor(self):
        data = self.get()
        bunting = self.card(data, BUNTING[0])
        self.assertTrue(bunting["rarity_event"])
        self.assertEqual(bunting["photo_appeal"], "high")
        self.assertEqual([v["scientific_name"] for v in data["rare_visitors"]], [BUNTING[0]])
        self.assertEqual(data["rare_visitors"][0]["photo_credit"], bunting["photo_credit"])

    def test_historical_only_species_is_not_recent(self):
        hawk = self.card(self.get(), HAWK[0])
        self.assertFalse(hawk["has_recent"])
        self.assertTrue(hawk["has_historical"])
        self.assertEqual(hawk["last_seen_date"], "")
        self.assertEqual(hawk["category"], "raptor")

    def test_a_dry_search_ranks_waterbirds_by_their_own_records(self):
        # No separate water rule: past checklists already say which waterbirds a place has
        data = self.get()
        self.assertNotIn("has_water", data)
        self.assertNotIn("habitat_filtered", self.card(data, MALLARD[0]))

    def test_local_encounter_rates_drive_the_score_when_available(self):
        self.mocks["get_local_rates"].return_value = {
            "American Robin": {"rate": 0.9, "checklists": 120},
            "Bird Not In Taxonomy": {"rate": 0.5, "checklists": 80},
        }
        self.mocks["get_taxonomy"].return_value = {"American Robin": ROBIN[0]}
        robin = self.card(self.get(), ROBIN[0])
        # The robin ranks second of four on iNaturalist here (rank 1/3)
        expected = 0.65 * 0.9 + 0.10 / 3 + 0.25 * math.exp(-3 / 14)
        self.assertAlmostEqual(robin["expected_score"], round(expected, 3), places=3)
        self.mocks["get_local_rates"].assert_called_once_with(38.935, -74.906, 8, TODAY)

    def test_bird_known_only_from_local_data_keeps_its_common_name(self):
        self.mocks["get_local_rates"].return_value = {"Snowy Owl": {"rate": 0.02, "checklists": 300}}
        self.mocks["get_taxonomy"].return_value = {"Snowy Owl": "Bubo scandiacus"}
        owl = self.card(self.get(), "Bubo scandiacus")
        self.assertEqual((owl["common_name"], owl["category"]), ("Snowy Owl", "raptor"))
        self.assertTrue(owl["has_historical"])

    def test_expected_birds_nobody_reported_locally_score_zero(self):
        # The hawk is in iNaturalist's history here, but no local checklist
        # reported it this week. Pacific Wren isn't expected here at all.
        self.mocks["get_local_rates"].return_value = {
            "American Robin": {"rate": 0.9, "checklists": 120},
            "Cooper's Hawk": {"rate": 0.0, "checklists": 120},
            "Pacific Wren": {"rate": 0.0, "checklists": 120},
        }
        self.mocks["get_taxonomy"].return_value = {
            "American Robin": ROBIN[0], "Cooper's Hawk": HAWK[0], "Pacific Wren": "Troglodytes pacificus",
        }
        data = self.get()
        hawk = self.card(data, HAWK[0])
        self.assertEqual((hawk["expected_score"], hawk["confidence"]), (0.0, "High"))
        self.assertNotIn("Troglodytes pacificus", [c["scientific_name"] for c in data["cards"]])
        self.assertEqual(data["total_species"], 5)

    def test_birds_renamed_since_the_dataset_still_match(self):
        # The dataset says "Willet"; eBird's current list says "Saltmarsh Willet"
        self.mocks["get_local_rates"].return_value = {"Willet": {"rate": 0.5, "checklists": 120}}
        self.mocks["get_taxonomy"].return_value = {"Saltmarsh Willet": "Tringa semipalmata"}
        willet = self.card(self.get(), "Tringa semipalmata")
        self.assertEqual(willet["common_name"], "Willet")
        self.assertAlmostEqual(willet["expected_score"], 0.65 * 0.5, places=3)

    def test_no_data_note_without_local_data_files(self):
        self.assertEqual(self.get()["data_note"], "")

    def test_no_data_note_where_data_is_plentiful(self):
        self.mocks["get_local_checklists"].return_value = 4500
        self.assertEqual(self.get()["data_note"], "")

    def test_thin_data_is_called_rough(self):
        # 2 checklists and the 500 iNaturalist records of INAT_ALL: not thin
        self.mocks["get_local_checklists"].return_value = 2
        self.assertEqual(self.get()["data_note"], "")
        cache.clear()
        self.mocks["fetch_species_counts"].return_value = ([inat_result(*ROBIN, count=1)], [])
        note = self.get()["data_note"]
        self.assertIn("Very little birding data near here (2 eBird checklists", note)
        self.assertIn("and 1 iNaturalist record)", note)

    def thin_place(self):
        """6 checklists here and 119 within 50 miles, where the robin has gone south."""
        self.mocks["get_local_checklists"].return_value = 6
        self.mocks["get_taxonomy"].return_value = {
            "American Robin": ROBIN[0], "Cooper's Hawk": HAWK[0],
            "Rough-legged Hawk": "Buteo lagopus", "Canvasback": "Aythya valisineria",
        }
        rates = {"American Robin": 0.0, "Cooper's Hawk": 0.2, "Rough-legged Hawk": 0.31, "Canvasback": 0.5}
        self.mocks["get_area_rates"].return_value = (
            50, {name: {"rate": rate, "area_rate": rate, "own_detections": 0, "own_checklists": 6, "checklists": 119}
                 for name, rate in rates.items()},
            frozenset({"American Robin", "Rough-legged Hawk"}))

    def test_a_thin_place_uses_the_checklists_around_it(self):
        self.thin_place()
        self.mocks["fetch_recent_sightings"].return_value = []
        data = self.get()
        # iNaturalist's favourite isn't about at this time of year
        self.assertEqual(self.card(data, ROBIN[0])["expected_score"], 0.0)
        # Known here from another week, so the area's share counts
        self.assertAlmostEqual(self.card(data, "Buteo lagopus")["expected_score"], 0.65 * 0.31, places=3)
        # Nobody has reported a Canvasback at this place
        self.assertNotIn("Aythya valisineria", [c["scientific_name"] for c in data["cards"]])
        self.assertEqual(
            data["data_note"],
            "There are only 6 eBird checklists near here for this time of year, so LeBird also "
            "counts the 119 within 50 miles to judge which birds are around.")
        self.mocks["get_local_rates"].assert_not_called()

    def test_birds_known_only_from_checklists_get_their_photo_by_their_inaturalist_number(self):
        self.thin_place()
        hawk_number = inat_taxa()["Buteo lagopus"]
        asked = []

        def photos(meta):
            for m in meta.values():
                if not m["photo_url"]:
                    asked.append(m["taxon_id"])
                    m.update(photo_url=f"https://inaturalist-open-data.s3.amazonaws.com/photos/{m['taxon_id']}/medium.jpg",
                             photo_credit="Ann Lee (CC BY)")
            return True
        self.mocks["add_usable_photos"].side_effect = photos
        hawk = self.card(self.get(), "Buteo lagopus")
        self.assertIn(hawk_number, asked)
        self.assertIn(f"/{hawk_number}/", hawk["photo_url"])
        self.assertEqual(hawk["photo_appeal"], "normal")   # no records here
        # Not by searching further out
        self.mocks["species_counts"].assert_not_called()
        # Its page says nobody has posted it nearby
        page = self.client.get(reverse("birds:species_detail", args=["Buteo lagopus"]),
                               {**PLACE, "radius": "5", "target_date": TODAY.isoformat()})
        self.assertContains(page, "No records nearby")

    def test_the_list_still_shows_when_photos_cannot_be_asked_for(self):
        self.thin_place()
        self.mocks["add_usable_photos"].return_value = False
        self.assertEqual(self.card(self.get(), "Buteo lagopus")["photo_url"], "")

    def test_the_wording_for_one_checklist_and_for_none(self):
        self.thin_place()
        for n, start in ((1, "There is only 1 eBird checklist near here"), (0, "There are no eBird checklists near here")):
            with self.subTest(n=n):
                cache.clear()
                self.mocks["get_local_checklists"].return_value = n
                self.assertTrue(self.get()["data_note"].startswith(start))

    def test_a_place_with_enough_checklists_keeps_to_its_own(self):
        self.thin_place()
        self.mocks["get_local_checklists"].return_value = 50
        self.get()
        self.mocks["get_area_rates"].assert_not_called()

    def test_a_failure_around_a_thin_place_leaves_its_own_list(self):
        self.thin_place()
        self.mocks["get_area_rates"].side_effect = OSError("no data file")
        with self.assertLogs("birds.views", "WARNING"):
            data = self.get()
        self.assertGreater(self.card(data, ROBIN[0])["expected_score"], 0)
        self.assertEqual(data["data_note"], "")

    def test_places_outside_the_lower_48_are_explained(self):
        self.mocks["get_local_checklists"].return_value = 0
        data = self.client.get(self.url, {**PLACE, "lat": "61.2181", "lon": "-149.9003"}).json()
        self.assertIn("cover the lower 48 states only", data["data_note"])
        self.mocks["get_area_rates"].assert_not_called()

    def test_upstream_failures_return_an_empty_list(self):
        self.mocks["fetch_recent_sightings"].side_effect = OSError("eBird down")
        self.mocks["fetch_species_counts"].side_effect = OSError("iNaturalist down")
        self.mocks["get_local_rates"].side_effect = OSError("no data file")
        data = self.get()
        self.assertEqual(data["cards"], [])
        self.assertEqual(data["total_species"], 0)
        self.assertEqual(data["rare_visitors"], [])
        self.assertEqual(data["photo_advice"], "")

    def test_lists_at_most_fifteen_unusual_visitors(self):
        extra = [ebird_record(f"Genus species{i}", f"Vagrant {i}") for i in range(20)]
        self.mocks["fetch_recent_sightings"].return_value = EBIRD + extra
        self.assertEqual(len(self.get()["rare_visitors"]), 15)

    def test_old_sightings_still_format_their_date(self):
        old = date.today() - timedelta(days=10)
        self.mocks["fetch_recent_sightings"].return_value = [ebird_record(*SWAN, days_ago=10)]
        self.assertEqual(self.card(self.get(), SWAN[0])["last_seen_date"], long_date(old))

    def test_trips_soon_use_this_weeks_sightings(self):
        data = self.get()
        self.assertIs(data["uses_recent_sightings"], True)
        self.mocks["fetch_recent_sightings"].assert_called_once()

    def test_far_off_trips_rank_from_past_years_only(self):
        data = self.get(target_date=days_from_today(60))
        self.assertIs(data["uses_recent_sightings"], False)
        self.mocks["fetch_recent_sightings"].assert_not_called()
        self.mocks["fetch_notable_sightings"].assert_not_called()
        self.assertEqual(data["rare_visitors"], [])
        names = {c["scientific_name"] for c in data["cards"]}
        self.assertNotIn(BUNTING[0], names)  # known only from this week's sightings
        self.assertTrue(all(not c["has_recent"] and c["last_seen_date"] == "" for c in data["cards"]))

    def test_far_off_ranking_follows_the_seasonal_baseline(self):
        scores = {c["scientific_name"]: c["expected_score"] for c in self.get(target_date=days_from_today(60))["cards"]}
        self.assertEqual(max(scores, key=scores.get), SWAN[0])  # most iNaturalist records
        self.assertEqual(scores[SWAN[0]], 1.0)


class NotableBirdsTests(StubbedSourcesMixin, TestCase):
    """eBird's notable birds join "Unusual here lately"."""
    url = reverse("birds:birds_data")
    ebird_records = EBIRD
    inat_all = INAT_ALL
    inat_season = INAT_SEASON

    def get(self):
        response = self.client.get(self.url, {**PLACE, "radius": "5", "target_date": TODAY.isoformat()})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def card(self, data, sci):
        return next(c for c in data["cards"] if c["scientific_name"] == sci)

    def unusual(self, data, sci):
        return next(v for v in data["rare_visitors"] if v["scientific_name"] == sci)

    def bird_page(self, sci):
        return self.client.get(reverse("birds:species_detail", args=[sci]),
                               {**PLACE, "radius": "5", "target_date": TODAY.isoformat()})

    def test_asks_ebird_for_its_notable_birds_around_the_search(self):
        self.get()
        self.assertEqual(self.mocks["fetch_notable_sightings"].call_args.args, (38.935, -74.906, 8))

    def test_a_notable_bird_is_unusual_here_even_with_a_history(self):
        # Cooper's Hawk has iNaturalist records here, and seen 8 days ago LeBird's own check passes it
        self.mocks["fetch_notable_sightings"].return_value = [notable_record(*HAWK, days_ago=8)]
        data = self.get()
        hawk = self.card(data, HAWK[0])
        self.assertTrue(hawk["has_recent"])        # a report waiting for review counts as a sighting
        self.assertTrue(hawk["rarity_event"])      # so its tile says "Unusual here"
        self.assertFalse(hawk["vagrant"])
        self.assertEqual(hawk["last_seen_date"], long_date(TODAY - timedelta(days=8)))
        row = self.unusual(data, HAWK[0])
        self.assertEqual(row["line"], f"Seen {month_day(TODAY - timedelta(days=8))} at Higbee Beach WMA, 2 birds")
        self.assertIs(row["unconfirmed"], True)
        self.assertNotIn("notable", hawk)          # the report stays on the server

    def test_one_bird_and_a_report_without_a_number(self):
        self.mocks["fetch_notable_sightings"].return_value = [
            notable_record(*HAWK, how_many=1, reviewed=True, valid=True),
            notable_record("Strix varia", "Barred Owl", how_many=None),
        ]
        data = self.get()
        self.assertEqual(self.unusual(data, HAWK[0])["line"], f"Seen {month_day(TODAY)} at Higbee Beach WMA, 1 bird")
        self.assertIs(self.unusual(data, HAWK[0])["unconfirmed"], False)
        self.assertEqual(self.unusual(data, "Strix varia")["line"], f"Seen {month_day(TODAY)} at Higbee Beach WMA")

    def test_reports_ebirds_reviewers_turned_down_are_left_out(self):
        self.mocks["fetch_notable_sightings"].return_value = [notable_record(*HAWK, reviewed=True, valid=False)]
        data = self.get()
        hawk = self.card(data, HAWK[0])
        self.assertFalse(hawk["has_recent"] or hawk["rarity_event"])
        self.assertNotIn(HAWK[0], [v["scientific_name"] for v in data["rare_visitors"]])

    def test_a_private_place_is_left_out(self):
        self.mocks["fetch_notable_sightings"].return_value = [notable_record(*HAWK, loc="12 Elm St", private=True)]
        self.assertEqual(self.unusual(self.get(), HAWK[0])["line"], f"Seen {month_day(TODAY)}, 2 birds")
        page = self.bird_page(HAWK[0])
        self.assertNotContains(page, "Elm St")
        self.assertContains(page, "eBird lists it as notable here: a report of 2 on")

    def test_the_birds_ebird_hides_keep_their_place_hidden(self):
        self.mocks["fetch_notable_sightings"].return_value = [notable_record("Strix nebulosa", "Great Gray Owl")]
        row = self.unusual(self.get(), "Strix nebulosa")
        self.assertEqual(row["line"], f"Seen {month_day(TODAY)}, 2 birds")

    def test_a_regular_bird_ebird_flags_isnt_called_unusual(self):
        # Mallards are on 40% of checklists here: eBird flagged the size of the flock
        self.mocks["get_local_rates"].return_value = {"Mallard": {"rate": 0.4, "checklists": 120}}
        self.mocks["get_taxonomy"].return_value = {"Mallard": MALLARD[0]}
        self.mocks["fetch_notable_sightings"].return_value = [notable_record(*MALLARD, how_many=1300, days_ago=1)]
        data = self.get()
        mallard = self.card(data, MALLARD[0])
        self.assertFalse(mallard["rarity_event"])
        self.assertTrue(mallard["flagged"])
        day = month_day(TODAY - timedelta(days=1))
        self.assertEqual(self.unusual(data, MALLARD[0])["line"], f"eBird flagged a report of 1,300 on {day} at Higbee Beach WMA")
        page = self.bird_page(MALLARD[0])
        self.assertNotContains(page, "Unusual here.")
        self.assertContains(page, f"eBird flagged a report of 1,300 at Higbee Beach WMA on {day} as notable, "
                                  "not yet confirmed by its reviewers.")

    def test_a_regular_birds_rare_form_is_named(self):
        self.mocks["get_local_rates"].return_value = {"Mallard": {"rate": 0.4, "checklists": 120}}
        self.mocks["get_taxonomy"].return_value = {"Mallard": MALLARD[0]}
        self.mocks["fetch_notable_sightings"].return_value = [
            notable_record("Anas platyrhynchos [domestic type]", "Mallard (Domestic type)", how_many=1)]
        self.assertEqual(self.unusual(self.get(), MALLARD[0])["line"],
                         f"eBird flagged a report of Mallard (Domestic type) on {month_day(TODAY)} at Higbee Beach WMA")

    def test_a_bird_page_names_the_report(self):
        self.mocks["fetch_notable_sightings"].return_value = [notable_record(*HAWK, days_ago=8, reviewed=True, valid=True)]
        page = self.bird_page(HAWK[0])
        day = month_day(TODAY - timedelta(days=8))
        self.assertContains(page, f"Unusual here. eBird lists it as notable here: a report of 2 at Higbee Beach WMA on {day}, "
                                  "confirmed by its reviewers.")
        self.assertNotContains(page, "may be a vagrant")   # it has a history here
        # A vagrant eBird lists too gets both
        self.mocks["fetch_notable_sightings"].return_value = [notable_record(*BUNTING)]
        cache.clear()
        page = self.bird_page(BUNTING[0])
        self.assertContains(page, "may be a vagrant passing through. eBird lists it as notable here")

    def test_hybrids_and_genus_reports_are_left_to_ebirds_list(self):
        # Under these names they have no history here, however common the birds are
        gull, gulls = "Larus occidentalis x glaucescens", "Larus sp."
        self.mocks["fetch_recent_sightings"].return_value = EBIRD + [
            ebird_record(gull, "Western x Glaucous-winged Gull (hybrid)"), ebird_record(gulls, "gull sp.")]
        data = self.get()
        self.assertFalse(self.card(data, gull)["rarity_event"] or self.card(data, gulls)["rarity_event"])
        self.assertEqual([v["scientific_name"] for v in data["rare_visitors"]], [BUNTING[0]])
        # eBird's list still names one it finds notable
        self.mocks["fetch_notable_sightings"].return_value = [notable_record("Mareca penelope x americana", "Eurasian x American Wigeon (hybrid)")]
        cache.clear()
        self.assertIn("Mareca penelope x americana", [v["scientific_name"] for v in self.get()["rare_visitors"]])

    def test_the_latest_report_of_each_bird_counts_and_the_newest_come_first(self):
        self.mocks["fetch_notable_sightings"].return_value = [
            notable_record(*HAWK, days_ago=6, loc="Old place"),
            notable_record(*HAWK, days_ago=4, loc="Cape May Point"),
            notable_record("Strix varia", "Barred Owl", days_ago=5),
        ]
        rows = self.get()["rare_visitors"]
        # The Painted Bunting, unusual by LeBird's own check, was seen today
        self.assertEqual([r["scientific_name"] for r in rows], [BUNTING[0], HAWK[0], "Strix varia"])
        self.assertIn("Cape May Point", rows[1]["line"])
        self.assertEqual(rows[0]["line"], f"Seen {month_day(TODAY)}")
        self.assertIs(rows[0]["unconfirmed"], False)

    def test_a_failed_notable_call_leaves_the_list_and_isnt_cached(self):
        self.mocks["fetch_notable_sightings"].side_effect = OSError("eBird down")
        data = self.get()
        self.assertEqual([v["scientific_name"] for v in data["rare_visitors"]], [BUNTING[0]])
        self.get()
        self.assertEqual(self.mocks["fetch_notable_sightings"].call_count, 2)
        self.mocks["fetch_notable_sightings"].side_effect = None
        self.mocks["fetch_notable_sightings"].return_value = []
        self.get()
        self.get()
        self.assertEqual(self.mocks["fetch_notable_sightings"].call_count, 3)   # cached once it worked


class RecencyWeightTests(TestCase):
    def test_full_weight_for_the_next_two_weeks(self):
        for days in (0, 7, 14):
            self.assertEqual(_recency_weight(TODAY + timedelta(days=days)), 1.0)

    def test_fades_out_by_four_weeks(self):
        self.assertAlmostEqual(_recency_weight(TODAY + timedelta(days=21)), 0.5)
        self.assertEqual(_recency_weight(TODAY + timedelta(days=28)), 0.0)
        self.assertEqual(_recency_weight(TODAY + timedelta(days=200)), 0.0)

    def test_past_dates_fade_the_same_way(self):
        self.assertAlmostEqual(_recency_weight(TODAY - timedelta(days=21)), 0.5)
        self.assertEqual(_recency_weight(TODAY - timedelta(days=60)), 0.0)
