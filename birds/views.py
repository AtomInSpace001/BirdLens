import json
import logging
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode

from django.contrib.auth.views import redirect_to_login
from django.core.cache import cache
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.cache import patch_cache_control
from django.views.decorators.cache import cache_control
from django.views.decorators.gzip import gzip_page
from django.views.decorators.http import require_POST, require_safe

import requests

from birds import ethics, guide, learn, quiz_scores
from birds.directory import (
    GROUP_NOUNS,
    GROUPS,
    GROUP_NAMES,
    MISSING,
    SENSITIVE,
    all_birds,
    by_scientific_name,
    count_of,
    has_map,
    is_regular,
    missing_weeks,
    most_reported,
    national_share,
    search,
    share_text,
)
from birds.field_guide import (
    best_weeks_words,
    get_field_notes,
    percent,
    season_chart,
    time_of_day_headline,
    time_of_day_reported,
    time_of_day_summary,
    time_of_day_where,
)
from birds.look_alikes import look_alikes
from birds.photo_advice import START, for_birds, for_day, light_for, shoot_subjects
from birds.services.news import get_headlines
from birds.services.solar import get_sun_times, now_at
from birds.services.sounds import get_sounds, library_file
from birds.services.weather import (
    FORECAST_DAYS,
    get_light_suggestions,
    get_shoot_suggestions,
    get_weather,
    get_week,
)
from birds.services.wiki_sections import get_wiki_sections
from birds.utils import get_photo_appeal, get_species_category, inat_taxa, is_photogenic
from locations.services.place_profile import get_place_profile
from sightings.services.best_places import CLOSED, MIN_APART_KM, get_best_places, hotspot_names, places_available
from sightings.services.ebird import (
    compute_recent_score,
    ebird_key,
    fetch_notable_sightings,
    fetch_recent_sightings,
    get_ebird_metadata,
    get_notable,
    not_turned_down,
)
from sightings.services.inaturalist import (
    add_usable_photos,
    fetch_species_counts,
    compute_baseline_score,
    get_bird_photos,
    get_inat_metadata,
    get_photo_lists,
    get_taxon_profile,
    photo_page,
    photo_size,
    season_for_date,
    species_counts,
)
from sightings.services.scorer import RECENT_WEIGHT, compute_expected_scores
from core.dates import date_range, iso_week, long_date, month_day
from core.geo import KM_PER_MILE, distance_km, on_map
from core.limits import limited
from core.lookups import ServiceBusy, ask, run_all
from users.lists import my_lists, state_for
from users.models import Shoot, Trip, UserBird
from sightings.services.local_rates import (
    MIN_WEEK_CHECKLISTS,
    NOT_COVERED,
    RENAMED,
    get_area_rates,
    get_local_checklists,
    get_local_rates,
    get_local_squares,
    get_local_year,
    get_national_shares,
    searched_cells,
    week_window,
    wide_radius_miles,
)
from sightings.services.migration import (
    FLYWAY_REGIONS,
    get_all_paths,
    get_migration,
    get_national_season,
    has_migration_data,
)
from sightings.services.hotspot_rates import MIN_CHECKLISTS as MIN_HOTSPOT_CHECKLISTS
from sightings.services.hotspot_rates import get_group_counts, get_hotspot_rates, get_rates_at
from sightings.services.hotspot_types import type_choices, types_of
from sightings.services.taxonomy import get_species_code, get_taxonomy
from sightings.services.time_of_day import get_time_of_day, season_of

logger = logging.getLogger(__name__)

RADIUS_OPTIONS = [2, 5, 10, 20]   # miles
DEFAULT_RADIUS = 5                 # miles

EBIRD_HOTSPOT_URL = "https://api.ebird.org/v2/ref/hotspot/geo"

# eBird's recent sightings cover the last 14 days. They say a lot about a trip
# in the next two weeks and nothing about one months away, so their weight in
# the score fades out between these two distances from today.
RECENT_FULL_WEIGHT_DAYS = 14
RECENT_NO_WEIGHT_DAYS = 28

# A search's species scores are reused for this long, so opening a bird from
# the list doesn't repeat every lookup the list just made.
SCORES_CACHE_SECONDS = 15 * 60
NO_PHOTOS_CACHE_SECONDS = 2 * 60   # while some birds' photos couldn't be looked up
EBIRD_WAIT = 20                    # seconds for eBird's recent and notable sightings, asked together

# eBird flags a report of a bird this common here (this share of checklists at
# this time of year) for something else, such as a big count: it isn't unusual
REGULAR_RATE = 0.10
UNUSUAL_MOST = 15                  # birds in "Unusual here lately"


def _place_from(request) -> tuple[float, float] | None:
    """The lat and lon in the query string; None when they're missing or not real coordinates."""
    try:
        lat, lon = float(request.GET.get("lat", "")), float(request.GET.get("lon", ""))
    except ValueError:
        return None
    return (lat, lon) if on_map(lat, lon) else None


def _radius_from(request) -> int:
    try:
        r = int(request.GET.get("radius", ""))
    except ValueError:
        return DEFAULT_RADIUS
    return r if r in RADIUS_OPTIONS else DEFAULT_RADIUS


def _wide_miles(request, lat, lon) -> int | None:
    """The miles of a wide area (area=wide: a state, a county, a park), sized
    by how many checklists are around the place; None for a plain radius, or
    without the data to size it. The radius in the query stays the planner's
    (20 miles), for every link that carries it on."""
    if request.GET.get("area") != "wide" or lat is None:
        return None
    return wide_radius_miles(lat, lon)


def _target_date_from(request) -> date:
    """The day in the query string, or else today where the search is."""
    try:
        return date.fromisoformat(request.GET.get("target_date", ""))
    except ValueError:
        place = _place_from(request)
        return now_at(*place).date() if place else date.today()


def _search_from(request) -> dict | None:
    """The place, radius and date of a search in the query string, or None
    when there's no usable place."""
    place = _place_from(request)
    if place is None:
        return None
    return {
        "lat": place[0],
        "lon": place[1],
        "display_name": request.GET.get("display_name", "")[:200] or "this place",
        "radius": _radius_from(request),
        "target_date": _target_date_from(request),
    }


def _search_query(search: dict) -> str:
    return urlencode({**search, "target_date": search["target_date"].isoformat()})


def _recency_weight(target_date: date) -> float:
    """How much today's sightings should count for a trip on target_date (0 to 1)."""
    days_away = abs((target_date - date.today()).days)
    if days_away <= RECENT_FULL_WEIGHT_DAYS:
        return 1.0
    if days_away >= RECENT_NO_WEIGHT_DAYS:
        return 0.0
    return (RECENT_NO_WEIGHT_DAYS - days_away) / (RECENT_NO_WEIGHT_DAYS - RECENT_FULL_WEIGHT_DAYS)


def _local_share(rate: float, checklists: int) -> str:
    """How many local checklists reported a bird, e.g. "12% of 340 reported it"."""
    if not checklists:
        return ""
    share = percent(rate) if rate > 0 else "None"
    return f"{share} of {checklists:,} reported it"


CENT = Decimal("0.01")


def _shown(score: float) -> Decimal:
    """A card's score as pages show it (floatformat:2, or toFixed(2) on tiles)."""
    return Decimal(str(round(score, 6))).quantize(CENT, ROUND_HALF_UP)


def _parts_adding_up_to(values: list[float], total: Decimal) -> list[Decimal]:
    """Round values to cents so they add up to total; the largest remainders take the spare cents."""
    cents = [Decimal(str(v)).quantize(CENT, ROUND_FLOOR) for v in values]
    spare = int((total - sum(cents, Decimal(0))) / CENT)
    by_remainder = sorted(range(len(values)), key=lambda i: values[i] - float(cents[i]), reverse=True)
    for i in by_remainder[:max(spare, 0)]:
        cents[i] += CENT
    return cents


# Shorter names for the score's parts, for the summary beside the score
SHORT_PART_LABELS = {
    "eBird checklists, past years": "Past eBird checklists",
    "iNaturalist records": "iNaturalist records",
    "Recent eBird sightings": "Recent sightings",
}


def _score_parts(scores: dict, card: dict, inat_info: dict, data: "_ScoredSpecies", lat: float, lon: float,
                 radius_km: int, target_date: date) -> dict:
    """How a bird's score adds up, one row per source, for its page.

    Each counted row is value × weight, and the rows add up to the score.
    Rows for sources that don't count say why.
    """
    weights = scores["weights"]
    rows = []

    def add(label, detail, value=None, weight=0.0):
        rows.append({"label": label, "short": SHORT_PART_LABELS[label], "detail": detail,
                     "value": value, "weight": weight, "counted": weight > 0})

    local_ck = scores["local_checklists"]
    if local_ck:
        if weights["local"] > 0:
            local = data.local_rates.get(card["scientific_name"], {})
            if local.get("borrowed"):
                share = f"{_local_share(local['area_rate'], local_ck)} within {data.area_miles} miles"
                if local["own_checklists"]:
                    share += f", and {local['own_detections'] or 'none'} of the {local['own_checklists']} here"
            else:
                share = _local_share(scores["local_rate"], local_ck)
            if local.get("month"):   # _august_rates
                share += (f" within {local['miles']} miles" if local["miles"] else "") + f" in {local['month']}, as it's missing from the data for your dates"
            add("eBird checklists, past years", share, scores["local_rate"], weights["local"])
        else:
            add("eBird checklists, past years",
                f"Only {local_ck} checklists near here, too few to count")
    elif _is_missing(card["common_name"], target_date):
        add("eBird checklists, past years", "It's missing from the data for your dates")

    rank_pct = round(scores["inat_rank"] * 100)
    count = inat_info.get("local_count", 0)
    if scores["baseline"] > 0:
        records = f"{_plural(count, 'record')} nearby, " if count else ""
        if rank_pct == 100:
            inat_detail = f"{records}more than any other bird here"
        elif rank_pct == 0:
            inat_detail = f"{records}fewer than any other bird here"
        else:
            inat_detail = f"{records}more than {rank_pct}% of birds here"
        inat_detail = inat_detail[0].upper() + inat_detail[1:]
    else:
        inat_detail = "No records nearby"
    if weights["inat"] > 0:
        if scores["inat_on_local_scale"] and scores["baseline"] > 0:
            inat_detail += ", so it scores like the bird at that rank in eBird checklists"
        add("iNaturalist records", inat_detail, scores["inat_signal"], weights["inat"])
    else:
        add("iNaturalist records", f"{inat_detail}. Not counted, since no local eBird checklist reported it")

    if weights["recent"] > 0:
        if scores["recent"] > 0:
            seen = card.get("last_seen_date")
            detail = f"Last seen {long_date(seen)}" if seen else "Seen recently"
            if scores["recent_signal"] < scores["recent"]:
                detail += f", lowered from {scores['recent']:.2f} because it's unusual here"
        else:
            detail = "Not reported in the last two weeks"
        if weights["recent"] < RECENT_WEIGHT * 0.999:
            detail += ". Counts less for dates more than two weeks away"
        add("Recent eBird sightings", detail, scores["recent_signal"], weights["recent"])
    else:
        add("Recent eBird sightings", "Not counted for dates more than four weeks away")

    total = _shown(scores["expected"])
    counted = [row for row in rows if row["counted"]]
    for row, cents in zip(counted, _parts_adding_up_to([r["value"] * r["weight"] for r in counted], total)):
        row["adds"] = cents
    for row in rows:
        row["value"] = f"{row['value']:.2f}" if row["counted"] else ""
        row["weight"] = f"{row['weight'] * 100:.0f}%" if row["counted"] else "not counted"

    local_note = ""
    if local_ck and data.area_miles:
        local_note = _borrowed_note(data, local_ck)
    elif local_ck:
        start, end = week_window(target_date)
        n = len(searched_cells(lat, lon, radius_km))
        where = ("the 12-mile grid square your search falls in" if n == 1
                 else f"the {n} grid squares your search touches (each 12 miles across)")
        local_note = (
            f"eBird checklists come from {where}, "
            f"{month_day(start)} to {month_day(end)} in each year from 2010 to 2025."
        )

    return {
        "rows": rows,
        "local_note": local_note,
    }


def _weather_note(lat: float, lon: float, target_date: date) -> str:
    """Explains why a day has no weather, when get_weather returned nothing."""
    days_out = (target_date - now_at(lat, lon).date()).days
    if days_out < 0:
        return "Weather isn't available for past dates."
    if days_out >= FORECAST_DAYS:
        opens = target_date - timedelta(days=FORECAST_DAYS - 1)
        return (f"The forecast for this day isn't out yet. Forecasts reach {FORECAST_DAYS - 1} days ahead, "
                f"so check back from {long_date(opens)}.")
    return "Couldn't load the forecast right now. Reload the page to try again."


@dataclass
class _ScoredSpecies:
    """Every species near a place, scored for one date, plus what the cards show."""
    expected: dict      # scientific name -> scores from compute_expected_scores
    ebird_meta: dict
    inat_meta: dict
    local_rates: dict   # scientific name -> {"rate", "checklists", "common_name"}
    uses_recent: bool
    local_checklists: int | None = None   # past years' checklists here; None without the data
    inat_records: int = 0                 # iNaturalist records within the radius, all time
    # Too few checklists here at this time of year: how far around it also counted, and how many
    area_miles: int | None = None
    area_checklists: int = 0
    notable: dict = field(default_factory=dict)   # scientific name -> its latest notable report (get_notable)


# Below this and MIN_WEEK_CHECKLISTS, a place has too few records to rank birds with any confidence
THIN_INAT_RECORDS = 200
# About the first three screens of a search's birds: none should lack a photo that exists
FIRST_SHOWN = 24


def _in_lower_48(lat: float, lon: float) -> bool:
    return 24.4 <= lat <= 49.5 and -125.0 <= lon <= -66.8


def _plural(n: int, word: str) -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def _borrowed_note(data: _ScoredSpecies, checklists: int) -> str:
    """Says that a thin place's shares also count the area around it."""
    n = data.local_checklists
    own = f"only {_plural(n, 'eBird checklist')}" if n else "no eBird checklists"
    return (f"There {'is' if n == 1 else 'are'} {own} near here for this time of year, so LeBird also "
            f"counts the {checklists:,} within {data.area_miles} miles to judge which birds are around.")


def _data_note(lat: float, lon: float, data: _ScoredSpecies) -> str:
    """A warning for places where the ranking rests on little data, else ""."""
    if data.local_checklists is None:
        return ""  # no local data files at all; nothing to compare against
    if not _in_lower_48(lat, lon):
        return ("The eBird checklists LeBird uses for past years cover the lower 48 states only, "
                "so scores here come from iNaturalist and recent sightings. Compare birds within "
                "this search, not with scores for other places.")
    if data.area_miles:
        return _borrowed_note(data, data.area_checklists)
    if data.local_checklists < MIN_WEEK_CHECKLISTS and data.inat_records < THIN_INAT_RECORDS:
        return (f"Very little birding data near here ({_plural(data.local_checklists, 'eBird checklist')} "
                f"for this time of year and {_plural(data.inat_records, 'iNaturalist record')}), "
                "so this ranking is rough. A wider radius may help.")
    return ""


def _local_rates_by_scientific_name(lat, lon, radius_km, target_date, expected_here) -> dict:
    """Local encounter rates keyed by scientific name; {} without the data files.

    Birds that someone reported near the place that week are kept. Birds
    nobody reported (rate 0) are kept only if iNaturalist or eBird already
    places them here (expected_here, scientific names), so they score 0%
    rather than falling back to iNaturalist; the rest of the country's birds
    stay off the list. For a bird the data leaves out that week, see _august_rates.
    """
    try:
        raw = get_local_rates(lat, lon, radius_km, target_date)
        return _by_scientific_name(raw, expected_here, target_date) if raw else {}
    except Exception:
        return {}


def _is_missing(common_name: str, day: date) -> bool:
    """Whether the data leaves the bird out at this time of year (birds.directory.MISSING)."""
    missing = missing_weeks([common_name])
    return missing is not None and iso_week(day) in missing.weeks


def _by_scientific_name(raw: dict, expected_here, target_date, here=None) -> dict:
    """Rates by the dataset's common names as rates by scientific name, for the
    birds to list: those reported (with here, only those ever reported in it)
    and those already expected, but none the data leaves out that week."""
    taxonomy = get_taxonomy()
    rates = {}
    for common_name, local in raw.items():
        if _is_missing(common_name, target_date):
            continue
        sci_name = taxonomy.get(common_name) or RENAMED.get(common_name)
        reported = local["rate"] > 0 and (here is None or common_name in here)
        if sci_name and (reported or sci_name in expected_here):
            rates[sci_name] = {**local, "common_name": common_name}
    return rates


def _borrowed_rates(lat, lon, radius_km, target_date, expected_here) -> tuple[int | None, int, dict]:
    """For a place with too few checklists at this time of year: (miles, checklists,
    rates by scientific name) of the area around it, or (None, 0, {})."""
    try:
        area = get_area_rates(lat, lon, radius_km, target_date)
        if area:
            miles, raw, here = area
            rates = _by_scientific_name(raw, expected_here, target_date, here)
            if rates:
                return (miles, next(iter(rates.values()))["checklists"],
                        {sci: {**r, "borrowed": True} for sci, r in rates.items()})
    except Exception:
        logger.warning("Couldn't read the checklists around a thin place", exc_info=True)
    return None, 0, {}


def _august_rates(lat, lon, radius_km, target_date, expected_here) -> dict:
    """Rates for the expected birds the data leaves out at this time of year though
    they stay (birds.directory.MISSING): August's here, or in the area around a
    thin place, marked with the "month" and that area's "miles". Left to
    iNaturalist, a sage-grouse led every spring list in its country."""
    taxonomy = get_taxonomy()
    left_out = {taxonomy.get(name) for name in MISSING if _is_missing(name, target_date)} & expected_here
    if not left_out or not _in_lower_48(lat, lon):
        return {}
    august, miles = date(target_date.year, 8, 12), None
    if (_local_checklists(lat, lon, radius_km, august) or 0) >= MIN_WEEK_CHECKLISTS:
        rates = _local_rates_by_scientific_name(lat, lon, radius_km, august, expected_here)
    else:
        miles, _, rates = _borrowed_rates(lat, lon, radius_km, august, expected_here)
    return {sci: {**{key: rates[sci][key] for key in ("rate", "checklists", "common_name")}, "month": "August", "miles": miles}
            for sci in left_out if sci in rates}


def _add_listed_birds(inat_meta: dict, expected: dict) -> None:
    """Birds known here only from eBird checklists have no iNaturalist record to
    take a photo from: give them their iNaturalist number from the US list, so
    add_usable_photos asks for their photo directly. "listed" marks that nothing
    else came with it: no records here and no links."""
    taxa = inat_taxa()
    inat_meta.update({sci: {"common_name": "", "photo_url": "", "photo_credit": "", "taxon_id": taxa[sci],
                            "local_count": 0, "wikipedia_url": "", "listed": True}
                      for sci in expected.keys() - inat_meta.keys() if sci in taxa})


def _local_checklists(lat, lon, radius_km, target_date) -> int | None:
    try:
        return get_local_checklists(lat, lon, radius_km, target_date)
    except Exception:
        return None


def _score_species(lat, lon, radius_km, target_date) -> _ScoredSpecies:
    """Score every species near a place for a date.

    The species list and each species page both use this, so a bird's score
    is always the same on both. Results are cached for SCORES_CACHE_SECONDS
    unless a source failed, so a failure isn't remembered.
    """
    cache_key = f"species-scores-2:{lat:.4f}:{lon:.4f}:{radius_km}:{target_date.isoformat()}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    recency_weight = _recency_weight(target_date)
    uses_recent = recency_weight > 0
    complete = True

    ebird_records, notable_records = [], []
    if uses_recent:
        found = run_all({"recent": lambda: fetch_recent_sightings(lat, lon, radius_km),
                         "notable": lambda: fetch_notable_sightings(lat, lon, radius_km)}, timeout=EBIRD_WAIT)
        complete = found["recent"] is not None and found["notable"] is not None
        # Notable reports waiting for eBird's reviewers aren't among the recent
        # sightings: they count as sightings too, so every notable bird is listed
        ebird_records = (found["recent"] or []) + not_turned_down(found["notable"] or [])
        notable_records = found["notable"] or []

    try:
        inat_all, inat_season = fetch_species_counts(lat, lon, radius_km, target_date=target_date)
    except Exception:
        inat_all, inat_season, complete = [], [], False

    baseline = compute_baseline_score(inat_all, inat_season)
    recent = compute_recent_score(ebird_records)
    expected_here = set(baseline) | set(recent)
    local_checklists = _local_checklists(lat, lon, radius_km, target_date)
    area_miles, area_checklists, local_rates = None, 0, {}
    if _in_lower_48(lat, lon) and local_checklists is not None and local_checklists < MIN_WEEK_CHECKLISTS:
        # iNaturalist mostly knows the birds of the months people visit: left to it,
        # a December list for the Montana badlands was led by summer's birds
        area_miles, area_checklists, local_rates = _borrowed_rates(lat, lon, radius_km, target_date, expected_here)
    if not local_rates:
        local_rates = _local_rates_by_scientific_name(lat, lon, radius_km, target_date, expected_here)
    if local_rates:
        local_rates = {**local_rates, **_august_rates(lat, lon, radius_km, target_date, expected_here)}
    expected = compute_expected_scores(
        baseline,
        recent,
        local_rates or None,
        recency_weight=recency_weight,
    )
    inat_meta = get_inat_metadata(inat_all)
    _add_listed_birds(inat_meta, expected)
    has_photos = add_usable_photos(inat_meta)
    result = _ScoredSpecies(
        expected=expected,
        ebird_meta=get_ebird_metadata(ebird_records),
        inat_meta=inat_meta,
        local_rates=local_rates,
        local_checklists=local_checklists,
        area_miles=area_miles,
        area_checklists=area_checklists,
        inat_records=sum(r.get("count", 0) for r in inat_all),
        uses_recent=uses_recent,
        notable=get_notable(notable_records),
    )
    if complete:
        cache.set(cache_key, result, SCORES_CACHE_SECONDS if has_photos else NO_PHOTOS_CACHE_SECONDS)
    return result


# A bird still here in mid-June at this fraction of its rate now stays to nest. In
# April that keeps Cape May's Ospreys, and drops the White-throated Sparrows of its winter
NESTS_SHARE = 0.2
ARCTIC_LAT = 55


def _nests_here(data: _ScoredSpecies, lat, lon, radius_km, year: int):
    """nests_here(common, sci) for birds.ethics: whether a bird that's here stays to
    nest, by the checklists of mid-June. Yes when there's no telling."""
    @lru_cache(maxsize=1)
    def in_june() -> dict | None:
        june = date(year, 6, 10)
        if (_local_checklists(lat, lon, radius_km, june) or 0) < MIN_WEEK_CHECKLISTS:
            return None
        return _local_rates_by_scientific_name(lat, lon, radius_km, june, set()) or None

    def nests_here(common: str, sci: str) -> bool:
        if ethics.nests_far_north(common, sci) and lat < ARCTIC_LAT:
            return False
        now = data.local_rates.get(sci)
        if now is None or in_june() is None:
            return True
        june = in_june().get(sci, {}).get("rate", 0)
        return june > 0 and june >= NESTS_SHARE * now["rate"]
    return nests_here


NEEDS_ROOM_RATE = 0.02


def _need_room(cards: list[dict], birds: list[dict], data: _ScoredSpecies) -> list[dict]:
    """The birds to say Bird first for: these, {"sci", "common"} each, and the grouse
    on leks and beach nesters among the place's cards that at least 1 checklist in
    50 reports, however far down its list."""
    known = {b["sci"] for b in birds}
    return birds + [{"sci": sci, "common": c["common_name"]} for c in cards
                    if (sci := c["scientific_name"]) not in known and ethics.needs_most_room(c["common_name"], sci)
                    and data.local_rates.get(sci, {}).get("rate", 0) >= NEEDS_ROOM_RATE]


def _species_card(sci_name: str, data: _ScoredSpecies) -> dict:
    """One species, as both the list and its own page show it."""
    scores = data.expected.get(sci_name, {})
    ebird_info = data.ebird_meta.get(sci_name, {})
    inat_info = data.inat_meta.get(sci_name, {})
    local = data.local_rates.get(sci_name, {})
    common_name = (
        ebird_info.get("common_name") or inat_info.get("common_name")
        or local.get("common_name") or sci_name
    )
    # Little or no history here, yet seen lately. Not for hybrids and birds named
    # only to their genus ("Larus sp."), which have little history under those
    # names however common they are: eBird's notable list judges those
    vagrant = scores.get("rarity_event", False) and _one_species(sci_name)
    notable = data.notable.get(sci_name)
    flagged = bool(notable) and local.get("rate", 0) >= REGULAR_RATE
    rarity = vagrant or (bool(notable) and not flagged)
    return {
        "scientific_name": sci_name,
        "common_name": common_name,
        "photo_url": inat_info.get("photo_url"),
        "photo_credit": inat_info.get("photo_credit", ""),
        # Kept precise, so pages round once to 2 places (0.6349 shows 0.63, not 0.64)
        "expected_score": round(scores.get("expected", 0.0), 6),
        "confidence": scores.get("confidence", ""),
        "last_seen_date": ebird_info.get("last_seen_date"),
        # Past years: iNaturalist records or local eBird checklists (2010-2025)
        "has_historical": scores.get("baseline", 0) > 0 or scores.get("local_rate", 0) > 0,
        "has_recent": scores.get("recent", 0) > 0,
        "rarity_event": rarity,           # unusual here: LeBird's own check, or eBird's notable list
        "vagrant": vagrant,
        "notable": notable,               # its latest report on eBird's notable list, or None
        "flagged": flagged,               # a regular bird here eBird flagged a report of anyway
        "category": get_species_category(common_name, sci_name),
        "photo_appeal": get_photo_appeal(common_name, inat_info.get("local_count", 0), rarity),
    }


def _one_species(sci_name: str) -> bool:
    """Not a hybrid ("Larus occidentalis x glaucescens"), and not one of two
    birds ("Larus occidentalis/glaucescens") or a genus ("Larus sp.")."""
    return " x " not in sci_name and "/" not in sci_name and not sci_name.endswith(" sp.")


def _notable_place(card: dict) -> str:
    """Where its notable report was made, unless the bird is one eBird hides."""
    return "" if card["common_name"] in SENSITIVE else card["notable"]["place"]


def _flagged_what(notable: dict) -> str:
    """What eBird flagged in a regular bird's report: its form, when the report
    names one ("Spotted Towhee (maculatus Group)"), else its number."""
    if "(" in notable["common_name"]:
        return f"a report of {notable['common_name']}"
    return f"a report of {notable['count']:,}" if notable["count"] else "a report"


def _unusual_line(card: dict) -> str:
    """Its line in "Unusual here lately": "Seen December 26 at Marymoor Park, 2 birds"."""
    notable = card["notable"]
    if not notable:
        return f"Seen {month_day(card['last_seen_date'])}" if card["last_seen_date"] else ""
    place, count = _notable_place(card), notable["count"]
    where = f" at {place}" if place else ""
    if card["flagged"]:
        return f"eBird flagged {_flagged_what(notable)} on {month_day(notable['day'])}{where}"
    return f"Seen {month_day(notable['day'])}{where}" + (f", {_plural(count, 'bird')}" if count else "")


def _notable_note(card: dict) -> str:
    """What a bird's page says of its notable report, or ""."""
    notable = card.get("notable")
    if not notable:
        return ""
    place, count = _notable_place(card), notable["count"]
    where = f" at {place}" if place else ""
    checked = "confirmed by its reviewers" if notable["confirmed"] else "not yet confirmed by its reviewers"
    if card["flagged"]:
        return f"eBird flagged {_flagged_what(notable)}{where} on {month_day(notable['day'])} as notable, {checked}."
    report = f"a report of {count:,}" if count else "a report"
    return f"eBird lists it as notable here: {report}{where} on {month_day(notable['day'])}, {checked}."


def _unusual_here(cards: list[dict], query: str) -> list[dict]:
    """Unusual here lately: the birds LeBird or eBird counts as unusual here,
    and regular birds eBird flagged a report of, the newest first."""
    rows = []
    for card in cards:
        notable = card["notable"]
        if not notable and not (card["rarity_event"] and card["has_recent"]):
            continue
        day = notable["day"] if notable else card["last_seen_date"]
        rows.append((day or date.min, {
            **{key: card[key] for key in ("common_name", "scientific_name", "photo_url", "photo_credit")},
            "photo_url": card["photo_url"] or "",
            "line": _unusual_line(card),
            "unconfirmed": bool(notable) and not notable["confirmed"],
            "detail_url": f"{reverse('birds:species_detail', args=[card['scientific_name']])}?{query}",
        }))
    rows.sort(key=lambda row: row[0], reverse=True)   # stable: on the same day, the likeliest first
    return [row for _, row in rows[:UNUSUAL_MOST]]


def _ranked_cards(data: _ScoredSpecies) -> list[dict]:
    """Every species near the place, the likeliest first."""
    return sorted((_species_card(sci_name, data) for sci_name in data.expected),
                  key=lambda c: c["expected_score"], reverse=True)


def home(request):
    return render(request, "home.html", learn.facts_context(shown=3))


def _trips_for(request, lat, lon, radius, day) -> dict:
    """Signed in: "trip", the trip this search is already a shoot of; and
    "add_to", the upcoming trips it could be added to, the one the person came
    from (?trip=, from a trip's Add a shoot) first, as "this_trip". Each says
    what adding the search's day would do to it: "becomes", its new days when
    they change, or "too_long", how many days it would run past MAX_DAYS."""
    if not request.user.is_authenticated:
        return {"trip": None, "add_to": [], "this_trip": None, "max_days": Trip.MAX_DAYS}
    shoot = Shoot.objects.filter(trip__user=request.user, lat=lat, lon=lon, radius=radius,
                                 date=day).select_related("trip").first()
    today = date.today()
    trips = [t for t in request.user.trips.all() if t.last_day >= today and (not shoot or t != shoot.trip)]
    this_trip = next((t for t in trips if str(t.pk) == request.GET.get("trip", "")), None)
    if this_trip:
        trips.remove(this_trip)
        trips.insert(0, this_trip)
    for t in trips:
        first, last = min(t.date, day), max(t.last_day, day)
        days = (last - first).days + 1
        t.too_long = days if days > Trip.MAX_DAYS else 0
        t.becomes = date_range(first, last) if not t.too_long and (first, last) != (t.date, t.last_day) else ""
    return {"trip": shoot and shoot.trip, "add_to": trips, "this_trip": this_trip, "max_days": Trip.MAX_DAYS}


@limited
def results_view(request):
    """Fast view: renders the page shell with weather/sun data only.
    Bird data is fetched separately by the browser via birds_data_view."""
    place = _place_from(request)
    if place is None:
        return render(request, "results.html", {"error": "Missing or invalid lat/lon"})
    lat, lon = place
    display_name = request.GET.get("display_name", "")
    radius = _radius_from(request)
    target_date = _target_date_from(request)

    sun_times = get_sun_times(lat, lon, target_date)
    weather = get_weather(lat, lon, target_date)
    if weather.get("cloud_cover") is not None:
        shoot_suggestions = get_shoot_suggestions(
            sun_times,
            weather.get("cloud_cover", 0),
            weather.get("weather_code", 0),
            wind_mph=weather.get("wind_mph") or 0,
            rain_prob=weather.get("rain_prob") or 0,
        )
    else:
        # No forecast for this day: fall back to what the sun alone tells us
        shoot_suggestions = get_light_suggestions(sun_times)

    # The forecast's other days, each a link to this search on that day
    week = get_week(lat, lon, target_date)
    quiz_query = _search_query({"lat": lat, "lon": lon, "display_name": display_name, "radius": radius,
                                "target_date": target_date})
    trip = request.GET.get("trip", "")
    for day in (week or {}).get("days", []):
        if not day["is_shoot"]:
            day["url"] = reverse("birds:results") + "?" + _search_query({
                "lat": lat, "lon": lon, "display_name": display_name, "radius": radius, "target_date": day["day"],
                **({"trip": trip} if trip.isdigit() else {}),
            })

    _mins = sun_times.get("_mins", {})
    context = {
        "lat": lat,
        "lon": lon,
        "display_name": display_name,
        **_trips_for(request, lat, lon, radius, target_date),
        "radius": radius,
        "radius_options": RADIUS_OPTIONS,
        "target_date": target_date.isoformat(),
        "target_date_display": long_date(target_date),
        "season": season_for_date(target_date),
        "sun_times": sun_times,
        "weather": weather,
        "weather_note": "" if weather.get("photo_quality") else _weather_note(lat, lon, target_date),
        "week": week,
        "shoot_suggestions": shoot_suggestions,
        "advice": {"start": START, **for_day(lat, target_date, weather)},
        "rare_care": ethics.RARE,
        "filter_categories": [("all", "All"), *GROUPS],
        "ear_training_url": f"{reverse('birds:ear_training')}?{quiz_query}",
        "sight_quiz_url": f"{reverse('birds:sight_quiz')}?{quiz_query}",
        # Safe JSON blob for the light ribbon JS (local minutes past midnight) —
        # avoids Django vars in <script>
        "gh_data": {
            "targetDate": target_date.isoformat(),
            "offsetH":    sun_times.get("_offset_h", 0),
            "cd":         _mins.get("civil_dawn"),
            "sr":         _mins.get("sunrise"),
            "gm":         _mins.get("golden_morning_end"),
            "sn":         _mins.get("solar_noon"),
            "ge":         _mins.get("golden_evening_start"),
            "ss":         _mins.get("sunset"),
            "cu":         _mins.get("civil_dusk"),
        },
    }
    return render(request, "results.html", context)


@limited
def birds_data_view(request):
    """JSON endpoint: does the expensive eBird + iNat computation.
    Called by the results page JS after the shell has rendered."""
    place = _place_from(request)
    if place is None:
        return JsonResponse({"error": "Missing or invalid lat/lon"}, status=400)
    lat, lon = place
    radius = _radius_from(request)
    target_date = _target_date_from(request)

    data = _score_species(lat, lon, round(radius * KM_PER_MILE), target_date)
    query = _search_query({
        "lat": lat, "lon": lon, "display_name": request.GET.get("display_name", ""),
        "radius": radius, "target_date": target_date,
    })
    ranked = _ranked_cards(data)
    cards = [{
        **{key: value for key, value in card.items() if key != "notable"},
        "photo_url": card["photo_url"] or "",
        "last_seen_date": long_date(card["last_seen_date"]) if card["last_seen_date"] else "",
        "detail_url": f"{reverse('birds:species_detail', args=[card['scientific_name']])}?{query}",
    } for card in ranked]

    subjects = shoot_subjects(cards)
    nests_here = _nests_here(data, lat, lon, round(radius * KM_PER_MILE), target_date.year)
    return JsonResponse({
        "cards":         cards,
        "total_species": len(cards),
        "rare_visitors": _unusual_here(ranked, query),
        # How to photograph the kinds of birds likely here, as HTML
        "photo_advice": render_to_string("partials/photo_advice_birds.html", for_birds(subjects)) if cards else "",
        # What those birds need of you at this time of year, as HTML
        "bird_first": render_to_string("partials/bird_first_now.html",
                                       {"bird_first": ethics.for_birds(_need_room(cards, subjects, data), [target_date], nests_here)}),
        # False for trips far from today: ranks then come from past years only
        "uses_recent_sightings": data.uses_recent,
        # Warns when the ranking rests on little data, or the place is outside the lower 48
        "data_note": _data_note(lat, lon, data),
    })


@limited
def place_profile_view(request):
    """JSON endpoint for the results page's "About this place" section:
    land cover, terrain, region, parks and a short overview. Loaded on its
    own so the bird list never waits for it."""
    place = _place_from(request)
    if place is None:
        return JsonResponse({"error": "Missing or invalid lat/lon"}, status=400)
    radius = _radius_from(request)
    profile = get_place_profile(*place, round(radius * KM_PER_MILE), _target_date_from(request))
    return JsonResponse({"radius_miles": radius, **profile})


@limited
def species_detail_view(request, scientific_name):
    lat, lon = _place_from(request) or (None, None)
    radius = _radius_from(request)
    target_date = _target_date_from(request)

    context = {
        "scientific_name": scientific_name,
        "lat": lat,
        "lon": lon,
        "display_name": request.GET.get("display_name", ""),
        "radius": radius,
        "target_date": target_date.isoformat(),
        "target_date_display": long_date(target_date),
        "season": season_for_date(target_date),
    }

    context["uses_recent_sightings"] = _recency_weight(target_date) > 0
    nests_here = None
    # A wide area answers when to go, so it has no score: that's for a planner's radius
    context["wide_miles"] = wide_miles = _wide_miles(request, lat, lon)

    if lat is not None and not wide_miles:
        radius_km = round(radius * KM_PER_MILE)
        data = _score_species(lat, lon, radius_km, target_date)
        card = _species_card(scientific_name, data)
        scores = data.expected.get(scientific_name, {})
        inat_info = data.inat_meta.get(scientific_name, {})

        context.update({
            **card,
            "notable_note": _notable_note(card),
            "rare_care": ethics.RARE,
            "taxon_id": inat_info.get("taxon_id"),
            "wikipedia_url": inat_info.get("wikipedia_url", ""),
            "score_parts": _score_parts(scores, card, inat_info, data, lat, lon, radius_km, target_date) if scores else None,
        })
        nests_here = _nests_here(data, lat, lon, radius_km, target_date.year)
        if not inat_info or inat_info.get("listed"):
            # Not among this place's iNaturalist birds (a place picked on its own page, say
            # Broad-winged Hawk at Purdue in December): its name and photo as
            # the page without a place has them
            general = _general_profile(scientific_name)
            if context["common_name"] == scientific_name:
                context["common_name"] = general["common_name"] or scientific_name
            for key in ("photo_url", "photo_credit", "taxon_id", "wikipedia_url"):
                context[key] = context.get(key) or general[key]
    else:
        # No search, or a wide area: a general page about the bird
        context.update(_general_profile(scientific_name))

    context["field_notes"] = get_field_notes(context.get("common_name", ""), scientific_name)
    context["light_notes"] = light_for(context.get("common_name", ""), scientific_name)
    context["bird_first"] = ethics.for_bird(context.get("common_name") or scientific_name, scientific_name, target_date, nests_here)
    # Where nearby: none for birds eBird hides; owls get a word about their roosts
    names = _dataset_names(scientific_name, context.get("common_name", ""))
    context["sensitive"] = _is_sensitive(names)
    # Where to go across the US: only offered when there are places to rank
    context["places_anywhere"] = not context["sensitive"] and places_available(names)
    context["roosting"] = context["field_notes"]["family"] in ROOSTING_FAMILIES
    # Mark as found / Want to see: this person's state, or None when signed out
    context["my_bird"] = state_for(request.user, scientific_name)
    context["back"] = request.get_full_path()
    # The big photo at the top: iNaturalist's 1024-pixel copy where the screen
    # can use it (its 500-pixel one, used in lists, shows soft at this size)
    context["photo_large"] = photo_size(context.get("photo_url") or "", "large")
    context["photo_page"] = photo_page(context.get("photo_url") or "")
    if has_migration_data(_dataset_names(scientific_name, "")):
        context["migration_url"] = _migration_url(scientific_name, _search_from(request))
    here = lat is not None and not wide_miles
    query = _search_query(_search_from(request)) if here else ""
    context["look_alikes"] = _look_alikes(scientific_name, data if here else None, query)
    context["compare_search"] = _compare_search(scientific_name, query)
    return render(request, "species_detail.html", context)


# ── Birds that look alike ────────────────────────────────────────────────────

LOOK_ALIKES_SHOWN = 3
COMPARE_MATCHES = 6   # how many birds the Compare search lists
# On at least this share of a place's checklists: likely enough there to be taken for another
LIKELY_RATE = 0.005


def _first_photos(names) -> dict[str, dict]:
    """Each bird's best photo that LeBird may show: {scientific name: {"photo_url", "photo_credit"}}."""
    taxa = inat_taxa()
    found = get_photo_lists([taxa[sci] for sci in names if sci in taxa])
    return {sci: (found.get(taxa.get(sci)) or [{"photo_url": "", "photo_credit": ""}])[0] for sci in names}


def _is_here(sci: str, data: _ScoredSpecies) -> bool:
    """Whether a bird is likely at a search's place and date: by its checklists, or
    where there are none (Alaska, Hawaii) by whether it's been recorded at all. Never
    for one eBird hides."""
    if by_scientific_name()[sci].common_name in SENSITIVE:
        return False
    if data.local_rates:
        return data.local_rates.get(sci, {}).get("rate", 0) >= LIKELY_RATE
    scores = data.expected.get(sci, {})
    return scores.get("baseline", 0) > 0 or scores.get("recent", 0) > 0


def _look_alikes(scientific_name: str, data: _ScoredSpecies | None, query: str) -> dict | None:
    """The bird page's Look-alikes: {"birds": the ones likely at the search's place and
    date (data), nearest in looks first, or without a place or any such the nearest of
    all, those regular in the US before strays, "here": whether they're likely there}.
    None for a bird with none known."""
    known = by_scientific_name()
    names = [sci for sci in look_alikes(scientific_name) if sci in known]
    if not names:
        return None
    here = [sci for sci in names if _is_here(sci, data)] if data else []
    if not here and (shares := get_national_shares()):
        names.sort(key=lambda sci: not is_regular(known[sci], national_share(known[sci], shares)))
    shown = (here or names)[:LOOK_ALIKES_SHOWN]
    # The bird's own are asked for with them, for the arrows on its photo (species_photos_view)
    photos = _first_photos([scientific_name, *shown])
    end = f"?{query}" if query else ""
    birds = []
    for sci in shown:
        rate = data.local_rates.get(sci) if here else None
        birds.append({
            "common_name": known[sci].common_name, "scientific_name": sci, **photos[sci],
            "share": percent(rate["rate"]) if rate else "", "month": rate.get("month", "") if rate else "",
            "url": reverse("birds:species_detail", args=[sci]) + end,
            "compare_url": reverse("birds:compare", args=[scientific_name, sci]) + end,
        })
    return {"birds": birds, "here": bool(here), "shares": any(b["share"] for b in birds),
            "miles": data.area_miles if data else None}


def _compared(sci: str, photo: dict, data: _ScoredSpecies | None, query: str) -> dict:
    """One side of the Compare page. "rate" is its share of the place's checklists, or
    without a place None; "share" and "share_note" say how likely it is, in words."""
    bird = by_scientific_name()[sci]
    rate, share, note = None, "", ""
    if bird.common_name in SENSITIVE:
        note = "Hidden by eBird to protect it"
    elif data is None:
        note = share_text(bird, national_share(bird, get_national_shares()))
    elif bird.common_name in NOT_COVERED:
        note = share_text(bird, None)
    elif data.local_rates:
        local = data.local_rates.get(sci, {})
        rate = local.get("rate", 0)
        share = percent(rate) if rate else ""
        note = "Not reported here at this time of year" if not rate else \
            f"of checklists in {local['month']} (the data has none from spring)" if local.get("month") else "of checklists"
    else:
        note = "Recorded near here" if _is_here(sci, data) else "No records near here"
    notes = get_field_notes(bird.common_name, sci)
    return {
        "common_name": bird.common_name, "scientific_name": sci, **photo,
        "url": reverse("birds:species_detail", args=[sci]) + (f"?{query}" if query else ""),
        "rate": rate, "share": share, "share_note": note,
        "light": light_for(bird.common_name, sci), "where": notes["where_to_look"], "does": notes["watch_for"],
    }


def _likelier(a: dict, b: dict, where: str) -> str:
    """Which of two compared birds a place has more of, in words; "" when its checklists
    can't say. where: "near Duvall, Washington"."""
    if a["rate"] is None or b["rate"] is None or max(a["rate"], b["rate"]) < LIKELY_RATE:
        return ""
    more, less = (a, b) if a["rate"] >= b["rate"] else (b, a)
    if not less["rate"]:
        return f"Only {more['common_name']} is reported {where} at this time of year."
    times = more["rate"] / less["rate"]
    if times < 1.25:
        return f"The two are about equally likely {where} at this time of year."
    much = "over 20 times" if times > 20 else f"about {times:.0f} times" if times >= 2.5 else \
        "about twice" if times >= 1.75 else "about one and a half times"
    return f"{more['common_name']} is {much} as likely as {less['common_name']} {where} at this time of year."


def _pair(first: str, second: str) -> None:
    """Raises Http404 unless they're two birds on the US list, so the address can't
    be used to look up anything else."""
    known = by_scientific_name()
    if first not in known or second not in known or first == second:
        raise Http404("No such pair of birds")


def _compare_search(sci: str, query: str) -> dict | None:
    """The search for any bird to compare with this one (partials/compare_search.html),
    keeping the place in the query string. None for a bird off the US list, which has
    no Compare page."""
    bird = by_scientific_name().get(sci)
    return {"bird": bird.common_name, "url": reverse("birds:compare_find", args=[sci]), "keep": parse_qsl(query)} if bird else None


def compare_find_view(request, first):
    """What that search finds. With partial=1, for the page to show as you type, the birds
    matching ?q= as links to their Compare pages with first. Otherwise (Enter, or no
    JavaScript) the best match's Compare page, or when nothing matches the Birds page,
    which says so and offers every bird."""
    if first not in by_scientific_name():
        raise Http404("No such bird")
    query = request.GET.get("q", "").strip()[:100]
    found = search(query, get_national_shares(), keep=lambda bird: bird.scientific_name != first)
    place = _search_from(request)
    end = f"?{_search_query(place)}" if place else ""
    matches = [{"name": bird.common_name, "url": reverse("birds:compare", args=[first, bird.scientific_name]) + end}
               for bird in found.birds[:COMPARE_MATCHES]]
    if request.GET.get("partial") == "1":
        return render(request, "partials/compare_matches.html", {"query": query, "corrected": found.corrected, "birds": matches})
    return redirect(matches[0]["url"] if matches else _birds_url(query, ""))


@limited
def compare_view(request, first, second):
    """Two birds side by side: photos, sounds and notes, and with a place in the query
    string how likely each is there. Its recordings come from compare_sounds_view."""
    _pair(first, second)
    search = _search_from(request) if request.GET.get("area") != "wide" else None
    query = _search_query(search) if search else ""
    data = None
    if search:
        data = _score_species(search["lat"], search["lon"], round(search["radius"] * KM_PER_MILE), search["target_date"])
    photos = _first_photos([first, second])
    a, b = (_compared(sci, photos[sci], data, query) for sci in (first, second))
    return render(request, "compare.html", {
        "birds": [a, b], "search": search,
        "likelier": _likelier(a, b, f"near {search['display_name']}") if search else "",
        "around": month_day(search["target_date"]) if search else "",
        "miles": data.area_miles or search["radius"] if data else None,
        "has_shares": bool(data and data.local_rates),
        # The family's notes are the same for two birds of a family: said once
        "notes": [{"label": label, "a": a[key], "b": b[key], "same": a[key] == b[key]}
                  for label, key in (("Light", "light"), ("Where to look", "where"), ("What it does", "does"))],
        "sounds_url": reverse("birds:compare_sounds", args=[first, second]),
        "compare_search": _compare_search(first, query),
    })


@limited
def compare_sounds_view(request, first, second):
    """JSON: the Compare page's recordings, {"sounds": {scientific name: its first one, or null}}."""
    _pair(first, second)
    found = _quiz_sounds([first, second])
    return JsonResponse({"sounds": {sci: found[sci]["sounds"][0] if sci in found else None for sci in (first, second)}})


def _ebird_name(scientific_name: str) -> str:
    """The bird's eBird common name (the shortest, if it has several), or ""."""
    return min((common for common, sci in get_taxonomy().items() if sci == scientific_name), key=len, default="")


def _general_profile(scientific_name: str) -> dict:
    """The bird's eBird name (as BirdLens uses everywhere) and iNaturalist's
    photo and links, for a page that doesn't come from a place's list."""
    profile = get_taxon_profile(scientific_name) or {}
    return {
        "common_name": _ebird_name(scientific_name) or profile.get("common_name", ""),
        "photo_url": profile.get("photo_url") or "",
        "photo_credit": profile.get("photo_credit", ""),
        "taxon_id": profile.get("taxon_id"),
        "wikipedia_url": profile.get("wikipedia_url", ""),
    }


@limited
def species_photo_view(request, scientific_name):
    """JSON endpoint for the photo that shows while the pointer rests on a
    link to a bird (static/js/effects.js): {"name", "photo", "credit"}, with
    an empty photo when there's none. Only birds eBird or the US list knows
    are looked up, so the address can't be used to ask iNaturalist anything else."""
    bird = by_scientific_name().get(scientific_name)
    if bird is None and scientific_name not in get_taxonomy().values():
        raise Http404("No such bird")
    profile = _general_profile(scientific_name)
    photo = profile["photo_url"]
    response = JsonResponse({
        "name": bird.common_name if bird else profile["common_name"] or scientific_name,
        # iNaturalist's 240-pixel copy: quick to load, and all a small card can show
        "photo": photo_size(photo, "small") or photo,
        "credit": profile["photo_credit"] if photo else "",
    })
    if photo:
        patch_cache_control(response, public=True, max_age=24 * 3600)
    else:
        patch_cache_control(response, no_store=True)   # iNaturalist may only be out of reach for now
    return response


def _photos_for_scripts(photos: list[dict]) -> list[dict]:
    """iNaturalist's photos of a bird as the pages' scripts take them: "url" and "large"
    (500 and 1024 pixels), "credit", and "page", the photo's own on iNaturalist."""
    return [{"url": p["photo_url"], "large": photo_size(p["photo_url"], "large"),
             "credit": p["photo_credit"], "page": photo_page(p["photo_url"])} for p in photos]


@limited
def species_photos_view(request, scientific_name):
    """JSON for the photos a bird's card and page step through (static/js/card-photos.js):
    {"photos": [see _photos_for_scripts]}, up to PHOTOS_PER_BIRD that LeBird may show,
    iNaturalist's curators' best first. Only birds eBird or the US list knows
    are looked up, as for species_photo_view."""
    if scientific_name not in by_scientific_name() and scientific_name not in get_taxonomy().values():
        raise Http404("No such bird")
    taxon_id = inat_taxa().get(scientific_name) or (get_taxon_profile(scientific_name) or {}).get("taxon_id")
    photos = get_bird_photos(taxon_id) if taxon_id else []
    response = JsonResponse({"photos": _photos_for_scripts(photos or [])})
    if photos is None:
        patch_cache_control(response, no_store=True)   # iNaturalist may only be out of reach for now
    else:
        patch_cache_control(response, public=True, max_age=24 * 3600)
    return response


# Longest a species page's guide waits for its sounds, Wikipedia and local data
GUIDE_TIMEOUT = 15
# Owls: easily disturbed at their roosts, so their page says so beside where they're seen
ROOSTING_FAMILIES = {"Strigidae", "Tytonidae"}


def _dataset_names(scientific_name: str, common_name: str) -> set[str]:
    """The bird's names in the local eBird data: its current eBird name, any
    older name it had (RENAMED), and the name the page shows."""
    names = {common for common, sci in get_taxonomy().items() if sci == scientific_name}
    names |= {old for old, sci in RENAMED.items() if sci == scientific_name}
    if common_name:
        names.add(common_name)
    return names


class _Shared:
    """One lookup several of a page's jobs need: the first job to ask does
    it, and the others wait for its answer (None if it failed)."""

    def __init__(self, fn):
        self._fn = fn
        self._lock = threading.Lock()
        self._done = False
        self._value = None

    def __call__(self):
        with self._lock:
            if not self._done:
                try:
                    self._value = self._fn()
                finally:
                    self._done = True
            return self._value


def _season(local_year, names, target_date):
    weeks = local_year()
    return season_chart(weeks, target_date, missing=missing_weeks(names)) if weeks else None


def _national_season(national_year, names, target_date):
    weeks = national_year()
    return season_chart(weeks, target_date, where="range", missing=missing_weeks(names)) if weeks else None


# A trip week where the bird is reported on less than this share of its peak
# rate falls outside its season: a few strays aren't a time of day to plan by
OFF_SEASON_SHARE = 0.2


def _times_of_day(lat, lon, names, year, target_date):
    """The bird's parts of the day, twice: (for its time of day section, in the
    trip's season, or, when it isn't around then (a summer bird asked about in
    winter), in its best season; for Your best chance, in its best season
    whatever the trip's day). Its best season is that of its peak week here,
    or across its range without a place, and its parts are marked best_season.
    Without a peak week, or too few checklists in its season, both are the
    trip's season's; either is None without the data.

    year: the bird's 52 weeks here, or across its range without a place."""
    tod = best = get_time_of_day(lat, lon, names, target_date)
    weeks = year()
    chart = season_chart(weeks, target_date, where="here" if lat is not None else "range") if weeks else None
    if chart and chart["peak_week"]:
        peak_day = date.fromisocalendar(target_date.year, chart["peak_week"], 4)
        if season_of(peak_day) == season_of(target_date):
            best = tod and {**tod, "best_season": True}
        else:
            other = get_time_of_day(lat, lon, names, peak_day)
            if time_of_day_reported(other):
                best = {**other, "best_season": True}
                trip = chart["weeks"][chart["trip_week"] - 1]
                off_season = not trip["thin"] and (trip["rate"] or 0) < OFF_SEASON_SHARE * chart["peak"]
                if off_season or not time_of_day_reported(tod):
                    tod = best
    return _time_words(tod), _time_words(best)


def _time_words(tod: dict | None) -> dict | None:
    if tod is None:
        return None
    return {**tod, "best_season": tod.get("best_season", False), "summary": time_of_day_summary(tod),
            "headline": time_of_day_headline(tod), "where": time_of_day_where(tod)}


# Where nearby reaches this far, or as far as a wide area does, and lists at
# most this many hotspots
NEARBY_KM = 50
NEARBY_HOTSPOTS = 20
# Under each, the other birds on your Want to see list reported there on at
# least ALSO_MIN of its checklists, the likeliest ALSO_SHOWN of them by name;
# looked up for at most ALSO_BIRDS of them
ALSO_MIN = 0.05
ALSO_SHOWN = 3
ALSO_BIRDS = 200


def _nearby_weeks(local_year, target_date) -> dict:
    """The four weeks Where nearby shows: those around the bird's peak week
    here ("best_weeks"), or the trip's when it has none. "day": the day to
    plan a shoot for then, the next of the peak week, or the trip's."""
    weeks = local_year()
    chart = season_chart(weeks, target_date) if weeks else None
    best = bool(chart and chart["peak_week"])
    wk = chart["peak_week"] if best else iso_week(target_date)
    # The weeks pool every year from 2010 to 2025, so they're named without one
    first, last = week_window(date.fromisocalendar(target_date.year, wk, 1))
    day = _next_week_day(wk, date.today()) if best else target_date
    return {"week": wk, "best_weeks": best, "from": month_day(first), "to": month_day(last), "day": day.isoformat()}


def _squares(lat, lon, names, weeks, extent_km):
    """The squares within extent_km (50, or a wide area's) in the weeks
    Where nearby shows (_nearby_weeks)."""
    squares = get_local_squares(lat, lon, names, weeks["week"], extent_km=extent_km)
    if not squares:
        return None
    return {"week": weeks["week"], "best_weeks": weeks["best_weeks"], "from": weeks["from"], "to": weeks["to"],
            "km": extent_km, "squares": squares}


def _hotspots(lat, lon, names, wk, extent_km):
    """The public eBird hotspots within extent_km where the bird is reported on
    the largest share of checklists in the four weeks around wk, every year
    from 2010 to 2025, at most NEARBY_HOTSPOTS: [{"loc_id", "name", "lat",
    "lon", "distance_km", "checklists", "rate"}]. A hotspot with fewer than
    MIN_HOTSPOT_CHECKLISTS checklists in those weeks says little and is left
    out, as is one that didn't report it, or one whose name says the public
    can't get in. None without the hotspot files, or for a bird they can't
    measure."""
    rates = get_hotspot_rates(names, wk)
    named = hotspot_names() if rates is not None else None
    if named is None:
        return None
    found = []
    for loc, r in rates.items():
        info = named.get(loc)
        if not r["detections"] or r["checklists"] < MIN_HOTSPOT_CHECKLISTS or not info or CLOSED.search(info["name"]):
            continue
        km = distance_km(lat, lon, info["lat"], info["lon"])
        if km <= extent_km:
            found.append({"loc_id": loc, "name": info["name"], "lat": info["lat"], "lon": info["lon"],
                          "distance_km": round(km, 1), "checklists": r["checklists"],
                          "rate": round(r["detections"] / r["checklists"], 4)})
    found.sort(key=lambda h: (-h["rate"], -h["checklists"], h["distance_km"]))
    return found[:NEARBY_HOTSPOTS]


def _wanted_birds(user, scientific_name) -> list[dict]:
    """The other birds on someone's Want to see list (saved, not found yet)
    that hotspots can be measured for: [{"sci", "common", "names"}]. Sensitive
    birds are left out, as eBird hides where they're seen. [] when signed out."""
    if not user.is_authenticated:
        return []
    wanted = []
    birds = (UserBird.objects.filter(user=user, saved=True, found_on__isnull=True)
             .exclude(scientific_name=scientific_name).values_list("scientific_name", "common_name")[:ALSO_BIRDS])
    for sci, common in birds:
        names = _dataset_names(sci, common)
        if names and not _is_sensitive(names):
            wanted.append({"sci": sci, "common": common, "names": names})
    return wanted


def _with_wanted(hotspots, wanted, wk):
    """Gives each hotspot "also": the wanted birds reported on at least
    ALSO_MIN of its checklists in the same weeks, the likeliest first, at most
    ALSO_SHOWN as [{"sci", "common", "rate"}]; and "also_more", how many more
    there are. Hotspots are returned unchanged with no wanted birds, or when
    the figures can't be read."""
    if not hotspots or not wanted:
        return hotspots
    answer = get_rates_at([h["loc_id"] for h in hotspots], {name for b in wanted for name in b["names"]}, wk)
    if answer is None:
        return hotspots
    reports = answer[1]
    for h in hotspots:
        here = []
        for b in wanted:
            rate = sum(reports.get((h["loc_id"], name), 0) for name in b["names"]) / h["checklists"]
            if rate >= ALSO_MIN:
                here.append({"sci": b["sci"], "common": b["common"], "rate": round(rate, 4)})
        here.sort(key=lambda b: (-b["rate"], b["common"]))
        h["also"], h["also_more"] = here[:ALSO_SHOWN], max(0, len(here) - ALSO_SHOWN)
    return hotspots


EBIRD_SPECIES_URL = "https://ebird.org/species/"
EBIRD_EXPLORE_URL = "https://ebird.org/explore"   # eBird's species search


def species_ebird_view(request, scientific_name):
    """Forwards to eBird's page for the bird, so a Photo ID guess can be checked
    against eBird's photos, sounds and maps. eBird's pages are named by its own
    species code, looked up here; without one (eBird unreachable, or not a bird
    it lists) the link lands on eBird's species search instead."""
    code = get_species_code(scientific_name)
    if not code:
        return redirect(EBIRD_EXPLORE_URL)
    return redirect(EBIRD_SPECIES_URL + quote(code, safe=""))


@limited
def species_guide_view(request, scientific_name):
    """JSON for the species page's field guide, loaded after the page:
    the bird's year at the searched place, or across its lower-48 range
    without one (national_season); its best time of day; recordings; and
    Wikipedia passages. Each part is null when it can't be had, without
    holding up the others."""
    common_name = request.GET.get("common_name", "")[:100]
    lat, lon = _place_from(request) or (None, None)
    target_date = _target_date_from(request)

    jobs = {
        "sounds": lambda: get_sounds(scientific_name),
        "wiki": lambda: get_wiki_sections(common_name, scientific_name),
    }
    wide_miles = _wide_miles(request, lat, lon)
    radius_km = round((wide_miles or _radius_from(request)) * KM_PER_MILE)
    names = _dataset_names(scientific_name, common_name)
    local_year = _Shared(lambda: get_local_year(lat, lon, radius_km, names))
    national_year = _Shared(lambda: get_national_season(names))
    sensitive = _is_sensitive(names)
    extent_km = max(NEARBY_KM, radius_km)
    nearby_weeks = _Shared(lambda: _nearby_weeks(local_year, target_date))
    # Read here: the jobs run in other threads, away from the request's database connection
    wanted = _wanted_birds(request.user, scientific_name) if lat is not None and not sensitive else []
    if lat is not None:
        jobs["season"] = lambda: _season(local_year, names, target_date)
        if not sensitive:
            jobs["squares"] = lambda: _squares(lat, lon, names, nearby_weeks(), extent_km)
            jobs["hotspots"] = lambda: _with_wanted(_hotspots(lat, lon, names, nearby_weeks()["week"], extent_km),
                                                    wanted, nearby_weeks()["week"])
            jobs["weeks"] = nearby_weeks
    else:
        jobs["national_season"] = lambda: _national_season(national_year, names, target_date)
        if not sensitive and places_available(names):
            jobs["best_places"] = lambda: _best_places(names, date.today())
    jobs["times"] = lambda: _times_of_day(lat, lon, names, local_year if lat is not None else national_year,
                                          target_date)
    guide = run_all(jobs, timeout=GUIDE_TIMEOUT)
    for key in ("season", "national_season", "best_places"):
        guide.setdefault(key, None)
    guide["time_of_day"], guide["best_time"] = guide.pop("times", None) or (None, None)
    # Where nearby, for a place: eBird hides sensitive birds, and so does BirdLens
    guide["spots"] = None
    if lat is not None:
        guide["spots"] = {"sensitive": sensitive, "squares": guide.pop("squares", None),
                          "hotspots": guide.pop("hotspots", None), "km": extent_km, **(guide.pop("weeks", None) or {})}
    return JsonResponse(guide)


def _best_places(names, today: date) -> dict | None:
    """Where to go for the bird across the US, for its page without a place:
    {"places": [{"name", "state", "loc_id", "lat", "lon", "rate" and
    "checklists" (in its best four weeks), "when" and "peak" (in words),
    "date" (the next of its peak weeks, to plan a trip by)}], "apart_miles"}.
    None without the data."""
    found = get_best_places(names)
    if found is None:
        return None
    places = []
    for p in found["places"]:
        day = _next_week_day(p["week"], today)
        words = best_weeks_words(p["weeks"], p["week"], day.isocalendar()[0])
        places.append({
            "name": p["name"], "state": p["state"], "loc_id": p["loc_id"], "lat": p["lat"], "lon": p["lon"],
            "rate": round(p["detections"] / p["checklists"], 4), "checklists": p["checklists"],
            "when": words["when"], "peak": words["peak"], "date": day.isoformat(),
        })
    return {"places": places, "apart_miles": round(MIN_APART_KM / KM_PER_MILE)}


def _next_week_day(wk: int, today: date) -> date:
    """The next Thursday of ISO week wk, or today while the four weeks around
    it are still under way (in the first days of January, last year's week 52
    may be)."""
    thursdays = (date.fromisocalendar(year, wk, 4) for year in range(today.year - 1, today.year + 2))
    return max(next(day for day in thursdays if today - day <= timedelta(weeks=2)), today)


def _is_sensitive(names) -> bool:
    """Whether eBird hides the bird's whereabouts (birds.directory.SENSITIVE)."""
    return any(name in SENSITIVE for name in names)


# ── Migration map ────────────────────────────────────────────────────────────

def _migration_url(scientific_name: str, search: dict | None) -> str:
    url = reverse("birds:species_migration", args=[scientific_name])
    return f"{url}?{_search_query(search)}" if search else url


def _parse_week(raw) -> int | None:
    try:
        week = int(raw)
    except (TypeError, ValueError):
        return None
    return week if 1 <= week <= 52 else None


@limited
def species_migration_view(request, scientific_name):
    """A bird's year across the lower 48: where it's reported week by week,
    and which way those reports move in spring and fall. The data loads from
    species_migration_data_view. A search in the query string is pinned on
    the map and the week slider starts at its date; a week (from the
    Migration page) starts it there instead, with the way back to that week."""
    search = _search_from(request)
    week = _parse_week(request.GET.get("week"))
    common_name = _ebird_name(scientific_name)
    missing = missing_weeks([common_name])
    species_url = reverse("birds:species_detail", args=[scientific_name])
    if search:
        start, start_from = iso_week(search["target_date"]), "trip"
        back_url, back_text = f"{species_url}?{_search_query(search)}", f"Back to {common_name or scientific_name}"
    elif week:
        start, start_from = week, "picked"
        back_url, back_text = f"{reverse('birds:migration')}?week={week}", "Back to Migration"
    else:
        start, start_from = iso_week(date.today()), "today"
        back_url, back_text = species_url, f"Back to {common_name or scientific_name}"
    return render(request, "species_migration.html", {
        "scientific_name": scientific_name,
        "common_name": common_name,
        "search": search,
        "back_url": back_url,
        "back_text": back_text,
        # Opened from the Migration page, the back link doesn't lead to the bird
        "field_guide_url": species_url if start_from == "picked" else "",
        "page_data": {
            "dataUrl": reverse("birds:species_migration_data", args=[scientific_name]),
            "startWeek": start,
            "startFrom": start_from,
            "place": {"lat": search["lat"], "lon": search["lon"], "name": search["display_name"]} if search else None,
            # Said for a week without reports, for a bird the data leaves out for a season
            "missing": f"the eBird data has no reports of it from {missing.months}, {missing.why}" if missing else "",
        },
    })


@limited
@gzip_page
@cache_control(max_age=3600)
def species_migration_data_view(request, scientific_name):
    """JSON for the migration map: see sightings.services.migration.get_migration.
    Looked up by the bird's own eBird names only, never a name from the query."""
    return JsonResponse({"migration": get_migration(_dataset_names(scientific_name, ""))})


# ── Birds and Migration pages ────────────────────────────────────────────────

BIRDS_SHOWN = 30          # birds a list shows before "Show all"
MAP_SEARCH_SHOWN = 8      # birds the Migration page's search lists


def _bird_rows(birds, shares: dict, week: int | None = None, user=None) -> list[dict]:
    """What a list row shows for each bird: its names, family and group,
    how commonly it's reported, links to its page and migration map, and,
    for someone signed in, whether they've found or photographed it, or want to see it."""
    found, saved, photographed = my_lists(user) if user is not None else (set(), set(), set())
    rows = []
    for bird in birds:
        share = national_share(bird, shares)
        map_url = ""
        if has_map(share):
            map_url = reverse("birds:species_migration", args=[bird.scientific_name])
            if week:
                map_url += f"?week={week}"
        rows.append({
            "bird": bird,
            # Without the local data, every bird would read "not in the data"
            "share_text": share_text(bird, share) if shares else "",
            "detail_url": reverse("birds:species_detail", args=[bird.scientific_name]),
            "map_url": map_url,
            "found": bird.scientific_name in found,
            "saved": bird.scientific_name in saved,
            "photographed": bird.scientific_name in photographed,
        })
    return rows


def _birds_url(query: str, group: str, show_all: bool = False, photogenic: bool = False) -> str:
    params = {key: value for key, value in (("q", query), ("group", group), ("photogenic", "1" if photogenic else ""),
                                            ("all", "1" if show_all else "")) if value}
    return f"{reverse('birds:bird_index')}?{urlencode(params)}" if params else reverse("birds:bird_index")


def _bird_status(query: str, corrected: str, group: str, matches: int, total: int, has_data: bool,
                 photogenic: bool = False, unfiltered: int = 0):
    """The sentence above the Birds page's list, and a link to go with it
    (or None). With photogenic, matches and total count only the photogenic
    birds, and unfiltered is how many matched before that."""
    def count(n, in_group=""):
        text = count_of(n, in_group)   # "12 raptors"
        return text.replace(" ", " photogenic ", 1) if photogenic else text

    if not query:
        if photogenic and not total:
            return (f"None of the {GROUP_NOUNS[group][1]} are on the photogenic list.",
                    {"url": _birds_url("", "", photogenic=True), "text": "See every photogenic bird"})
        return f"{count(total, group)}, {'the most reported first' if has_data else 'A to Z'}.", None
    if not matches:
        if photogenic and unfiltered:
            return (f"No photogenic birds match “{query}”.",
                    {"url": _birds_url(query, ""), "text": f"See the {count_of(unfiltered)} that do"})
        return (f"No birds match “{query}”. Try part of a name, like “hawk” or “red tail”, "
                "or a scientific name such as “Buteo”."), None
    searched = corrected or query
    if not total:
        noun = ("photogenic " if photogenic else "") + GROUP_NOUNS[group][1]
        return (f"None of the {noun} match “{searched}”.",
                {"url": _birds_url(query, "", photogenic=photogenic), "text": f"See all {count(matches)} that do"})
    verb = "matches" if total == 1 else "match"
    if corrected:
        return f"No birds match “{query}”. Showing {count(total, group)} that {verb} “{corrected}”.", None
    return f"{count(total, group)} {verb} “{query}”.", None


# The full list runs to 650 KB of HTML; these pages hold no secrets, so
# compressing them is safe
@gzip_page
def bird_index_view(request):
    """The Birds page: search every bird on the US list by name, or browse
    it by group, the most commonly reported first; photogenic=1 keeps only
    the birds photographers seek out. With partial=1, only the results, for
    the page to swap in as you type."""
    query = request.GET.get("q", "").strip()[:100]
    group = request.GET.get("group", "")
    group = group if group in GROUP_NAMES else ""
    photogenic = request.GET.get("photogenic") == "1"
    show_all = request.GET.get("all") == "1"
    shares = get_national_shares()
    corrected = ""
    if query:
        found = search(query, shares)
        matches, corrected = found.birds, found.corrected
    else:
        matches = most_reported(shares)
    unfiltered = len(matches)
    if photogenic:
        matches = [bird for bird in matches if is_photogenic(bird.common_name)]
    counts = Counter(bird.group for bird in matches)
    in_group = [bird for bird in matches if not group or bird.group == group]
    shown = in_group if show_all else in_group[:BIRDS_SHOWN]
    status, status_link = _bird_status(query, corrected, group, len(matches), len(in_group), bool(shares),
                                       photogenic, unfiltered)
    context = {
        "query": query,
        "group": group,
        "photogenic": photogenic,
        "status": status,
        "status_link": status_link,
        # While searching or filtering, only the groups with birds (and the one chosen)
        "groups": [
            {"key": key, "name": name, "count": f"{len(matches) if not key else counts.get(key, 0):,}",
             "url": _birds_url(query, key, photogenic=photogenic)}
            for key, name in (("", "All"), *GROUPS)
            if not (query or photogenic) or not key or key == group or counts.get(key)
        ],
        "rows": _bird_rows(shown, shares, user=request.user),
        "total": f"{len(in_group):,}",
        "more": len(in_group) - len(shown),
        "show_all_url": _birds_url(query, group, show_all=True, photogenic=photogenic),
        "show_fewer_url": (_birds_url(query, group, photogenic=photogenic)
                           if show_all and len(in_group) > BIRDS_SHOWN else ""),
        "bird_count": f"{len(all_birds()):,}",
        "has_data": bool(shares),
    }
    template = "partials/bird_results.html" if request.GET.get("partial") == "1" else "birds.html"
    return render(request, template, context)


@gzip_page
def migration_view(request):
    """The Migration page: which birds are on the move across the lower 48
    in a chosen week (loaded from migration_moving_view), and a search for
    any bird's migration map. With partial=1, only the search's results."""
    query = request.GET.get("q", "").strip()[:100]
    week = _parse_week(request.GET.get("week"))
    group = request.GET.get("group", "")
    where = request.GET.get("where", "")
    shares = get_national_shares()
    rows, corrected, more = [], "", 0
    if query:
        found = search(query, shares, keep=lambda bird: has_map(national_share(bird, shares)))
        rows = _bird_rows(found.birds[:MAP_SEARCH_SHOWN], shares, week)
        corrected, more = found.corrected, max(len(found.birds) - MAP_SEARCH_SHOWN, 0)
    search_context = {
        "query": query, "corrected": corrected, "rows": rows, "more": more,
        "more_url": _birds_url(query, ""), "has_data": bool(shares),
    }
    if request.GET.get("partial") == "1":
        return render(request, "partials/migration_search.html", search_context)
    today = date.today()
    this_week = iso_week(today)
    return render(request, "migration.html", {
        **search_context,
        "page_data": {
            "dataUrl": reverse("birds:migration_moving"),
            "thisWeek": this_week,
            "week": week or this_week,
            "year": today.year,
            "group": group if group in GROUP_NAMES else "",
            "groups": GROUPS,
            "nouns": GROUP_NOUNS,
            "where": where if where in FLYWAY_REGIONS else "",
            "regions": FLYWAY_REGIONS,
            "shown": BIRDS_SHOWN,
        },
    })


@limited
@gzip_page
@cache_control(max_age=3600)
def migration_moving_view(request):
    """JSON for the Migration page: every bird whose reports move far in
    spring or fall, the most commonly reported first, with the weeks each of
    its paths covers (the paths its own map draws, less any against the
    season: those mostly show where birders look, not birds moving)."""
    paths = get_all_paths()
    if paths is None:
        return JsonResponse({"error": "The migration data isn't available here", "birds": []}, status=503)
    shares = get_national_shares()
    birds = []
    for bird in most_reported(shares):
        found = next((paths[name] for name in bird.dataset_names if paths.get(name)), [])
        found = [p for p in found if not p["against_season"]]
        if not found:
            continue
        birds.append({
            "name": bird.common_name,
            "group": bird.group,
            "url": reverse("birds:species_migration", args=[bird.scientific_name]),
            "page": reverse("birds:species_detail", args=[bird.scientific_name]),
            "paths": [
                {"flyway": p["flyway"], "season": p["season"], "direction": p["direction"],
                 "miles": p["miles"], "from": p["points"][0][2], "to": p["points"][-1][2]}
                for p in found
            ],
        })
    return JsonResponse({"birds": birds})


# ── Learn ────────────────────────────────────────────────────────────────────

def learn_index_view(request):
    return render(request, "learn/index.html", {"articles": learn.ARTICLES, **learn.facts_context(shown=5)})


# Recent stories from bird and birding sites (birds.services.news); the page
# shows a few at a time, in a random order. Browsers may keep them a while.
NEWS_SHOWN_MAX = 60


@cache_control(public=True, max_age=15 * 60)
def news_headlines_view(request):
    return JsonResponse({"headlines": get_headlines()[:NEWS_SHOWN_MAX]})


def learn_article_view(request, slug):
    article = learn.BY_SLUG.get(slug)
    if article is None:
        raise Http404("No such article")
    previous, following = learn.neighbours(slug)
    return render(request, f"learn/{slug}.html", {
        "article": article, "previous": previous, "next": following,
    })


# ── How to use LeBird ────────────────────────────────────────────────────────

def guide_view(request):
    """The guide page: what someone might want to do, each with a tour to show them."""
    return render(request, "guide.html", {
        "outing_url": guide.tour_url("outing", date.today()),
        "tasks": [(task, guide.tour_url(task.tour, date.today())) for task in guide.TASKS],
    })


@cache_control(public=True, max_age=365 * 24 * 3600, immutable=True)
def guide_tours_view(request):
    """The tours, for static/js/tour.js. Browsers keep them, as their address changes when they do."""
    return HttpResponse(guide.tours_json(), content_type="application/json")


# The quiz page's own place picker: its radii in miles, out to a region's, and its months
QUIZ_RADII = [5, 10, 20, 50, 100]


def _quiz_months(today: date) -> list[dict]:
    """The When choices of the quiz page's picker: this week, then the middle of
    each of the next eleven months, as {"date", "label"}."""
    months = [{"date": today.isoformat(), "label": "This week"}]
    year, month = today.year, today.month
    for _ in range(11):
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        day = date(year, month, 15)
        months.append({"date": day.isoformat(), "label": day.strftime("%B %Y")})
    return months


def _quiz_search(request) -> dict | None:
    """The quiz's search: as any search, but its radius may be one of the quiz's
    wider ones, to learn the birds of a whole region."""
    search = _search_from(request)
    if search:
        raw = request.GET.get("radius", "")
        if raw.isdigit() and int(raw) in QUIZ_RADII:
            search["radius"] = int(raw)
    return search


def _shoot_query(search: dict) -> str:
    """A quiz search's query for the planner's pages, whose radius goes to 20 miles."""
    return _search_query({**search, "radius": min(search["radius"], max(RADIUS_OPTIONS))})


# The two quizzes share a page (learn/quiz.html) and a way of choosing birds.
# Each one's page and its birds' JSON:
QUIZZES = {"sounds": ("birds:ear_training", "birds:ear_training_data"),
           "sight": ("birds:sight_quiz", "birds:sight_quiz_data")}


def _quiz_trip(request) -> Trip | None:
    """The trip a quiz is for (?trip=), or None without one. Only its owner's."""
    raw = request.GET.get("trip", "")
    if not raw:
        return None
    trip = None
    if request.user.is_authenticated and re.fullmatch(r"[0-9]{1,9}", raw):
        trip = request.user.trips.filter(pk=raw).first()
    if trip is None:
        raise Http404("No such trip")
    return trip


def _quiz_page(request, kind: str):
    """A quiz's page; its birds load from its JSON. A place can be picked here
    (from=learn), out to a region's 100 miles, or come from a search's results;
    or it's for the birds of a trip."""
    if request.GET.get("trip") and not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path())
    page, data = QUIZZES[kind]
    other = reverse(QUIZZES["sight" if kind == "sounds" else "sounds"][0])
    context = {"kind": kind, "page_url": reverse(page), "other_url": other}
    trip = _quiz_trip(request)
    search = None if trip else _quiz_search(request)
    today = date.today()
    if trip:
        query = f"trip={trip.pk}"
        context.update({"trip": trip, "about": f"your trip to {trip.short_name}", "back_url": trip.url,
                        "other_url": f"{other}?{query}"})
    else:
        context.update({"radii": QUIZ_RADII, "months": _quiz_months(today)})
    if search:
        query = _search_query(search)
        picked_here = request.GET.get("from") == "learn"
        context.update({
            "search": search,
            "about": search["display_name"],
            "picked_here": picked_here,
            "back_url": f"{reverse('birds:results')}?{_shoot_query(search)}",
            "other_url": f"{other}?{query}" + ("&from=learn" if picked_here else ""),
            "target_date_display": long_date(search["target_date"]),
            "this_week": abs((search["target_date"] - today).days) <= 3,
        })
    if trip or search:
        context["birds_url"] = f"{reverse(data)}?{query}"
    return render(request, "learn/quiz.html", context)


def ear_training_view(request):
    """Sound ID: name the bird from a recording."""
    return _quiz_page(request, "sounds")


def sight_quiz_view(request):
    """Sight ID: name the bird from a photo."""
    return _quiz_page(request, "sight")


# Longest a quiz waits for its birds' recordings, and how many it asks about at
# once; and longest a trip's quiz waits for its shoots' birds, and how many at once
QUIZ_TIMEOUT = 20
QUIZ_WORKERS = 6
QUIZ_TRIP_TIMEOUT = 30
QUIZ_TRIP_WORKERS = 3


def _quiz_cards(search: dict) -> list[dict]:
    """The cards of the birds at a search, best first, each with its page's address."""
    data = _score_species(search["lat"], search["lon"], round(search["radius"] * KM_PER_MILE), search["target_date"])
    query = _shoot_query(search)
    return [{**card, "page": f"{reverse('birds:species_detail', args=[card['scientific_name']])}?{query}"}
            for card in _ranked_cards(data)]


def _trip_quiz_cards(trip: Trip) -> list[dict]:
    """The cards of the birds at a trip's shoots, taken in turns from each, so every
    shoot has its likeliest birds in the quiz."""
    searches = [{"lat": s.lat, "lon": s.lon, "display_name": s.place_name, "radius": s.radius,
                 "target_date": s.days[len(s.days) // 2]} for s in trip.shoots.all()]
    found = run_all({i: (lambda search=search: _quiz_cards(search)) for i, search in enumerate(searches)},
                    timeout=QUIZ_TRIP_TIMEOUT, workers=QUIZ_TRIP_WORKERS)
    return learn.take_turns([learn.learnable(cards) for cards in found.values() if cards])


def _quiz_sounds(names: list[str]) -> dict[str, dict]:
    """What the sound quiz needs of each bird with recordings, by scientific name."""
    found = run_all({sci: (lambda sci=sci: get_sounds(sci)) for sci in names},
                    timeout=QUIZ_TIMEOUT, workers=QUIZ_WORKERS)
    return {sci: {"source": result["source"], "sounds": result["sounds"]}
            for sci, result in found.items() if result and result.get("sounds")}


def _quiz_photos(names: list[str]) -> dict[str, dict]:
    """What the photo quiz needs of each bird with photos LeBird may show."""
    taxa = inat_taxa()
    found = get_photo_lists([taxa[sci] for sci in names if sci in taxa])
    return {sci: {"photos": _photos_for_scripts(photos)} for sci in names if (photos := found.get(taxa.get(sci)))}


def _quiz_mix_ups(kind: str, cards: list[dict], names: list[str]) -> dict[str, list[dict]]:
    """The birds of the place that each of these is easily taken for, for its wrong
    answers: first those people really pick for it (quiz_scores), then, by sight,
    those nearest it in looks. [{"scientific_name", "common_name"}]."""
    here = {card["scientific_name"]: card["common_name"] for card in learn.learnable(cards)}
    picked = quiz_scores.taken_for(kind, names)
    found = {}
    for sci in names:
        others = [*picked.get(sci, []), *(look_alikes(sci) if kind == "sight" else ())]
        found[sci] = [{"scientific_name": other, "common_name": here[other]}
                      for other in dict.fromkeys(others) if other in here and other != sci][:learn.QUIZ_MIX_UPS]
    return found


# What each quiz asks about: (what finds it for each bird, what it's called there)
QUIZ_CLUES = {"sounds": (_quiz_sounds, "sounds"), "sight": (_quiz_photos, "photos")}


def _quiz_data(request, kind: str):
    """JSON: the birds of a search or a trip for a quiz, each with its recordings
    or photos, how hard each has been for others (quiz_scores.rate) and its pool
    (learn.quiz_pools): the likeliest best first, then others seen there, then
    those of the birds the person is still learning (?missed=, names separated by
    commas, those most in need first) that live there; and with the birds there
    it's easily taken for ("mix_ups"), for its wrong answers. The page builds the
    questions."""
    trip = _quiz_trip(request)
    search = None if trip else _quiz_search(request)
    if not trip and search is None:
        return JsonResponse({"error": "A place (lat, lon) is required"}, status=400)
    cards = _trip_quiz_cards(trip) if trip else _quiz_cards(search)
    missed = [name.strip() for name in request.GET.get("missed", "").split(",") if name.strip()]
    pools = learn.quiz_pools(cards, missed[:learn.QUIZ_MISSED])
    candidates = [(pool, card) for pool, cards in pools.items() for card in cards]
    look_up, clues = QUIZ_CLUES[kind]
    found = look_up([card["scientific_name"] for _, card in candidates])
    rated = quiz_scores.rate(kind, {sci: bird[clues] for sci, bird in found.items()})
    mix_ups = _quiz_mix_ups(kind, cards, list(found))
    birds, counts = [], dict.fromkeys(pools, 0)
    most = {"likely": learn.QUIZ_BIRDS, "seen": learn.QUIZ_SEEN, "missed": learn.QUIZ_MISSED}
    for pool, card in candidates:
        if card["scientific_name"] not in found or counts[pool] >= most[pool]:
            continue
        counts[pool] += 1
        birds.append({
            "pool": pool,
            "common_name": card["common_name"],
            "scientific_name": card["scientific_name"],
            "category": card["category"],
            "photo_url": card.get("photo_url") or "",
            "photo_credit": card.get("photo_credit") or "",
            "detail_url": card["page"],
            **found[card["scientific_name"]],
            clues: rated[card["scientific_name"]],
            "mix_ups": mix_ups[card["scientific_name"]],
        })
    return JsonResponse({
        "birds": birds,
        "choices": learn.QUIZ_CHOICES,
        "enough": counts["likely"] + counts["seen"] >= learn.QUIZ_CHOICES,
    })


@limited
def ear_training_data_view(request):
    """JSON: the sound quiz's birds, each with up to three recordings (_quiz_data)."""
    return _quiz_data(request, "sounds")


@limited
def sight_quiz_data_view(request):
    """JSON: the photo quiz's birds, each with up to four photos (_quiz_data)."""
    return _quiz_data(request, "sight")


@limited
@require_POST
def quiz_answer_view(request):
    """Adds an answer to a quiz question to the totals (quiz_scores), without noting whose.
    JSON in: kind, bird, page and key (the question's, as _quiz_data gave them), picked, and
    others, the wrong birds offered. Only for a question LeBird asked, about birds it knows."""
    try:
        sent = json.loads(request.body)
        kind, bird, page, its_key, picked = (str(sent[name]) for name in ("kind", "bird", "page", "key", "picked"))
        others = [str(name) for name in sent["others"]]
    except (ValueError, KeyError, TypeError):
        return JsonResponse({"error": "Not an answer"}, status=400)
    known = by_scientific_name()
    if not page or not quiz_scores.is_ours(kind, bird, page, its_key) or picked not in (bird, *others) \
            or len(set(others) - {bird}) != len(others) or len(others) >= learn.QUIZ_CHOICES:
        return JsonResponse({"error": "Not one of LeBird's questions"}, status=400)
    if len(page) <= 200 and bird in known:
        quiz_scores.record(kind, bird, page, picked, [name for name in others if name in known])
    return HttpResponse(status=204)


SOUND_TYPES = {".m4a": "audio/mp4", ".webp": "image/webp"}


def _byte_range(header: str, size: int):
    """(first, last) bytes asked for by a Range header such as "bytes=0-1" or "bytes=500-";
    None when there's no single range to answer; "unsatisfiable" past the end."""
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", header.strip())
    if not match or match.groups() == ("", ""):
        return None
    first, last = match.groups()
    if first == "":   # the last N bytes
        first, last = max(0, size - int(last)), size - 1
    else:
        first, last = int(first), min(int(last), size - 1) if last else size - 1
    if first >= size or first > last:
        return "unsatisfiable"
    return first, last


@require_safe
def sound_file_view(request, name):
    """One of LeBird's own recordings (.m4a) or its spectrogram (.webp), by its name in
    sounds.json; nothing else in the folder. Kept for good: a recording's name never changes.
    Answers range requests, which Safari needs before it will play audio."""
    path = library_file(name)
    content_type = SOUND_TYPES.get(Path(name).suffix)
    if path is None or content_type is None or not path.is_file():
        raise Http404("No such recording")
    size = path.stat().st_size
    wanted = _byte_range(request.headers.get("Range", ""), size)
    if wanted == "unsatisfiable":
        response = HttpResponse(status=416)
        response["Content-Range"] = f"bytes */{size}"
    elif wanted:
        first, last = wanted
        with open(path, "rb") as f:
            f.seek(first)
            response = HttpResponse(f.read(last - first + 1), status=206, content_type=content_type)
        response["Content-Range"] = f"bytes {first}-{last}/{size}"
    else:
        response = FileResponse(open(path, "rb"), content_type=content_type)
    response["Accept-Ranges"] = "bytes"
    response["Cache-Control"] = "public, max-age=31536000, immutable"
    return response


# ── Map page ─────────────────────────────────────────────────────────────────

def map_view(request):
    """The hotspot map. From a trip's Add a shoot (?trip=, lat, lon, place and
    date), it opens at the trip's last place with the trip's shoots pinned, and
    each hotspot offers to become the trip's next shoot."""
    return render(request, "map.html", {"adding_to": _adding_to(request), "hotspot_types": type_choices()})


def _adding_to(request) -> dict | None:
    """The trip a shoot is being added to, for the map: its name, the shoot's
    day, where to start and its shoots. None for anyone else's, or no trip."""
    if not request.user.is_authenticated or not request.GET.get("trip", "").isdigit():
        return None
    trip = request.user.trips.filter(pk=request.GET["trip"]).first()
    if trip is None:
        return None
    shoots = list(trip.shoots.all())
    try:
        day = date.fromisoformat(request.GET.get("date", ""))
    except ValueError:
        day = trip.last_day
    place = _place_from(request)
    start = shoots[-1]
    return {
        "id": trip.pk,
        "name": trip.short_name,
        "url": trip.url,
        "date": day.isoformat(),
        "start": {"lat": place[0] if place else start.lat, "lon": place[1] if place else start.lon,
                  "name": (request.GET.get("place") or start.place_name)[:300]},
        "shoots": [{"name": s.short_name, "when": s.when, "lat": s.lat, "lon": s.lon} for s in shoots],
    }


# The widest circle the map offers is 40 miles
MAX_MAP_KM = 65
HOTSPOTS_CACHE_SECONDS = 60 * 60


def _map_km_from(request) -> int:
    """The map's radius in km, from 1 to MAX_MAP_KM. Raises ValueError for anything but a whole number."""
    return min(max(int(request.GET.get("dist", 25)), 1), MAX_MAP_KM)


def _month_from(request) -> int:
    """The month the map's slider is on, 1 to 12: this one unless it says. Raises ValueError for anything else."""
    month = int(request.GET.get("month", date.today().month))
    if not 1 <= month <= 12:
        raise ValueError(f"no month {month}")
    return month


@limited
@gzip_page
def hotspots_api_view(request):
    """eBird's hotspots around a place, for the map, as eBird describes them.

    Each also has "groups", for the map's species group menu: the species of
    each group its checklists reported in the four weeks around the middle of
    a month (get_group_counts). It's null for a hotspot with too few
    checklists then, and "has_groups" is false without the local eBird data.
    And "types", for the map's type chips: the kinds of place its name says it
    is (types_of), such as ["trail", "park"].

    Answers 502 with an error when eBird can't be reached, so the page can say so."""
    place = _place_from(request)
    try:
        km = _map_km_from(request)
        month = _month_from(request)
    except ValueError:
        place = None
    if place is None:
        return JsonResponse({"error": "invalid params"}, status=400)

    lat, lon = round(place[0], 3), round(place[1], 3)
    key = f"map-hotspots:{lat}:{lon}:{km}"
    spots = cache.get(key)
    if spots is None:
        try:
            spots = ask(EBIRD_HOTSPOT_URL, {"lat": lat, "lng": lon, "dist": km, "fmt": "json"}, ebird_key()).json()
        except (requests.RequestException, ValueError) as e:
            logger.warning("eBird hotspots lookup failed: %s", type(e).__name__)
            return JsonResponse({"error": "Couldn't reach eBird", "hotspots": []}, status=502)
        cache.set(key, spots, HOTSPOTS_CACHE_SECONDS)

    # Kept apart from the hotspots, so another month asks eBird nothing
    counts = cache.get(f"{key}:groups:{month}")
    if counts is None:
        counts = get_group_counts([h.get("locId") for h in spots], _group_by_dataset_name(),
                                  iso_week(date(date.today().year, month, 15)))
        if counts is not None:
            cache.set(f"{key}:groups:{month}", counts, HOTSPOTS_CACHE_SECONDS)
    return JsonResponse({
        "hotspots": [{**h, "groups": (counts or {}).get(h.get("locId")), "types": types_of(h.get("locName", ""))}
                     for h in spots],
        "has_groups": counts is not None,
        "month": month,
    })


def _group_by_dataset_name() -> dict[str, tuple[str, str]]:
    """{name in the local eBird data: (the bird's group, its scientific name)}."""
    return {name: (bird.group, bird.scientific_name) for bird in all_birds() for name in bird.dataset_names}


# The map's month-by-month lists: how long a month's answer is reused, and how
# long to wait before asking iNaturalist a second time when it fails (it
# turns away bursts of requests now and then)
SEASONAL_CACHE_SECONDS = 6 * 60 * 60
SEASONAL_RETRY_WAIT = 1.5


@limited
def seasonal_obs_view(request):
    """Return species counts for a specific month — used by the map date slider.

    When iNaturalist can't be reached this answers 502 with an error, so the
    page can offer to try again rather than show an empty month."""
    place = _place_from(request)
    try:
        dist = _map_km_from(request)
        month = _month_from(request)
    except ValueError:
        place = None
    if place is None:
        return JsonResponse({"error": "invalid params"}, status=400)
    lat, lon = place

    key = f"seasonal:{lat:.4f}:{lon:.4f}:{dist}:{month}:{date.today().isoformat()}"
    cached = cache.get(key)
    if cached is not None:
        return JsonResponse(cached)

    results = None
    for attempt in (1, 2):
        try:
            results = species_counts(lat, lon, dist, per_page=150, month=str(month))
            break
        except ServiceBusy:
            break   # asking again now is what it's being spared
        except Exception as e:
            logger.warning("iNaturalist month %s lookup failed (attempt %s): %s", month, attempt, e)
            if attempt == 1:
                time.sleep(SEASONAL_RETRY_WAIT)
    if results is None:
        return JsonResponse({"error": "Couldn't reach iNaturalist", "month": month, "species": []}, status=502)

    species = []
    for item in results:
        taxon = item.get("taxon") or {}
        common = taxon.get("preferred_common_name", taxon.get("name", ""))
        species.append({
            "name": common,
            "scientific_name": taxon.get("name", ""),
            "count": item.get("count", 0),
            "category": get_species_category(common, taxon.get("name", "")),
        })

    answer = {"month": month, "species": species}
    cache.set(key, answer, SEASONAL_CACHE_SECONDS)
    return JsonResponse(answer)
