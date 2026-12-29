"""Shared fixtures and assertions for the BirdLens feature tests."""
import json
import os
import shutil
import subprocess
import tempfile
from datetime import date, timedelta
from html.parser import HTMLParser
from unittest import mock

from django.core.cache import cache

JS_TYPES = {"", "text/javascript", "application/javascript", "module"}


# ── Sample API data ──────────────────────────────────────────────────────────

def ebird_record(sci, common, days_ago=0, loc="Cape May Point State Park", how_many=3, code="code"):
    """One record shaped like eBird's /data/obs/geo/recent response."""
    seen = date.today() - timedelta(days=days_ago)
    return {
        "sciName": sci,
        "comName": common,
        "obsDt": f"{seen.isoformat()} 07:15",
        "locName": loc,
        "howMany": how_many,
        "speciesCode": code,
    }


def notable_record(sci, common, days_ago=0, loc="Higbee Beach WMA", how_many=2, reviewed=False, valid=False,
                   private=False, hour="08:30"):
    """One record shaped like eBird's /data/obs/geo/recent/notable response:
    by default a report eBird's reviewers haven't checked yet."""
    seen = date.today() - timedelta(days=days_ago)
    record = {"sciName": sci, "comName": common, "obsDt": f"{seen.isoformat()} {hour}", "locName": loc,
              "obsReviewed": reviewed, "obsValid": valid, "locationPrivate": private, "speciesCode": "code"}
    if how_many is not None:
        record["howMany"] = how_many
    return record


def inat_result(sci, common, count, taxon_id=1):
    """One result shaped like iNaturalist's /observations/species_counts response."""
    return {
        "count": count,
        "taxon": {
            "id": taxon_id,
            "name": sci,
            "preferred_common_name": common,
            "default_photo": {"medium_url": f"https://static.inaturalist.org/photos/{taxon_id}/medium.jpg",
                              "license_code": "cc-by-nc",
                              "attribution": "(c) Ann Lee, some rights reserved (CC BY-NC)"},
            "wikipedia_url": f"https://en.wikipedia.org/wiki/{sci.replace(' ', '_')}",
        },
    }


# Sun times as get_sun_times returns them (Cape May, early December).
SUN_TIMES = {
    "golden_morning": "7:05 AM – 7:47 AM",
    "golden_evening": "3:55 PM – 4:37 PM",
    "utc_offset": "UTC-5",
    "_offset_h": -5,
    "_mins": {
        "civil_dawn": 395,
        "sunrise": 425,
        "golden_morning_end": 467,
        "solar_noon": 711,
        "golden_evening_start": 955,
        "sunset": 997,
        "civil_dusk": 1027,
    },
}

# Weather as get_weather returns it.
WEATHER = {
    "condition": "Partly cloudy",
    "cloud_cover": 50,
    "wind_mph": 6,
    "wind_direction": "NE",
    "wind_degrees": 45,
    "temperature_f": 48,
    "feels_like_f": 45,
    "humidity": 70,
    "rain_prob": 10,
    "visibility_mi": 9.9,
    "weather_code": 2,
    "photo_quality": "Excellent",
    "is_live": True,
    "insights": ["Partly cloudy skies provide balanced, flattering light for bird portraits."],
}


# What get_place_profile returns for Cape May.
PLACE_PROFILE = {
    "land_cover": {"year": 2025, "parts": [
        {"key": "water", "label": "Open water", "percent": 65},
        {"key": "built", "label": "Towns and roads", "percent": 27},
        {"key": "wetland", "label": "Marsh and wetland", "percent": 8},
    ]},
    "terrain": {"word": "Flat", "centre_ft": 10, "low_ft": 0, "high_ft": 40,
                "text": "Flat, near sea level, with ground from 0 to 40 ft across your search area"},
    "region": {"name": "Atlantic Coastal Pine Barrens", "part_of": "the eastern temperate forests",
               "text": "Atlantic Coastal Pine Barrens, part of the eastern temperate forests"},
    "public_lands": [{"name": "Cape May National Wildlife Refuge", "type": "National wildlife refuge", "restricted": True}],
    "overview": {"title": "Cape May, New Jersey", "text": "Cape May is a seaside resort.",
                 "url": "https://en.wikipedia.org/wiki/Cape_May,_New_Jersey"},
}


class StubbedSourcesMixin:
    """Replaces every network and data-file call made by the bird views.

    Subclasses override the class attributes to shape the data; each mock is
    available as self.mocks[name] for call assertions.
    """

    ebird_records: list = []
    notable_records: list = []     # eBird's notable reports
    inat_all: list = []
    inat_season: list = []
    local_rates: dict = {}
    local_checklists: int | None = None   # None: no local data files
    area_rates: tuple | None = None       # get_area_rates' answer, for places with few checklists
    taxonomy: dict = {}
    sounds: dict | None = None        # get_sounds' answer
    wiki_sections: dict | None = None  # get_wiki_sections' answer
    local_year: list | None = None     # get_local_year's 52 weeks; None without local data
    taxon_profile: dict | None = None  # get_taxon_profile's answer (species pages without a search)
    migration: dict | None = None      # get_migration's answer (the migration map's data)
    has_migration = False              # has_migration_data's answer (whether species pages link the map)
    national_shares: dict = {}         # get_national_shares' answer; {} without local data
    all_paths: dict | None = None      # get_all_paths' answer (the Migration page's birds)
    national_year: list | None = None  # get_national_season's 52 weeks (a bird page with no place)
    time_of_day: dict | None = None    # get_time_of_day's answer
    local_squares: list | None = None  # get_local_squares' answer (Where nearby's map)
    species_code: str | None = None    # get_species_code's answer
    wide_miles: int | None = 75        # wide_radius_miles' answer (a page with area=wide)
    hotspot_rates: dict | None = None  # get_hotspot_rates' answer; None without the data files
    named_hotspots: dict | None = None  # hotspot_names' answer; None without the names file
    rates_at: tuple | None = None      # get_rates_at's answer (other wanted birds at Where nearby's hotspots)
    best_places: dict | None = None    # get_best_places' answer (a bird page with no place)
    has_best_places = True             # places_available's answer (whether a bird page offers Where to go)
    photo_lists: dict = {}             # get_photo_lists' answer: {taxon number: photos}
    week: dict | None = None           # get_week's answer (the results page's week of weather)

    def setUp(self):
        super().setUp()
        # Species scores are cached per search; start every test fresh
        cache.clear()
        self.addCleanup(cache.clear)
        stubs = {
            "fetch_recent_sightings": {"return_value": list(self.ebird_records)},
            "fetch_notable_sightings": {"return_value": list(self.notable_records)},
            "add_usable_photos": {"return_value": True},   # iNat photos for birds whose main one has no licence
            "fetch_species_counts": {"return_value": (list(self.inat_all), list(self.inat_season))},
            "get_local_rates": {"return_value": dict(self.local_rates)},
            "get_local_checklists": {"return_value": self.local_checklists},
            "get_area_rates": {"return_value": self.area_rates},
            "species_counts": {"return_value": []},
            "get_taxonomy": {"return_value": dict(self.taxonomy)},
            "get_sun_times": {"return_value": SUN_TIMES},
            "get_weather": {"return_value": WEATHER},
            "get_week": {"return_value": self.week},
            "get_photo_lists": {"return_value": dict(self.photo_lists)},
            "get_place_profile": {"return_value": dict(PLACE_PROFILE)},
            "get_sounds": {"return_value": self.sounds},
            "get_wiki_sections": {"return_value": self.wiki_sections},
            "get_local_year": {"return_value": self.local_year},
            "get_taxon_profile": {"return_value": self.taxon_profile},
            "get_migration": {"return_value": self.migration},
            "has_migration_data": {"return_value": self.has_migration},
            "get_national_shares": {"return_value": dict(self.national_shares)},
            "get_all_paths": {"return_value": self.all_paths},
            "get_national_season": {"return_value": self.national_year},
            "get_time_of_day": {"return_value": self.time_of_day},
            "get_local_squares": {"return_value": self.local_squares},
            "get_species_code": {"return_value": self.species_code},
            "wide_radius_miles": {"return_value": self.wide_miles},
            "get_hotspot_rates": {"return_value": self.hotspot_rates},
            "hotspot_names": {"return_value": self.named_hotspots},
            "get_rates_at": {"return_value": self.rates_at},
            "get_best_places": {"return_value": self.best_places},
            "places_available": {"return_value": self.has_best_places},
        }
        self.mocks = {}
        for name, kwargs in stubs.items():
            patcher = mock.patch(f"birds.views.{name}", **kwargs)
            self.mocks[name] = patcher.start()
            self.addCleanup(patcher.stop)


# ── Page script checks ───────────────────────────────────────────────────────

class _ScriptCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts: list[str] = []
        self._current: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag != "script":
            return
        attrs = dict(attrs)
        if "src" not in attrs and (attrs.get("type") or "").lower() in JS_TYPES:
            self._current = []

    def handle_data(self, data):
        if self._current is not None:
            self._current.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._current is not None:
            source = "".join(self._current)
            if source.strip():
                self.scripts.append(source)
            self._current = None


def inline_scripts(html: str) -> list[str]:
    collector = _ScriptCollector()
    collector.feed(html)
    return collector.scripts


def _node(testcase) -> str:
    """Where Node.js is. Skips the test without it, but fails in CI."""
    node = shutil.which("node")
    if not node:
        if os.environ.get("CI"):
            testcase.fail("Node.js is required in CI to check page scripts.")
        testcase.skipTest("Node.js isn't installed, so page scripts can't be checked.")
    return node


def run_node(testcase, source: str):
    """Runs a script in Node.js; returns the JSON it printed."""
    node = _node(testcase)
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "script.js")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(source)
        result = subprocess.run([node, path], capture_output=True, text=True, encoding="utf-8", timeout=30)
    testcase.assertEqual(result.returncode, 0, result.stderr)
    return json.loads(result.stdout)


def assert_inline_scripts_parse(testcase, html: str) -> None:
    """Fail if any inline <script> on a rendered page has a JavaScript syntax error.

    Most of BirdLens's behavior lives in these scripts, and a single typo
    silently breaks the whole page. Uses `node --check`, which parses
    without running anything.
    """
    node = _node(testcase)
    scripts = inline_scripts(html)
    testcase.assertTrue(scripts, "Expected the page to have inline scripts.")
    with tempfile.TemporaryDirectory() as tmp:
        for i, source in enumerate(scripts, start=1):
            path = os.path.join(tmp, f"inline-{i}.js")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(source)
            result = subprocess.run([node, "--check", path], capture_output=True, text=True)
            testcase.assertEqual(
                result.returncode, 0,
                f"Inline script {i} of {len(scripts)} has a syntax error:\n{result.stderr}",
            )
