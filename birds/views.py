from dataclasses import dataclass
from datetime import date, timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse

import requests

from birds.services.solar import get_sun_times
from birds.services.weather import (
    FORECAST_DAYS,
    get_light_suggestions,
    get_shoot_suggestions,
    get_weather,
)
from birds.utils import apply_habitat_filter, get_species_category, get_photo_appeal
from locations.services.habitat import check_water_habitat
from sightings.services.ebird import fetch_recent_sightings, compute_recent_score, get_ebird_metadata
from sightings.services.inaturalist import (
    INAT_SPECIES_COUNTS_URL,
    fetch_species_counts,
    compute_baseline_score,
    get_inat_metadata,
    season_for_date,
)
from sightings.services.scorer import compute_expected_scores
from sightings.services.local_rates import RENAMED, get_local_rates
from sightings.services.taxonomy import get_taxonomy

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


def _parse_radius(raw: str) -> int:
    try:
        r = int(raw)
    except (ValueError, TypeError):
        return DEFAULT_RADIUS
    return r if r in RADIUS_OPTIONS else DEFAULT_RADIUS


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
    result = _ScoredSpecies(
        expected=expected,
        ebird_records=ebird_records,
        ebird_meta=get_ebird_metadata(ebird_records),
        inat_meta=get_inat_metadata(inat_all),
        local_rates=local_rates,
        has_water=check_water_habitat(lat, lon, radius_km),
        uses_recent=uses_recent,
    )
    if complete:
        cache.set(cache_key, result, SCORES_CACHE_SECONDS)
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
        "expected_score": round(scores.get("expected", 0.0), 3),
        "confidence": scores.get("confidence", ""),
        "last_seen_date": ebird_info.get("last_seen_date"),
        # Past years: iNaturalist records or local eBird checklists (2013-2023)
        "has_historical": scores.get("baseline", 0) > 0 or scores.get("local_rate", 0) > 0,
        "has_recent": scores.get("recent", 0) > 0,
        "habitat_filtered": False,
        "rarity_event": rarity,
        "category": get_species_category(common_name),
        "photo_appeal": get_photo_appeal(common_name, inat_info.get("local_count", 0), rarity),
    }
    # Waterbirds rank lower when there's no water nearby
    return apply_habitat_filter([card], data.has_water)[0]


def home(request):
    return render(request, "home.html")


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
    })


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

    if lat is not None:
        radius_km = round(radius * KM_PER_MILE)
        data = _score_species(lat, lon, radius_km, target_date)
        card = _species_card(scientific_name, data)
        scores = data.expected.get(scientific_name, {})
        inat_info = data.inat_meta.get(scientific_name, {})
        local_checklists = scores.get("local_checklists", 0)

        context.update({
            **card,
            "taxon_id": inat_info.get("taxon_id"),
            "wikipedia_url": inat_info.get("wikipedia_url", ""),
            "baseline_score": round(scores.get("baseline", 0), 3),
            "recent_score": round(scores.get("recent", 0), 3),
            "local_share": _local_share(scores.get("local_rate", 0), local_checklists),
            "ebird_sightings": [r for r in data.ebird_records if r.get("sciName") == scientific_name],
        })

    return render(request, "species_detail.html", context)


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


def seasonal_obs_view(request):
    """Return species counts for a specific month — used by the map date slider."""
    try:
        lat = float(request.GET.get("lat"))
        lon = float(request.GET.get("lon"))
        dist = int(request.GET.get("dist", 25))
        month = int(request.GET.get("month", date.today().month))
    except (TypeError, ValueError):
        return JsonResponse({"error": "invalid params"}, status=400)

    today = date.today()
    five_years_ago = today.replace(year=today.year - 5)

    params = {
        "lat": lat,
        "lng": lon,
        "radius": dist,
        "d1": five_years_ago.isoformat(),
        "d2": today.isoformat(),
        "quality_grade": "research",
        "per_page": 150,
        "iconic_taxa": "Aves",
        "month": str(month),
    }

    try:
        resp = requests.get(INAT_SPECIES_COUNTS_URL, params=params, timeout=20)
        resp.raise_for_status()
        results = resp.json().get("results", [])
    except Exception as e:
        return JsonResponse({"error": str(e), "species": []})

    species = []
    for item in results:
        taxon = item.get("taxon") or {}
        common = taxon.get("preferred_common_name", taxon.get("name", ""))
        species.append({
            "name": common,
            "scientific_name": taxon.get("name", ""),
            "count": item.get("count", 0),
            "category": get_species_category(common),
        })

    return JsonResponse({"month": month, "species": species})
