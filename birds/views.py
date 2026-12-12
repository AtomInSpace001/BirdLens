import logging
import threading
import time
from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from urllib.parse import quote, urlencode

from django.conf import settings
from django.core.cache import cache
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.cache import patch_cache_control
from django.views.decorators.cache import cache_control
from django.views.decorators.gzip import gzip_page

import requests

from birds import learn
from birds.directory import (
    GROUP_NOUNS,
    GROUPS,
    GROUP_NAMES,
    SENSITIVE,
    all_birds,
    by_scientific_name,
    count_of,
    has_map,
    most_reported,
    national_share,
    search,
    share_text,
)
from birds.field_guide import (
    best_weeks_words,
    get_field_notes,
    season_chart,
    time_of_day_headline,
    time_of_day_reported,
    time_of_day_summary,
    time_of_day_where,
)
from birds.services.news import get_headlines
from birds.services.solar import get_sun_times
from birds.services.sounds import get_sounds
from birds.services.weather import (
    FORECAST_DAYS,
    get_light_suggestions,
    get_shoot_suggestions,
    get_weather,
)
from birds.services.wiki_sections import get_wiki_sections
from birds.utils import (
    WATERBIRD_PENALTY, apply_habitat_filter, get_photo_appeal, get_species_category, is_photogenic,
)
from locations.services.habitat import check_water_habitat
from locations.services.place_profile import get_place_profile
from sightings.services.best_places import MIN_APART_KM, get_best_places, places_available
from sightings.services.ebird import (
    MAX_NEARBY_DAYS,
    MAX_NEARBY_KM,
    compute_recent_score,
    fetch_recent_sightings,
    get_ebird_metadata,
    get_species_nearby,
)
from sightings.services.inaturalist import (
    INAT_SPECIES_COUNTS_URL,
    add_usable_photos,
    fetch_species_counts,
    compute_baseline_score,
    get_inat_metadata,
    get_taxon_profile,
    photo_page,
    photo_size,
    season_for_date,
)
from sightings.services.scorer import RECENT_WEIGHT, compute_expected_scores
from core.lookups import run_all
from users.lists import found_and_saved, state_for
from sightings.services.local_rates import (
    RENAMED,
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
from sightings.services.hotspot_rates import get_hotspot_rates
from sightings.services.park_checklists import count_at_places
from sightings.services.taxonomy import get_species_code, get_taxonomy
from sightings.services.time_of_day import get_time_of_day, season_of

logger = logging.getLogger(__name__)

RADIUS_OPTIONS = [2, 5, 10, 20]   # miles
DEFAULT_RADIUS = 5                 # miles
KM_PER_MILE = 1.60934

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


def _parse_radius(raw: str) -> int:
    try:
        r = int(raw)
    except (ValueError, TypeError):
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


def _parse_target_date(raw: str) -> date:
    try:
        return date.fromisoformat(raw)
    except (ValueError, TypeError):
        return date.today()


def _recency_weight(target_date: date) -> float:
    """How much today's sightings should count for a trip on target_date (0 to 1)."""
    days_away = abs((target_date - date.today()).days)
    if days_away <= RECENT_FULL_WEIGHT_DAYS:
        return 1.0
    if days_away >= RECENT_NO_WEIGHT_DAYS:
        return 0.0
    return (RECENT_NO_WEIGHT_DAYS - days_away) / (RECENT_NO_WEIGHT_DAYS - RECENT_FULL_WEIGHT_DAYS)


def _percent(rate: float) -> str:
    if 0 < rate < 0.01:
        return "under 1%"
    return f"{rate * 100:.0f}%"


def _local_share(rate: float, checklists: int) -> str:
    """How many local checklists reported a bird, e.g. "12% of 340 reported it"."""
    if not checklists:
        return ""
    share = _percent(rate) if rate > 0 else "None"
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


def _month_day(d: date) -> str:
    return f"{d.strftime('%B')} {d.day}"


# Shorter names for the score's parts, for the summary beside the score
SHORT_PART_LABELS = {
    "eBird checklists, past years": "Past eBird checklists",
    "iNaturalist records": "iNaturalist records",
    "Recent eBird sightings": "Recent sightings",
}


def _score_parts(scores: dict, card: dict, inat_info: dict, lat: float, lon: float,
                 radius_km: int, target_date: date) -> dict:
    """How a bird's score adds up, one row per source, for its page.

    Each counted row is value × weight; the rows add up to the score before
    any waterbird penalty. Rows for sources that don't count say why.
    """
    weights = scores["weights"]
    rows = []

    def add(label, detail, value=None, weight=0.0):
        rows.append({"label": label, "short": SHORT_PART_LABELS[label], "detail": detail,
                     "value": value, "weight": weight, "counted": weight > 0})

    local_ck = scores["local_checklists"]
    if local_ck:
        if weights["local"] > 0:
            add("eBird checklists, past years", _local_share(scores["local_rate"], local_ck),
                scores["local_rate"], weights["local"])
        else:
            add("eBird checklists, past years",
                f"Only {local_ck} checklists near here, too few to count")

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
            detail = f"Last seen {_long_date(seen)}" if seen else "Seen recently"
            if scores["recent_signal"] < scores["recent"]:
                detail += f", lowered from {scores['recent']:.2f} because it's unusual here"
        else:
            detail = "Not reported in the last two weeks"
        if weights["recent"] < RECENT_WEIGHT * 0.999:
            detail += ". Counts less for dates more than two weeks away"
        add("Recent eBird sightings", detail, scores["recent_signal"], weights["recent"])
    else:
        add("Recent eBird sightings", "Not counted for dates more than four weeks away")

    subtotal = _shown(scores["expected"])
    counted = [row for row in rows if row["counted"]]
    for row, cents in zip(counted, _parts_adding_up_to([r["value"] * r["weight"] for r in counted], subtotal)):
        row["adds"] = cents
    for row in rows:
        row["value"] = f"{row['value']:.2f}" if row["counted"] else ""
        row["weight"] = f"{row['weight'] * 100:.0f}%" if row["counted"] else "not counted"

    local_note = ""
    if local_ck:
        start, end = week_window(target_date)
        n = len(searched_cells(lat, lon, radius_km))
        where = ("the 12-mile grid square your search falls in" if n == 1
                 else f"the {n} grid squares your search touches (each 12 miles across)")
        local_note = (
            f"eBird checklists come from {where}, "
            f"{_month_day(start)} to {_month_day(end)} in each year from 2010 to 2025."
        )

    return {
        "rows": rows,
        "subtotal": subtotal,
        "penalty": WATERBIRD_PENALTY,
        "local_note": local_note,
    }


def _long_date(d: date) -> str:
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def _weather_note(target_date: date) -> str:
    """Explains why a day has no weather, when get_weather returned nothing."""
    days_out = (target_date - date.today()).days
    if days_out < 0:
        return "Weather isn't available for past dates."
    if days_out >= FORECAST_DAYS:
        opens = target_date - timedelta(days=FORECAST_DAYS - 1)
        return (f"The forecast for this day isn't out yet. Forecasts reach {FORECAST_DAYS - 1} days ahead, "
                f"so check back from {_long_date(opens)}.")
    return "Couldn't load the forecast right now. Reload the page to try again."


@dataclass
class _ScoredSpecies:
    """Every species near a place, scored for one date, plus what the cards show."""
    expected: dict      # scientific name -> scores from compute_expected_scores
    ebird_records: list
    ebird_meta: dict
    inat_meta: dict
    local_rates: dict   # scientific name -> {"rate", "checklists", "common_name"}
    has_water: bool
    uses_recent: bool
    local_checklists: int | None = None   # past years' checklists here; None without the data
    inat_records: int = 0                 # iNaturalist records within the radius, all time


# Below both, a place has too few records to rank birds with any confidence
THIN_CHECKLISTS = 50
THIN_INAT_RECORDS = 200


def _in_lower_48(lat: float, lon: float) -> bool:
    return 24.4 <= lat <= 49.5 and -125.0 <= lon <= -66.8


def _plural(n: int, word: str) -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def _data_note(lat: float, lon: float, data: _ScoredSpecies) -> str:
    """A warning for places where the ranking rests on little data, else ""."""
    if data.local_checklists is None:
        return ""  # no local data files at all; nothing to compare against
    if not _in_lower_48(lat, lon):
        return ("The eBird checklists LeBird uses for past years cover the lower 48 states only, "
                "so scores here come from iNaturalist and recent sightings. Compare birds within "
                "this search, not with scores for other places.")
    if data.local_checklists < THIN_CHECKLISTS and data.inat_records < THIN_INAT_RECORDS:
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
    stay off the list.
    """
    try:
        raw = get_local_rates(lat, lon, radius_km, target_date)
        if not raw:
            return {}
        taxonomy = get_taxonomy()
        rates = {}
        for common_name, local in raw.items():
            sci_name = taxonomy.get(common_name) or RENAMED.get(common_name)
            if sci_name and (local["rate"] > 0 or sci_name in expected_here):
                rates[sci_name] = {**local, "common_name": common_name}
        return rates
    except Exception:
        return {}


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
    cache_key = f"species-scores:{lat:.4f}:{lon:.4f}:{radius_km}:{target_date.isoformat()}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    recency_weight = _recency_weight(target_date)
    uses_recent = recency_weight > 0
    complete = True

    try:
        ebird_records = fetch_recent_sightings(lat, lon, radius_km) if uses_recent else []
    except Exception:
        ebird_records, complete = [], False

    try:
        inat_all, inat_season = fetch_species_counts(lat, lon, radius_km, target_date=target_date)
    except Exception:
        inat_all, inat_season, complete = [], [], False

    baseline = compute_baseline_score(inat_all, inat_season)
    recent = compute_recent_score(ebird_records)
    local_rates = _local_rates_by_scientific_name(
        lat, lon, radius_km, target_date, expected_here=set(baseline) | set(recent),
    )
    expected = compute_expected_scores(
        baseline,
        recent,
        local_rates or None,
        recency_weight=recency_weight,
    )
    inat_meta = get_inat_metadata(inat_all)
    has_photos = add_usable_photos(inat_meta)
    result = _ScoredSpecies(
        expected=expected,
        ebird_records=ebird_records,
        ebird_meta=get_ebird_metadata(ebird_records),
        inat_meta=inat_meta,
        local_rates=local_rates,
        has_water=check_water_habitat(lat, lon, radius_km),
        local_checklists=_local_checklists(lat, lon, radius_km, target_date),
        inat_records=sum(r.get("count", 0) for r in inat_all),
        uses_recent=uses_recent,
    )
    if complete:
        cache.set(cache_key, result, SCORES_CACHE_SECONDS if has_photos else NO_PHOTOS_CACHE_SECONDS)
    return result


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
    rarity = scores.get("rarity_event", False)
    card = {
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
        "habitat_filtered": False,
        "rarity_event": rarity,
        "category": get_species_category(common_name, sci_name),
        "photo_appeal": get_photo_appeal(common_name, inat_info.get("local_count", 0), rarity),
    }
    # Waterbirds rank lower when there's no water nearby
    return apply_habitat_filter([card], data.has_water)[0]


def home(request):
    return render(request, "home.html", learn.facts_context(shown=3))


def results_view(request):
    """Fast view: renders the page shell with weather/sun data only.
    Bird data is fetched separately by the browser via birds_data_view."""
    lat_str = request.GET.get("lat", "")
    lon_str = request.GET.get("lon", "")
    display_name = request.GET.get("display_name", "")
    radius = _parse_radius(request.GET.get("radius", ""))
    target_date = _parse_target_date(request.GET.get("target_date", ""))

    if not lat_str or not lon_str:
        return render(request, "results.html", {"error": "Missing lat/lon parameters"})
    try:
        lat = float(lat_str)
        lon = float(lon_str)
    except ValueError:
        return render(request, "results.html", {"error": "Invalid lat/lon"})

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

    filter_categories = [
        ("all", "All"), ("raptor", "Raptors"), ("waterbird", "Waterbirds"),
        ("warbler", "Warblers"), ("songbird", "Songbirds"),
        ("shorebird", "Shorebirds"), ("hummingbird", "Hummingbirds"), ("other", "Other"),
    ]

    _mins = sun_times.get("_mins", {})
    context = {
        "lat": lat,
        "lon": lon,
        "display_name": display_name,
        # Signed in: whether this search is already one of their trips
        "trip_saved": request.user.is_authenticated and request.user.trips.filter(
            lat=lat, lon=lon, radius=radius, date=target_date).exists(),
        "radius": radius,
        "radius_options": RADIUS_OPTIONS,
        "target_date": target_date.isoformat(),
        "target_date_display": _long_date(target_date),
        "season": season_for_date(target_date),
        "sun_times": sun_times,
        "weather": weather,
        "weather_note": "" if weather.get("photo_quality") else _weather_note(target_date),
        "shoot_suggestions": shoot_suggestions,
        "filter_categories": filter_categories,
        "ear_training_url": reverse("birds:ear_training") + "?" + urlencode({
            "lat": lat, "lon": lon, "display_name": display_name,
            "radius": radius, "target_date": target_date.isoformat(),
        }),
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


def birds_data_view(request):
    """JSON endpoint: does the expensive eBird + iNat computation.
    Called by the results page JS after the shell has rendered."""
    lat_str = request.GET.get("lat", "")
    lon_str = request.GET.get("lon", "")
    display_name = request.GET.get("display_name", "")
    radius = _parse_radius(request.GET.get("radius", ""))
    target_date = _parse_target_date(request.GET.get("target_date", ""))

    if not lat_str or not lon_str:
        return JsonResponse({"error": "Missing lat/lon"}, status=400)
    try:
        lat = float(lat_str)
        lon = float(lon_str)
    except ValueError:
        return JsonResponse({"error": "Invalid lat/lon"}, status=400)

    radius_km = round(radius * KM_PER_MILE)
    data = _score_species(lat, lon, radius_km, target_date)
    species_cards = sorted(
        (_species_card(sci_name, data) for sci_name in data.expected),
        key=lambda c: c["expected_score"],
        reverse=True,
    )

    rare_visitors = [c for c in species_cards if c["rarity_event"] and c["has_recent"]]
    base_qs = "?" + urlencode({
        "lat": lat, "lon": lon, "display_name": display_name,
        "radius": radius, "target_date": target_date.isoformat(),
    })

    def _fmt_date(d):
        if not d:
            return ""
        if isinstance(d, str):
            try:
                d = date.fromisoformat(d[:10])
            except ValueError:
                return d
        return f"{d.strftime('%B')} {d.day}, {d.year}"

    def _card(c):
        return {
            "common_name":      c["common_name"],
            "scientific_name":  c["scientific_name"],
            "photo_url":        c.get("photo_url") or "",
            "photo_credit":     c["photo_credit"],
            "expected_score":   c["expected_score"],
            "last_seen_date":   _fmt_date(c["last_seen_date"]),
            "confidence":       c["confidence"],
            "has_historical":   c["has_historical"],
            "has_recent":       c["has_recent"],
            "rarity_event":     c.get("rarity_event", False),
            "habitat_filtered": c.get("habitat_filtered", False),
            "category":         c["category"],
            "photo_appeal":     c["photo_appeal"],
            "detail_url":       reverse("birds:species_detail", args=[c["scientific_name"]]) + base_qs,
        }

    def _rare(c):
        return {
            "common_name":    c["common_name"],
            "scientific_name": c["scientific_name"],
            "photo_url":      c.get("photo_url") or "",
            "last_seen_date": _fmt_date(c["last_seen_date"]),
            "detail_url":     reverse("birds:species_detail", args=[c["scientific_name"]]) + base_qs,
        }

    return JsonResponse({
        "cards":         [_card(c) for c in species_cards],
        "total_species": len(species_cards),
        "rare_visitors": [_rare(c) for c in rare_visitors[:5]],
        "has_water":     data.has_water,
        # False for trips far from today: ranks then come from past years only
        "uses_recent_sightings": data.uses_recent,
        # Warns when the ranking rests on little data, or the place is outside the lower 48
        "data_note": _data_note(lat, lon, data),
    })


def place_profile_view(request):
    """JSON endpoint for the results page's "About this place" section:
    land cover, terrain, region, parks and a short overview. Loaded on its
    own so the bird list never waits for it."""
    try:
        lat = float(request.GET.get("lat", ""))
        lon = float(request.GET.get("lon", ""))
    except ValueError:
        return JsonResponse({"error": "Missing or invalid lat/lon"}, status=400)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return JsonResponse({"error": "Invalid lat/lon"}, status=400)
    radius = _parse_radius(request.GET.get("radius", ""))
    target_date = _parse_target_date(request.GET.get("target_date", ""))
    profile = get_place_profile(lat, lon, round(radius * KM_PER_MILE), target_date)
    return JsonResponse({"radius_miles": radius, **profile})


def species_detail_view(request, scientific_name):
    lat_str = request.GET.get("lat", "")
    lon_str = request.GET.get("lon", "")
    display_name = request.GET.get("display_name", "")
    radius = _parse_radius(request.GET.get("radius", ""))
    target_date = _parse_target_date(request.GET.get("target_date", ""))

    try:
        lat = float(lat_str)
        lon = float(lon_str)
    except (ValueError, TypeError):
        lat = lon = None

    context = {
        "scientific_name": scientific_name,
        "lat": lat,
        "lon": lon,
        "display_name": display_name,
        "radius": radius,
        "target_date": target_date.isoformat(),
        "target_date_display": _long_date(target_date),
        "season": season_for_date(target_date),
    }

    context["uses_recent_sightings"] = _recency_weight(target_date) > 0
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
            "taxon_id": inat_info.get("taxon_id"),
            "wikipedia_url": inat_info.get("wikipedia_url", ""),
            "score_parts": _score_parts(scores, card, inat_info, lat, lon, radius_km, target_date) if scores else None,
            "ebird_sightings": [r for r in data.ebird_records if r.get("sciName") == scientific_name],
        })
        if not inat_info:
            # Not among this place's birds (a place picked on its own page, say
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
    return render(request, "species_detail.html", context)


def _general_profile(scientific_name: str) -> dict:
    """The bird's eBird name (as BirdLens uses everywhere) and iNaturalist's
    photo and links, for a page that doesn't come from a place's list."""
    profile = get_taxon_profile(scientific_name) or {}
    ebird_names = [common for common, sci in get_taxonomy().items() if sci == scientific_name]
    return {
        "common_name": min(ebird_names, key=len, default="") or profile.get("common_name", ""),
        "photo_url": profile.get("photo_url") or "",
        "photo_credit": profile.get("photo_credit", ""),
        "taxon_id": profile.get("taxon_id"),
        "wikipedia_url": profile.get("wikipedia_url", ""),
    }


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


def _season(local_year, target_date):
    weeks = local_year()
    return season_chart(weeks, target_date) if weeks else None


def _national_season(national_year, target_date):
    weeks = national_year()
    return season_chart(weeks, target_date, where="range") if weeks else None


# A trip week where the bird is reported on less than this share of its peak
# rate falls outside its season: a few strays aren't a time of day to plan by
OFF_SEASON_SHARE = 0.2


def _time_of_day(lat, lon, names, year, target_date):
    """The bird's parts of the day in the trip's season, or, when it isn't
    around then (a summer bird asked about in winter), in the season of its
    peak week here or across its range, marked best_season.

    year: the bird's 52 weeks here, or across its range without a place."""
    tod = get_time_of_day(lat, lon, names, target_date)
    weeks = year()
    chart = season_chart(weeks, target_date, where="here" if lat is not None else "range") if weeks else None
    if chart and chart["peak_week"]:
        trip = chart["weeks"][chart["trip_week"] - 1]
        off_season = not trip["thin"] and (trip["rate"] or 0) < OFF_SEASON_SHARE * chart["peak"]
        peak_day = date.fromisocalendar(target_date.year, chart["peak_week"], 4)
        if (off_season or not time_of_day_reported(tod)) and season_of(peak_day) != season_of(target_date):
            other = get_time_of_day(lat, lon, names, peak_day)
            if time_of_day_reported(other):
                tod = {**other, "best_season": True}
    if tod is None:
        return None
    return {**tod, "best_season": tod.get("best_season", False), "summary": time_of_day_summary(tod),
            "headline": time_of_day_headline(tod), "where": time_of_day_where(tod)}


def _squares(lat, lon, names, local_year, target_date, extent_km):
    """The squares within extent_km (50, or a wide area's) in the bird's best
    weeks here, or the trip's weeks when it has none."""
    weeks = local_year()
    chart = season_chart(weeks, target_date) if weeks else None
    best = bool(chart and chart["peak_week"])
    wk = chart["peak_week"] if best else min(target_date.isocalendar()[1], 52)
    squares = get_local_squares(lat, lon, names, wk, extent_km=extent_km)
    if not squares:
        return None
    # The weeks pool every year from 2010 to 2025, so they're named without one
    start = date.fromisocalendar(target_date.year, wk, 1)
    first, last = start - timedelta(weeks=2), start + timedelta(weeks=2, days=-1)
    return {"week": wk, "best_weeks": best, "from": f"{first.strftime('%B')} {first.day}",
            "to": f"{last.strftime('%B')} {last.day}", "km": extent_km, "squares": squares}


def _hotspots(lat, lon, scientific_name, names, target_date):
    """eBird's public hotspots where the bird was reported lately, the likeliest
    first: the share of each one's checklists that reported it in the four weeks
    around the trip, 2010 to 2025 ("rate"). Hotspots without one (too few
    checklists then, or not in the hotspot data) follow, the busiest first
    ("checklists" from the checklist file). Without either file, nearest first."""
    code = get_species_code(scientific_name)
    spots = get_species_nearby(code, lat, lon) if code else None
    if not spots:
        return spots
    try:
        rates = get_hotspot_rates(names, min(target_date.isocalendar()[1], 52)) or {}
    except Exception:
        rates = {}
    rated = {loc: r for loc, r in rates.items() if r["checklists"] >= MIN_HOTSPOT_CHECKLISTS}
    others = [i for i, h in enumerate(spots) if h["loc_id"] not in rated]
    try:
        counts = count_at_places([(spots[i]["lat"], spots[i]["lon"]) for i in others], target_date) if others else []
    except Exception:
        counts = None
    if not rated and counts is None:
        return spots
    counted = dict(zip(others, counts or []))
    out = []   # new dicts: eBird's answer is cached and stays as it was
    for i, h in enumerate(spots):
        r = rated.get(h["loc_id"])
        if r:
            out.append({**h, "checklists": r["checklists"], "rate": round(r["detections"] / r["checklists"], 4)})
        else:
            # A hotspot in the data has its own count; the checklist file's is for its point
            own = rates.get(h["loc_id"], {}).get("checklists")
            out.append({**h, "checklists": own if own is not None else counted.get(i), "rate": None})
    return sorted(out, key=lambda h: (h["rate"] is None, -(h["rate"] or 0), -(h["checklists"] or 0), h["distance_km"]))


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


def species_guide_view(request, scientific_name):
    """JSON for the species page's field guide, loaded after the page:
    the bird's year at the searched place, or across its lower-48 range
    without one (national_season); its best time of day; recordings; and
    Wikipedia passages. Each part is null when it can't be had, without
    holding up the others."""
    common_name = request.GET.get("common_name", "")[:100]
    radius = _parse_radius(request.GET.get("radius", ""))
    target_date = _parse_target_date(request.GET.get("target_date", ""))
    try:
        lat = float(request.GET.get("lat", ""))
        lon = float(request.GET.get("lon", ""))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            lat = lon = None
    except ValueError:
        lat = lon = None

    jobs = {
        "sounds": lambda: get_sounds(scientific_name),
        "wiki": lambda: get_wiki_sections(common_name, scientific_name),
    }
    wide_miles = _wide_miles(request, lat, lon)
    radius_km = round((wide_miles or radius) * KM_PER_MILE)
    names = _dataset_names(scientific_name, common_name)
    local_year = _Shared(lambda: get_local_year(lat, lon, radius_km, names))
    national_year = _Shared(lambda: get_national_season(names))
    sensitive = _is_sensitive(names)
    if lat is not None:
        jobs["season"] = lambda: _season(local_year, target_date)
        if not sensitive:
            jobs["squares"] = lambda: _squares(lat, lon, names, local_year, target_date,
                                               max(MAX_NEARBY_KM, radius_km))
            jobs["hotspots"] = lambda: _hotspots(lat, lon, scientific_name, names, target_date)
    else:
        jobs["national_season"] = lambda: _national_season(national_year, target_date)
        if not sensitive and places_available(names):
            jobs["best_places"] = lambda: _best_places(names, date.today())
    jobs["time_of_day"] = lambda: _time_of_day(lat, lon, names, local_year if lat is not None else national_year,
                                               target_date)
    guide = run_all(jobs, timeout=GUIDE_TIMEOUT)
    for key in ("season", "national_season", "time_of_day", "best_places"):
        guide.setdefault(key, None)
    # Where nearby, for a place: eBird hides sensitive birds, and so does BirdLens
    guide["spots"] = None
    if lat is not None:
        guide["spots"] = {"sensitive": sensitive, "squares": guide.pop("squares", None),
                          "hotspots": guide.pop("hotspots", None), "days": MAX_NEARBY_DAYS}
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


def _this_week() -> int:
    return min(date.today().isocalendar().week, 52)


def species_migration_view(request, scientific_name):
    """A bird's year across the lower 48: where it's reported week by week,
    and which way those reports move in spring and fall. The data loads from
    species_migration_data_view. A search in the query string is pinned on
    the map and the week slider starts at its date; a week (from the
    Migration page) starts it there instead, with the way back to that week."""
    search = _search_from(request)
    week = _parse_week(request.GET.get("week"))
    ebird_names = [common for common, sci in get_taxonomy().items() if sci == scientific_name]
    common_name = min(ebird_names, key=len, default="")
    species_url = reverse("birds:species_detail", args=[scientific_name])
    if search:
        start, start_from = min(search["target_date"].isocalendar().week, 52), "trip"
        back_url, back_text = f"{species_url}?{_search_query(search)}", f"Back to {common_name or scientific_name}"
    elif week:
        start, start_from = week, "picked"
        back_url, back_text = f"{reverse('birds:migration')}?week={week}", "Back to Migration"
    else:
        start, start_from = _this_week(), "today"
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
        },
    })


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
    for someone signed in, whether they've found it or want to see it."""
    found, saved = found_and_saved(user) if user is not None else (set(), set())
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
    return render(request, "migration.html", {
        **search_context,
        "page_data": {
            "dataUrl": reverse("birds:migration_moving"),
            "thisWeek": _this_week(),
            "week": week or _this_week(),
            "year": date.today().year,
            "group": group if group in GROUP_NAMES else "",
            "groups": GROUPS,
            "nouns": GROUP_NOUNS,
            "where": where if where in FLYWAY_REGIONS else "",
            "regions": FLYWAY_REGIONS,
            "shown": BIRDS_SHOWN,
        },
    })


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


def _search_from(request) -> dict | None:
    """The place, radius and date of a search in the query string, or None
    when there's no usable place."""
    try:
        lat = float(request.GET.get("lat", ""))
        lon = float(request.GET.get("lon", ""))
    except ValueError:
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return {
        "lat": lat,
        "lon": lon,
        "display_name": request.GET.get("display_name", "")[:200] or "this place",
        "radius": _parse_radius(request.GET.get("radius", "")),
        "target_date": _parse_target_date(request.GET.get("target_date", "")),
    }


def _search_query(search: dict) -> str:
    return urlencode({**search, "target_date": search["target_date"].isoformat()})


def ear_training_view(request):
    """Ear-training quiz page; its birds load from ear_training_data_view."""
    search = _search_from(request)
    context = {"search": search}
    if search:
        query = _search_query(search)
        context.update({
            "query": query,
            "results_url": f"{reverse('birds:results')}?{query}",
            "target_date_display": _long_date(search["target_date"]),
        })
    return render(request, "learn/sounds.html", context)


# Longest the quiz waits for recordings, and how many birds it asks about at once
QUIZ_TIMEOUT = 20
QUIZ_WORKERS = 6


def ear_training_data_view(request):
    """JSON: the likeliest birds at a search that have recordings, best first,
    each with up to three recordings. The page builds the questions."""
    search = _search_from(request)
    if search is None:
        return JsonResponse({"error": "A place (lat, lon) is required"}, status=400)
    radius_km = round(search["radius"] * KM_PER_MILE)
    data = _score_species(search["lat"], search["lon"], radius_km, search["target_date"])
    cards = sorted(
        (_species_card(sci_name, data) for sci_name in data.expected),
        key=lambda c: c["expected_score"],
        reverse=True,
    )
    candidates = learn.quiz_candidates(cards)
    found = run_all(
        {c["scientific_name"]: (lambda sci=c["scientific_name"]: get_sounds(sci)) for c in candidates},
        timeout=QUIZ_TIMEOUT,
        workers=QUIZ_WORKERS,
    )
    query = _search_query(search)
    birds = []
    for card in candidates:
        result = found.get(card["scientific_name"])
        if not result or not result.get("sounds"):
            continue
        birds.append({
            "common_name": card["common_name"],
            "scientific_name": card["scientific_name"],
            "category": card["category"],
            "photo_url": card.get("photo_url") or "",
            "detail_url": f"{reverse('birds:species_detail', args=[card['scientific_name']])}?{query}",
            "source": result["source"],
            "sounds": result["sounds"],
        })
        if len(birds) == learn.QUIZ_BIRDS:
            break
    return JsonResponse({
        "birds": birds,
        "choices": learn.QUIZ_CHOICES,
        "enough": len(birds) >= learn.QUIZ_CHOICES,
    })


# ── Map page ─────────────────────────────────────────────────────────────────

def map_view(request):
    return render(request, "map.html")


def hotspots_api_view(request):
    """Proxy eBird hotspot geo endpoint — keeps API key server-side."""
    lat = request.GET.get("lat")
    lon = request.GET.get("lon")
    dist = request.GET.get("dist", "25")

    if not lat or not lon:
        return JsonResponse({"error": "lat/lon required"}, status=400)

    try:
        resp = requests.get(
            EBIRD_HOTSPOT_URL,
            headers={"X-eBirdApiToken": settings.EBIRD_API_KEY},
            params={"lat": lat, "lng": lon, "dist": dist, "fmt": "json"},
            timeout=10,
        )
        resp.raise_for_status()
        return JsonResponse({"hotspots": resp.json()})
    except Exception as e:
        return JsonResponse({"hotspots": [], "error": str(e)})


# The map's month-by-month lists: how long a month's answer is reused, and how
# long to wait before asking iNaturalist a second time when it fails (it
# turns away bursts of requests now and then)
SEASONAL_CACHE_SECONDS = 6 * 60 * 60
SEASONAL_RETRY_WAIT = 1.5


def seasonal_obs_view(request):
    """Return species counts for a specific month — used by the map date slider.

    When iNaturalist can't be reached this answers 502 with an error, so the
    page can offer to try again rather than show an empty month."""
    try:
        lat = float(request.GET.get("lat"))
        lon = float(request.GET.get("lon"))
        dist = int(request.GET.get("dist", 25))
        month = int(request.GET.get("month", date.today().month))
    except (TypeError, ValueError):
        return JsonResponse({"error": "invalid params"}, status=400)

    today = date.today()
    key = f"seasonal:{lat:.4f}:{lon:.4f}:{dist}:{month}:{today.isoformat()}"
    cached = cache.get(key)
    if cached is not None:
        return JsonResponse(cached)

    params = {
        "lat": lat,
        "lng": lon,
        "radius": dist,
        "d1": today.replace(year=today.year - 5).isoformat(),
        "d2": today.isoformat(),
        "quality_grade": "research",
        "per_page": 150,
        "iconic_taxa": "Aves",
        "month": str(month),
    }

    results = None
    for attempt in (1, 2):
        try:
            resp = requests.get(INAT_SPECIES_COUNTS_URL, params=params, timeout=20)
            resp.raise_for_status()
            results = resp.json().get("results", [])
            break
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
