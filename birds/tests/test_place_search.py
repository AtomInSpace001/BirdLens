"""Place search shared by the planner and the hotspot map: past searches are kept
in the browser and offered again, most searched first and as you type.

The history code runs in Node.js against a stand-in for the browser's storage.
"""
import json

from django.template.loader import render_to_string
from django.test import SimpleTestCase
from django.urls import reverse

from .helpers import inline_scripts, run_node

HARNESS = """
var store = %(store)s;
var localStorage = {
    getItem: function (k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    setItem: function (k, v) { store[k] = String(v); },
    removeItem: function (k) { delete store[k]; },
};
var window = {};
var clock = 1000;
Date.now = function () { return ++clock; };   // every search a moment after the last
%(script)s
var P = window.BirdLensPlaces;
function names(list) { return list.map(function (p) { return p.name; }); }
var out = (function () { %(scenario)s }());
setTimeout(function () { process.stdout.write(JSON.stringify({out: out, store: store})); }, %(wait)d);
"""

CAPE_MAY = "Cape May, Cape May County, New Jersey, United States"

# A place box with its list, and answers for the place search
PAGE = """
    function el() {
        var on = {}, kids = [], attrs = {}, node = {
            style: {}, value: "", children: kids, parentNode: null,
            get firstChild() { return kids[0] || null; },
            set innerHTML(html) { kids.length = 0; },
            setAttribute: function (k, v) { attrs[k] = v; }, getAttribute: function (k) { return attrs[k]; },
            appendChild: function (c) { kids.push(c); }, querySelectorAll: function () { return kids; },
            closest: function () { return node; }, contains: function () { return true; },
            addEventListener: function (type, fn) { (on[type] = on[type] || []).push(fn); },
            fire: function (type) { (on[type] || []).forEach(function (fn) { fn({}); }); },
            focus: function () { log.push("focus"); node.fire("focus"); }, blur: function () { log.push("blur"); },
            scrollIntoView: function () { log.push("in view"); },
        };
        return node;
    }
    var log = [], picks = [], input = el(), list = el();
    globalThis.document = {createElement: el, addEventListener: function () {}};
    window.matchMedia = function () { return {matches: phone}; };
    var search = P.attach({input: input, list: list, onPick: function (p) { picks.push(p.name); }});
"""


class PlaceHistoryTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        tools, search = ("\n".join(inline_scripts(render_to_string(f"partials/{name}.html"))) for name in ("page_tools", "place_search"))
        cls.script = f"{tools}\nvar LeBird = window.LeBird;\n{search}"

    def run_js(self, scenario, store=None, wait=False):
        """Run a scenario against the history code; returns what it returned and the storage after."""
        raw = {k: v if isinstance(v, str) else json.dumps(v) for k, v in (store or {}).items()}
        source = HARNESS % {"store": json.dumps(raw), "script": self.script, "scenario": scenario, "wait": 50 if wait else 0}
        data = run_node(self, source)
        return data["out"], data["store"]

    def test_a_search_is_offered_again_as_you_type(self):
        out, _ = self.run_js(f"""
            P.record({{name: "{CAPE_MAY}", lat: 38.93, lon: -74.9, radius: 5, date: "2026-12-12"}});
            return {{cape: names(P.matching("cape", 4)), words: names(P.matching("may jer", 4)),
                     middle: names(P.matching("ape", 4)), recent: P.recent(5)}};
        """)
        self.assertEqual(out["cape"], [CAPE_MAY])
        self.assertEqual(out["words"], [CAPE_MAY])   # any order, each word a start of one in the name
        self.assertEqual(out["middle"], [])          # not the middle of a word
        self.assertEqual(out["recent"][0]["radius"], 5)
        self.assertEqual(out["recent"][0]["date"], "2026-12-12")
        self.assertEqual(out["recent"][0]["count"], 1)

    def test_an_empty_box_offers_the_places_searched_most(self):
        out, _ = self.run_js("""
            P.record({name: "Magee Marsh", lat: 41.61, lon: -83.21});
            P.record({name: "Hawk Mountain", lat: 40.64, lon: -75.99});
            P.record({name: "Hawk Mountain", lat: 40.64, lon: -75.99});
            P.record({name: "Point Reyes", lat: 38.07, lon: -122.86});
            return {most: names(P.mostSearched(5)), recent: names(P.recent(5))};
        """)
        self.assertEqual(out["most"], ["Hawk Mountain", "Point Reyes", "Magee Marsh"])
        self.assertEqual(out["recent"], ["Point Reyes", "Hawk Mountain", "Magee Marsh"])

    def test_a_map_search_keeps_the_planners_radius_and_day(self):
        out, _ = self.run_js("""
            P.record({name: "Purdue", lat: 40.42, lon: -86.92, radius: 10, date: "2027-05-12"});
            P.record({name: "Purdue", lat: 40.42, lon: -86.92});
            return P.recent(5);
        """)
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0]["radius"], out[0]["date"], out[0]["count"]), (10, "2027-05-12", 2))

    def test_the_place_in_the_box_and_my_location_are_not_suggested(self):
        out, _ = self.run_js(f"""
            P.record({{name: "My location", lat: 40.42, lon: -86.92}});
            P.record({{name: "{CAPE_MAY}", lat: 38.93, lon: -74.9}});
            return {{same: names(P.matching("{CAPE_MAY.lower()}", 4)), my: names(P.matching("my", 4)),
                     most: names(P.mostSearched(5)), recent: names(P.recent(5))}};
        """)
        self.assertEqual(out["same"], [])
        self.assertEqual(out["my"], [])
        self.assertEqual(out["most"], [CAPE_MAY])
        self.assertEqual(out["recent"], [CAPE_MAY, "My location"])   # still listed as a recent place

    def test_picking_a_place_fills_the_box_and_keeps_its_coordinates(self):
        out, store = self.run_js(f"""
            var phone = false;
            P.record({{name: "{CAPE_MAY}", lat: 38.93, lon: -74.9}});
            {PAGE}
            input.fire("focus");
            var opened = list.style.display;
            list.children[0].fire("click");
            var after = [input.value, list.style.display, search.chosen(), picks.slice(), log.slice()];
            search.choose({{name: "Texas, United States", lat: "31.2", lon: "-99.3", kind: "state"}});
            var texas = search.chosen();
            input.value = "Texas, Uni";
            return {{opened: opened, after: after, texas: texas, edited: search.chosen()}};
        """)
        self.assertEqual(out["opened"], "block")
        self.assertEqual(out["after"], [CAPE_MAY, "none", {"name": CAPE_MAY, "lat": 38.93, "lon": -74.9},
                                        [CAPE_MAY], ["focus", "in view"]])   # Enter in the box searches
        self.assertEqual(out["texas"], {"name": "Texas, United States", "lat": 31.2, "lon": -99.3, "kind": "state"})
        self.assertIsNone(out["edited"])   # no longer the place picked, so it's looked up
        self.assertEqual(json.loads(store["birdlens_places"])[0]["count"], 1)   # picking isn't searching

    def test_on_a_phone_the_keyboard_steps_aside_and_my_location_stays_usable(self):
        out, _ = self.run_js(f"""
            var phone = true;
            {PAGE}
            search.choose({{name: "Magee Marsh", lat: 41.61, lon: -83.21}});
            search.fill({{name: "My location", lat: 47.7, lon: -122}});
            return {{log: log, picks: picks, here: search.chosen(), list: list.style.display}};
        """)
        self.assertEqual(out, {"log": ["blur", "in view"], "picks": ["Magee Marsh"], "list": "none",
                               "here": {"name": "My location", "lat": 47.7, "lon": -122}})

    def test_an_unreachable_place_search_fails_but_no_match_doesnt(self):
        # The pages say "Couldn't reach the place search" for one and "No US place matches" for the other
        _, store = self.run_js("""
            var asked = [], said = [];
            globalThis.fetch = function (url) {
                asked.push(url);
                var status = asked.length === 1 ? 404 : asked.length === 2 ? 503 : 200;
                return Promise.resolve({ok: status === 200, status: status, json: function () {
                    return Promise.resolve(status === 200
                        ? {results: [{display_name: "Duvall, Washington", lat: 47.7, lon: -122, kind: "city"}]} : {error: "x"});
                }});
            };
            function tell(place) { said.push(place); }
            function fail() { said.push("unreachable"); }
            P.lookUp("a").then(tell, fail)
                .then(function () { return P.lookUp("b").then(tell, fail); })
                .then(function () { return P.lookUp("c").then(tell, fail); })
                .then(function () { store.said = JSON.stringify(said); store.asked = JSON.stringify(asked); });
            return null;
        """, wait=True)
        self.assertEqual(json.loads(store["said"]), [
            None, "unreachable", {"name": "Duvall, Washington", "lat": 47.7, "lon": -122, "kind": "city"}])
        self.assertEqual(json.loads(store["asked"])[0], reverse("locations:geocode") + "?q=a")

    def test_case_and_accents_dont_matter(self):
        out, _ = self.run_js("""
            P.record({name: "Cañon City, Colorado", lat: 38.44, lon: -105.24});
            var found = P.find("CAÑON CITY, colorado");
            return {typed: names(P.matching("CANON", 4)), found: found && found.name};
        """)
        self.assertEqual(out["typed"], ["Cañon City, Colorado"])
        self.assertEqual(out["found"], "Cañon City, Colorado")

    def test_the_planners_earlier_list_is_brought_along(self):
        old = [
            {"lat": 40.42, "lon": -86.92, "name": "My location", "radius": 2, "date": "2026-12-01"},
            {"lat": 38.93, "lon": -74.9, "name": CAPE_MAY, "radius": 5, "date": "2026-11-20"},
        ]
        out, store = self.run_js("return P.recent(5);", store={"birdlens_searches": old})
        self.assertEqual([p["name"] for p in out], ["My location", CAPE_MAY])
        self.assertEqual((out[1]["radius"], out[1]["date"]), (5, "2026-11-20"))
        self.assertNotIn("birdlens_searches", store)
        self.assertEqual(len(json.loads(store["birdlens_places"])), 2)

    def test_the_list_keeps_the_latest_and_the_places_searched_most(self):
        out, _ = self.run_js("""
            for (var i = 0; i < 5; i++) P.record({name: "Home patch", lat: 40, lon: -86});
            for (var j = 0; j < 40; j++) P.record({name: "Place " + j, lat: 39, lon: -80 - j / 10});
            return names(P.recent(50));
        """)
        self.assertEqual(len(out), 30)
        self.assertIn("Home patch", out)                                   # searched most
        self.assertEqual(out[:10], [f"Place {j}" for j in range(39, 29, -1)])   # the ten latest
        self.assertNotIn("Place 0", out)                                   # searched once, long ago

    def test_unreadable_storage_starts_a_new_list(self):
        out, _ = self.run_js("""
            var before = P.recent(5).length;
            P.record({name: "Magee Marsh", lat: 41.61, lon: -83.21});
            P.record({name: "No coordinates", lat: "", lon: null});
            return {before: before, after: names(P.recent(5))};
        """, store={"birdlens_places": "not json{"})
        self.assertEqual(out, {"before": 0, "after": ["Magee Marsh"]})
