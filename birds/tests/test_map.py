"""Hotspot map: the page, the eBird hotspot proxy and the month-by-month species counts."""
import json
import re
from datetime import date
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qsl

import requests
from django.contrib.staticfiles import finders
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from birds.views import EBIRD_HOTSPOT_URL, MAX_MAP_KM
from core.dates import iso_week
from core.lookups import HEADERS, ServiceBusy
from core.testing import DataFolderMixin, fake_response, write_parquet
from sightings.services import hotspot_rates
from sightings.services.inaturalist import INAT_SPECIES_COUNTS_URL
from users.models import Shoot, Trip
from users.tests.test_accounts import make_user

from .helpers import assert_inline_scripts_parse, run_node


class MapPageTests(SimpleTestCase):
    def setUp(self):
        self.response = self.client.get(reverse("birds:map"))
        self.html = self.response.content.decode()

    def test_renders_the_map_and_its_controls(self):
        self.assertEqual(self.response.status_code, 200)
        self.assertTemplateUsed(self.response, "map.html")
        for element_id in ("map", "map-address", "sugg-list", "type-filter", "search-btn",
                           "locate-btn", "map-status", "month-slider", "season-panel"):
            self.assertIn(f'id="{element_id}"', self.html)

    def test_type_chips_start_hidden_and_unchosen(self):
        self.assertIn('<div class="map-types" id="map-types" hidden>', self.html)
        self.assertIn('data-type="trail" aria-pressed="false">Trails <span class="chip-count"></span>', self.html)
        self.assertEqual(len(re.findall(r'class="chip type-chip"', self.html)), 9)
        self.assertIn("Types come from each hotspot's name", self.html)
        self.assertIn('<script id="hotspot-types" type="application/json">', self.html)

    def test_one_radius_chip_is_selected(self):
        self.assertEqual(len(re.findall(r'class="chip rad-btn is-selected"', self.html)), 1)

    def test_nav_marks_the_map_as_current(self):
        self.assertIn('aria-current="page">Hotspot map<', self.html)

    def test_map_libraries_are_loaded(self):
        for lib in ("leaflet-1.9.4/leaflet.js", "maplibre-gl-5.24.1/", "leaflet.markercluster-1.5.3/"):
            self.assertIn(lib, self.html)

    def test_a_month_that_fails_to_load_offers_to_try_again(self):
        self.assertIn("Couldn't load the birds for", self.html)
        self.assertIn('id="seasonal-retry"', self.html)

    def test_script_calls_the_map_endpoints(self):
        self.assertIn(reverse("birds:hotspots_api"), self.html)
        self.assertIn(reverse("birds:seasonal_api"), self.html)
        self.assertIn(reverse("locations:geocode"), self.html)

    def test_page_scripts_parse(self):
        assert_inline_scripts_parse(self, self.html)

    def test_popups_link_to_the_hotspot_on_google_maps(self):
        html = self.client.get(reverse("birds:map")).content.decode()
        self.assertIn('"https://www.google.com/maps/search/?api=1&query=" + encodeURIComponent(lat + "," + lon)', html)
        self.assertIn("esc(googleMapsUrl(h.lat, h.lng))", html)

    def test_plan_a_shoot_here_fills_in_the_planner(self):
        # So the day and radius can be picked there before searching. It's the popup's
        # only link into LeBird: the hotspot's name used to go straight to the results.
        planner = re.search(r"function plannerUrl\(name, lat, lon, date, trip\) \{(.*?)\n    \}", self.html, re.S).group(1)
        self.assertIn(f'"{reverse("birds:home")}?"', planner)
        self.assertIn("place: name, lat: lat, lon: lon, radius: 2, target_date: date || today()", planner)
        self.assertIn("if (trip) q.trip = trip;", planner)
        self.assertIn('<a class="hs-pop-link" href="\' + esc(LeBird.plannerUrl(h.locName, h.lat, h.lng)) + \'">'
                      "Plan a shoot here</a>", self.html)
        self.assertNotIn(reverse("birds:results") + "?", self.html)   # no link to a search's results

    def test_the_species_group_filters_the_hotspots(self):
        change = self.html.split('groupMenu.addEventListener("change"', 1)[1][:120]
        self.assertIn("updateHotspots();", change)
        slider = self.html.split('getElementById("month-slider").addEventListener("input"', 1)[1].split("});", 1)[0]
        self.assertIn("updateHotspots();", slider)
        for group in ("raptor", "waterbird", "warbler", "songbird", "shorebird", "hummingbird"):
            self.assertIn(f'<option value="{group}">', self.html)
            self.assertRegex(self.html, rf"groupMax: \{{.*\b{group}: \d+")   # its own colour scale

    def test_a_button_goes_back_to_the_searched_pin(self):
        self.assertIn("backButton: function(map, place, back) {", self.html)
        self.assertIn("toPin = function() { map.setView([lat, lon], zoom); };", self.html)

    def test_only_the_months_beside_the_chosen_one_load_ahead(self):
        # Asking iNaturalist for all twelve on every search is how an app gets turned away
        ahead = self.html.split("function schedulePrefetch() {", 1)[1].split("\n}", 1)[0]
        self.assertIn("[currentMonth % 12 + 1, (currentMonth + 10) % 12 + 1]", ahead)
        self.assertEqual(ahead.count("loadSeasonalData("), 1)

    def test_place_search_is_shared_with_the_planner(self):
        self.assertTemplateUsed(self.response, "partials/place_search.html")
        self.assertIn('list: document.getElementById("sugg-list")', self.html)
        self.assertIn("Places.record({name: name, lat: lat, lon: lon});", self.html)

    def test_only_search_moves_the_map(self):
        # Picking a place fills the box, so the radius can still be changed
        search = self.html.split('searchBtn.addEventListener("click"', 1)[1].split("locateBtn.addEventListener", 1)[0]
        self.assertIn("var known = placeSearch.chosen();", search)
        self.assertEqual(search.count("doSearch("), 2)
        # those two, the function itself, and opening at a trip's last place to add a shoot to it
        self.assertEqual(self.html.count("doSearch("), 4)
        self.assertIn("if (ADDING) {\n    addrInput.value = ADDING.start.name;\n    doSearch(", self.html)

    def test_recent_places_start_hidden(self):
        self.assertIn('<div class="map-recent" id="map-recent" hidden>', self.html)

    def test_birds_link_to_their_pages(self):
        self.assertIn(f'var SPECIES_URL = "{reverse("birds:species_detail", args=["SCI"])}";', self.html)
        self.assertIn("speciesUrl(b.scientific_name)", self.html)


class AddingAShootTests(TestCase):
    """A trip's Add a shoot opens the map at its last place, with its shoots pinned."""

    def setUp(self):
        self.user = make_user()
        self.trip = Trip.objects.plan(self.user, "Cape May, New Jersey, United States", 38.93, -74.92, 5,
                                      date(2099, 5, 10))
        Shoot.objects.create(trip=self.trip, place_name="Brigantine, New Jersey, United States", lat=39.45,
                             lon=-74.38, radius=10, date=date(2099, 5, 11))
        self.trip.refresh_span()
        self.client.force_login(self.user)

    def adding(self, **query):
        response = self.client.get(reverse("birds:map"), query)
        return response, json.loads(response.content.decode().split('id="adding-to" type="application/json">', 1)[1]
                                    .split("</script>", 1)[0])

    def test_the_trip_page_sends_its_last_place_and_the_next_day(self):
        trip_page = self.client.get(self.trip.url).content.decode()
        link = re.search(r'class="btn btn-quiet trip-add" href="([^"]+)"', trip_page)
        query = dict(parse_qsl(link.group(1).split("?", 1)[1].replace("&amp;", "&")))
        self.assertEqual(query, {"lat": "39.45", "lon": "-74.38", "place": "Brigantine, New Jersey, United States",
                                 "trip": str(self.trip.pk), "date": "2099-05-12"})
        response, adding = self.adding(**query)
        self.assertContains(response, "Adding a shoot to")
        self.assertEqual(adding["date"], "2099-05-12")
        self.assertEqual(adding["start"], {"lat": 39.45, "lon": -74.38, "name": "Brigantine, New Jersey, United States"})
        self.assertEqual([s["name"] for s in adding["shoots"]], ["Cape May, New Jersey", "Brigantine, New Jersey"])
        self.assertIn("Add as a shoot</a>", response.content.decode())

    def test_only_for_your_own_trip(self):
        self.client.force_login(make_user("bo@example.com"))
        self.assertIsNone(self.adding(trip=self.trip.pk)[1])
        self.client.logout()
        self.assertIsNone(self.adding(trip=self.trip.pk)[1])

    def test_the_planner_passes_the_trip_on_to_the_results(self):
        home = self.client.get(reverse("birds:home")).content.decode()
        self.assertIn('(/^\\d+$/.test(sent.get("trip") || "") ? "&trip=" + sent.get("trip") : "")', home)


def spot(types=(), **per_list):
    """A hotspot of these types where an average checklist lists this many species of each group."""
    return {"numSpeciesAllTime": 100, "types": list(types),
            "groups": {g: {"per_list": n, "then": 3, "ever": 5} for g, n in per_list.items()}}


UNKNOWN = {"numSpeciesAllTime": 4, "groups": None, "types": ["park"]}
DECEMBER = [spot(["trail", "park"], waterbird=7.8, shorebird=0.05), spot(["marsh"], waterbird=0.4), spot(songbird=9), UNKNOWN]
MAY = [spot(["trail", "park"], waterbird=3, shorebird=0.6), spot(["marsh"], waterbird=0.1),
       spot(songbird=9, shorebird=0.2), UNKNOWN]

# The page's own code for the species group, with a stand-in for the map, the menu and the server
GROUP_HARNESS = """
const CAT_LABELS = {waterbird: "Waterbirds", shorebird: "Shorebirds", raptor: "Raptors"}, KM_PER_MILE = 1.609344;
const HOTSPOT_TYPES = [{key: "trail", word: "trail"}, {key: "park", word: "park"}, {key: "marsh", word: "marsh"},
                       {key: "coast", word: "coast"}];
const LeBird = {MONTHS: ["January", "February", "March", "April", "May", "June", "July", "August", "September",
                         "October", "November", "December"], json: (r) => r, why: (failed, words) => words};
let group = "", currentMonth = 12, hotspotsIn = {}, searchedLat = 47.7, searchedLon = -122, selectedRadius = 25;
let searchBtn, locateBtn, said = "", asked = [], server = %(server)s;
const setStatus = (text) => { said = text; }, resetBtn = () => {}, chosenGroup = () => group;
const fetch = (url) => { asked.push(url); const m = url.split("month=")[1];
    return server[m] ? Promise.resolve({hotspots: server[m], has_groups: %(has_groups)s, month: Number(m)})
                     : Promise.reject(new Error("HTTP 502")); };
%(script)s
let shown;
function drawHotspots() { const s = hotspotsToShow(groupShown()); shown = {note: groupNote(chosenGroup(), s.length),
    badges: s.map((h) => countLabel(countAt(h, groupShown()))), counts: typeCounts(groupShown())}; }
const settle = () => new Promise((done) => setTimeout(done, 5));
(async () => { const out = []; %(scenario)s; process.stdout.write(JSON.stringify(out)); })();
"""


class MapScriptMixin:
    """Runs the page's own hotspot filtering in node, against GROUP_HARNESS."""

    def run_js(self, scenario, has_groups=True, server=None):
        html = self.client.get(reverse("birds:map")).content.decode()
        parts = [("function groupShown()", "function scaleMax()"), ("function countAt(", "// Color, text ink"),
                 ("var NO_HOTSPOTS", "function drawHotspots()")]
        script = "".join(start + html.split(start, 1)[1].split(end, 1)[0] for start, end in parts)
        return run_node(self, GROUP_HARNESS % {
            "script": script, "scenario": scenario, "has_groups": json.dumps(has_groups),
            "server": json.dumps(server or {12: DECEMBER, 5: MAY})})


class SpeciesGroupFilterTests(MapScriptMixin, SimpleTestCase):
    """A species group keeps the hotspots where it's regular in the month on the slider."""

    def test_a_group_keeps_the_hotspots_where_its_regular(self):
        out = self.run_js("""
            loadHotspots(); await settle(); out.push(shown);
            for (group of ["waterbird", "shorebird"]) { updateHotspots(); await settle(); out.push(shown); }
        """)
        self.assertEqual([o["badges"] for o in out], [["100", "100", "100", "4"], ["7.8", "0.4"], []])
        self.assertEqual(out[0]["note"], "")
        self.assertEqual(out[1]["note"], "Showing 2 of 4 hotspots: those where birders report a waterbird at least once every "
                                         "5 checklists in December (2010 to 2025). 1 more has too few checklists to say.")
        self.assertIn("There's no hotspot here where birders report a shorebird", out[2]["note"])

    def test_the_month_slider_changes_which_hotspots_show(self):
        out = self.run_js("""
            group = "shorebird"; loadHotspots(); await settle(); out.push(shown.badges);
            currentMonth = 5; updateHotspots(); await settle(); out.push(shown.badges, shown.note);
            currentMonth = 12; updateHotspots(); await settle(); out.push(shown.badges, asked.length);
            group = ""; currentMonth = 7; updateHotspots(); await settle(); out.push(shown.badges.length, asked.length);
        """)
        self.assertEqual(out[:2], [[], ["0.6", "0.2"]])
        self.assertIn("in May (2010 to 2025)", out[2])
        self.assertEqual(out[3:5], [[], 2])   # December was kept, not asked for again
        self.assertEqual(out[5:], [4, 2])     # without a group the month changes nothing

    def test_a_month_chosen_while_the_hotspots_load_is_the_one_shown(self):
        out = self.run_js("""
            group = "shorebird"; loadHotspots(); currentMonth = 5; updateHotspots(); await settle(); out.push(shown);
        """)
        self.assertEqual(out[0]["badges"], ["0.6", "0.2"])

    def test_a_month_that_fails_says_so_and_keeps_the_last_one(self):
        out = self.run_js("""
            group = "waterbird"; loadHotspots(); await settle(); currentMonth = 3; updateHotspots(); await settle();
            out.push(shown, said);
        """)
        self.assertIn("in December", out[0]["note"])
        self.assertIn("Couldn't load the hotspots for March", out[1])

    def test_without_ebird_checklists_every_hotspot_stays(self):
        out = self.run_js('group = "raptor"; loadHotspots(); await settle(); out.push(shown);', has_groups=False)
        self.assertEqual(out[0]["badges"], ["100", "100", "100", "4"])
        self.assertIn("so the map shows them all", out[0]["note"])


class HotspotTypeFilterTests(MapScriptMixin, SimpleTestCase):
    """The type chips keep the hotspots whose names say any of the types chosen."""

    def test_a_type_keeps_its_hotspots_and_two_keep_either(self):
        out = self.run_js("""
            loadHotspots(); await settle(); out.push(shown);
            chosenTypes.add("trail"); drawHotspots(); out.push(shown);
            chosenTypes.add("marsh"); drawHotspots(); out.push(shown);
            chosenTypes.clear(); drawHotspots(); out.push(shown);
        """)
        self.assertEqual(out[0]["counts"], {"trail": 1, "park": 2, "marsh": 1, "coast": 0})
        self.assertEqual(out[0]["note"], "")
        self.assertEqual(out[1]["badges"], ["100"])
        self.assertEqual(out[1]["note"], "Showing 1 of 4 hotspots: those whose names say trail.")
        self.assertEqual(out[2]["badges"], ["100", "100"])
        self.assertEqual(out[2]["note"], "Showing 2 of 4 hotspots: those whose names say trail or marsh.")
        self.assertEqual(out[3]["badges"], ["100", "100", "100", "4"])   # all of them again
        self.assertEqual(out[3]["note"], "")

    def test_three_types_read_as_a_list(self):
        out = self.run_js('loadHotspots(); await settle(); ["coast", "trail", "marsh"].forEach((t) => chosenTypes.add(t)); '
                          'out.push(typeWords());')
        self.assertEqual(out, ["trail, marsh or coast"])   # in the chips' order

    def test_a_type_nobody_has_says_so(self):
        out = self.run_js('loadHotspots(); await settle(); chosenTypes.add("coast"); drawHotspots(); out.push(shown);')
        self.assertEqual(out[0]["badges"], [])
        self.assertEqual(out[0]["note"], "There's no hotspot here whose name says coast.")

    def test_a_species_group_and_a_type_both_apply(self):
        out = self.run_js("""
            group = "waterbird"; loadHotspots(); await settle(); chosenTypes.add("trail"); drawHotspots(); out.push(shown);
            chosenTypes.clear(); chosenTypes.add("park"); drawHotspots(); out.push(shown);
        """)
        self.assertEqual(out[0]["badges"], ["7.8"])
        self.assertEqual(out[0]["note"], "Showing 1 of 4 hotspots: those whose names say trail and where birders report a "
                                         "waterbird at least once every 5 checklists in December (2010 to 2025).")
        # The chips count what each would show: not the park with too few checklists to say
        self.assertEqual(out[0]["counts"], {"trail": 1, "park": 1, "marsh": 1, "coast": 0})
        # The park with too few checklists to say isn't shown, and the note counts only it
        self.assertEqual(out[1]["badges"], ["7.8"])
        self.assertTrue(out[1]["note"].endswith("(2010 to 2025). 1 more has too few checklists to say."), out[1]["note"])

    def test_the_month_slider_leaves_the_types_alone(self):
        out = self.run_js("""
            group = "shorebird"; loadHotspots(); await settle(); chosenTypes.add("trail"); drawHotspots(); out.push(shown.badges);
            currentMonth = 5; updateHotspots(); await settle(); out.push(shown.badges, [...chosenTypes]);
        """)
        self.assertEqual(out, [[], ["0.6"], ["trail"]])

    def test_without_ebird_checklists_the_types_still_filter(self):
        out = self.run_js('group = "raptor"; loadHotspots(); await settle(); chosenTypes.add("trail"); drawHotspots(); '
                          'out.push(shown);', has_groups=False)
        self.assertEqual(out[0]["badges"], ["100"])
        self.assertEqual(out[0]["note"], "LeBird has no checklists to tell which hotspots have raptors, so the map doesn't "
                                         "sort them by birds. Showing 1 of 4 hotspots: those whose names say trail.")


class MapLibrariesTests(SimpleTestCase):
    """The map libraries are served by BirdLens itself, so the maps don't
    depend on a public package site being up."""

    def assets(self, html):
        return re.findall(r'<(?:script|link)[^>]+(?:src|href)="([^"]+\.(?:js|css))"', html)

    def test_both_map_pages_load_their_libraries_from_birdlens(self):
        pages = {
            "hotspot map": reverse("birds:map"),
            "migration map": reverse("birds:species_migration", args=["Buteo platypterus"]),
        }
        for name, url in pages.items():
            with self.subTest(name), mock.patch("birds.views.get_taxonomy", return_value={}):
                assets = self.assets(self.client.get(url).content.decode())
                libraries = [a for a in assets if "/vendor/" in a]
                self.assertGreaterEqual(len(libraries), 4, assets)
                for asset in assets:
                    self.assertTrue(asset.startswith("/static/"), f"{name} loads {asset} from another site")
                    self.assertIsNotNone(finders.find(asset.removeprefix("/static/")), f"{asset} is missing")

    def test_each_library_ships_with_its_licence(self):
        vendor = Path(finders.find("vendor/leaflet-1.9.4/leaflet.js")).parents[1]
        for folder in vendor.iterdir():
            self.assertTrue(any("LICEN" in f.name.upper() for f in folder.iterdir()), folder.name)


@override_settings(EBIRD_API_KEY="test-key")
class HotspotApiTests(SimpleTestCase):
    url = reverse("birds:hotspots_api")
    hotspots = [
        {"locId": "L123", "locName": "Cape May Point State Park", "lat": 38.93, "lng": -74.96,
         "numSpeciesAllTime": 412},
    ]

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_requires_coordinates(self):
        for params in ({}, {"lat": "38.9"}, {"lat": "north", "lon": "-74.9"}, {"lat": "95", "lon": "-74.9"},
                       {"lat": "38.9", "lon": "-74.9", "dist": "far"}, {"lat": "38.9", "lon": "-74.9", "month": "13"}):
            self.assertEqual(self.client.get(self.url, params).status_code, 400, params)

    @mock.patch("core.lookups.requests.get")
    def test_proxies_ebird_with_the_server_side_key(self, get):
        get.return_value = fake_response(self.hotspots)
        response = self.client.get(self.url, {"lat": "38.93", "lon": "-74.9", "dist": "10"})
        self.assertEqual(response.json(), {"hotspots": [{**self.hotspots[0], "groups": None, "types": ["park", "coast"]}],
                                           "has_groups": False, "month": date.today().month})
        args, kwargs = get.call_args
        self.assertEqual(args, (EBIRD_HOTSPOT_URL,))
        self.assertEqual(kwargs["headers"], {**HEADERS, "X-eBirdApiToken": "test-key"})
        self.assertEqual(kwargs["params"], {"lat": 38.93, "lng": -74.9, "dist": 10, "fmt": "json"})

    @mock.patch("core.lookups.requests.get")
    def test_default_distance_is_25(self, get):
        get.return_value = fake_response([])
        self.client.get(self.url, {"lat": "38.93", "lon": "-74.9"})
        self.assertEqual(get.call_args.kwargs["params"]["dist"], 25)

    @mock.patch("core.lookups.requests.get")
    def test_no_wider_than_the_map_offers(self, get):
        get.return_value = fake_response([])
        self.client.get(self.url, {"lat": "38.93", "lon": "-74.9", "dist": "5000"})
        self.assertEqual(get.call_args.kwargs["params"]["dist"], MAX_MAP_KM)

    @mock.patch("core.lookups.requests.get")
    def test_the_same_search_asks_ebird_once(self, get):
        get.return_value = fake_response(self.hotspots)
        first = self.client.get(self.url, {"lat": "38.93", "lon": "-74.9"}).json()
        self.assertEqual(self.client.get(self.url, {"lat": "38.93001", "lon": "-74.9"}).json(), first)
        self.assertEqual(get.call_count, 1)

    @mock.patch("core.lookups.requests.get")
    def test_an_unreachable_ebird_is_an_error_not_an_empty_map(self, get):
        get.return_value = fake_response(error=requests.HTTPError("500 at a private address"))
        with self.assertLogs("birds.views", "WARNING"):
            response = self.client.get(self.url, {"lat": "38.93", "lon": "-74.9"})
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json(), {"error": "Couldn't reach eBird", "hotspots": []})

    def test_key_is_never_sent_to_the_browser(self):
        self.assertNotIn("test-key", self.client.get(reverse("birds:map")).content.decode())


class HotspotGroupTests(DataFolderMixin, SimpleTestCase):
    """What the map's species group menu filters by."""
    url = reverse("birds:hotspots_api")

    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        dec, may = (iso_week(date(date.today().year, month, 15)) for month in (12, 5))
        write_parquet(self.data_dir / hotspot_rates.DENOM_FILE, '"LOCALITY ID" VARCHAR, wk BIGINT, checklists BIGINT',
                      [("L1", dec, 100), ("L2", dec, 60), ("L1", may, 100), ("L2", may, 10)])
        write_parquet(self.data_dir / hotspot_rates.RATES_FILE,
                      'species VARCHAR, "LOCALITY ID" VARCHAR, wk INTEGER, detections BIGINT, checklists BIGINT',
                      [("Mallard", "L1", dec, 80, 100), ("Bald Eagle", "L2", dec, 6, 60), ("Mallard", "L1", may, 20, 100)])

    @mock.patch("core.lookups.requests.get")
    def test_each_hotspot_says_how_much_of_each_group_it_has_that_month(self, get):
        get.return_value = fake_response([{"locId": "L1", "locName": "Pond"}, {"locId": "L2", "locName": "Ridge"},
                                          {"locId": "L9", "locName": "Hardly birded"}])
        december, may = (self.client.get(self.url, {"lat": "38.93", "lon": "-74.9", "month": m}).json() for m in (12, 5))
        self.assertIs(december["has_groups"], True)
        self.assertEqual([h["groups"] for h in december["hotspots"]], [
            {"waterbird": {"per_list": 0.8, "then": 1, "ever": 1}},
            {"raptor": {"per_list": 0.1, "then": 1, "ever": 1}},
            None,   # too few checklists to be in the data
        ])
        self.assertEqual((may["month"], [h["groups"] for h in may["hotspots"]]),
                         (5, [{"waterbird": {"per_list": 0.2, "then": 1, "ever": 1}}, None, None]))
        self.assertEqual(get.call_count, 1)   # another month asks eBird nothing


class SeasonalCountsApiTests(SimpleTestCase):
    url = reverse("birds:seasonal_api")
    results = [
        {"count": 310, "taxon": {"name": "Haliaeetus leucocephalus", "preferred_common_name": "Bald Eagle"}},
        {"count": 95, "taxon": {"name": "Calidris alba", "preferred_common_name": "Sanderling"}},
        {"count": 4, "taxon": {"name": "Empidonax sp."}},
    ]

    def setUp(self):
        # Answers are cached per place and month; don't wait between tries
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = mock.patch("birds.views.SEASONAL_RETRY_WAIT", 0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_rejects_missing_or_bad_parameters(self):
        for params in ({}, {"lat": "38.9"}, {"lat": "38.9", "lon": "-74.9", "month": "May"},
                       {"lat": "38.9", "lon": "-74.9", "month": "13"}):
            self.assertEqual(self.client.get(self.url, params).status_code, 400)

    @mock.patch("core.lookups.requests.get")
    def test_returns_species_for_the_month_with_categories(self, get):
        get.return_value = fake_response({"results": self.results})
        data = self.client.get(self.url, {"lat": "38.9", "lon": "-74.9", "dist": "10", "month": "5"}).json()
        self.assertEqual(data["month"], 5)
        self.assertEqual(data["species"], [
            {"name": "Bald Eagle", "scientific_name": "Haliaeetus leucocephalus", "count": 310, "category": "raptor"},
            {"name": "Sanderling", "scientific_name": "Calidris alba", "count": 95, "category": "shorebird"},
            {"name": "Empidonax sp.", "scientific_name": "Empidonax sp.", "count": 4, "category": "other"},
        ])

    @mock.patch("core.lookups.requests.get")
    def test_asks_inaturalist_for_birds_in_that_month(self, get):
        get.return_value = fake_response({"results": []})
        self.client.get(self.url, {"lat": "38.9", "lon": "-74.9", "dist": "10", "month": "5"})
        args, kwargs = get.call_args
        self.assertEqual(args, (INAT_SPECIES_COUNTS_URL,))
        params = kwargs["params"]
        self.assertEqual((params["month"], params["radius"], params["iconic_taxa"]), ("5", 10, "Aves"))
        self.assertEqual(params["d2"], date.today().isoformat())

    @mock.patch("core.lookups.requests.get")
    def test_defaults_to_this_month(self, get):
        get.return_value = fake_response({"results": []})
        data = self.client.get(self.url, {"lat": "38.9", "lon": "-74.9"}).json()
        self.assertEqual(data["month"], date.today().month)

    @mock.patch("core.lookups.requests.get")
    def test_upstream_error_is_an_error_not_an_empty_month(self, get):
        # So the map offers to try again instead of showing "0 species"
        get.side_effect = requests.ConnectionError("iNaturalist unreachable")
        with self.assertLogs("birds.views", "WARNING"):
            response = self.client.get(self.url, {"lat": "38.9", "lon": "-74.9", "month": "12"})
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json(), {"error": "Couldn't reach iNaturalist", "month": 12, "species": []})
        self.assertEqual(get.call_count, 2)   # tried twice

    @mock.patch("core.lookups.requests.get")
    def test_held_back_by_the_limit_it_doesnt_try_again(self, get):
        with mock.patch("birds.views.species_counts", side_effect=ServiceBusy("at the limit")) as counts:
            response = self.client.get(self.url, {"lat": "38.9", "lon": "-74.9", "month": "12"})
        self.assertEqual((response.status_code, counts.call_count), (502, 1))

    @mock.patch("core.lookups.requests.get")
    def test_a_second_try_can_succeed(self, get):
        get.side_effect = [fake_response(error=requests.HTTPError("429 Too Many Requests")),
                           fake_response({"results": self.results})]
        with self.assertLogs("birds.views", "WARNING"):
            response = self.client.get(self.url, {"lat": "38.9", "lon": "-74.9", "month": "12"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["species"]), 3)

    @mock.patch("core.lookups.requests.get")
    def test_answers_are_reused_but_failures_are_not(self, get):
        params = {"lat": "38.9", "lon": "-74.9", "dist": "16", "month": "12"}
        get.side_effect = requests.ConnectionError("down")
        with self.assertLogs("birds.views", "WARNING"):
            self.client.get(self.url, params)
        get.side_effect = None
        get.return_value = fake_response({"results": self.results})
        first = self.client.get(self.url, params).json()
        self.assertEqual(self.client.get(self.url, params).json(), first)
        self.assertEqual(get.call_count, 3)   # two failed tries, then one answer reused
