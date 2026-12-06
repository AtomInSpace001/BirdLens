from datetime import date
from urllib.parse import urlencode

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse

import requests

from birds.services.solar import get_sun_times
from birds.services.weather import get_weather, get_shoot_suggestions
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
from sightings.services.local_rates import get_local_rates
from sightings.services.taxonomy import get_taxonomy

RADIUS_OPTIONS = [2, 5, 10, 20]   # miles
DEFAULT_RADIUS = 5                 # miles
KM_PER_MILE = 1.60934

EBIRD_HOTSPOT_URL = "https://api.ebird.org/v2/ref/hotspot/geo"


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
    shoot_suggestions = (
        get_shoot_suggestions(
            sun_times,
            weather.get("cloud_cover", 0),
            weather.get("weather_code", 0),
        )
        if weather.get("cloud_cover") is not None else []
    )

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
        "target_date_display": f"{target_date.strftime('%B')} {target_date.day}, {target_date.year}",
        "season": season_for_date(target_date),
        "sun_times": sun_times,
        "weather": weather,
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

    try:
        ebird_records = fetch_recent_sightings(lat, lon, radius_km)
    except Exception:
        ebird_records = []

    try:
        inat_all, inat_season = fetch_species_counts(lat, lon, radius_km, target_date=target_date)
    except Exception:
        inat_all, inat_season = [], []

    recent_scores = compute_recent_score(ebird_records)
    baseline_scores = compute_baseline_score(inat_all, inat_season)

    try:
        local_rates_raw = get_local_rates(lat, lon, radius_km, target_date)
        if local_rates_raw:
            taxonomy = get_taxonomy()
            local_rates = {
                taxonomy[cn]: v
                for cn, v in local_rates_raw.items()
                if cn in taxonomy
            }
        else:
            local_rates = {}
    except Exception:
        local_rates = {}

    expected = compute_expected_scores(baseline_scores, recent_scores, local_rates or None)

    ebird_meta = get_ebird_metadata(ebird_records)
    inat_meta = get_inat_metadata(inat_all)

    species_cards = []
    for sci_name, scores in expected.items():
        ebird_info = ebird_meta.get(sci_name, {})
        inat_info = inat_meta.get(sci_name, {})
        common_name = (
            ebird_info.get("common_name") or inat_info.get("common_name") or sci_name
        )
        local_count = inat_info.get("local_count", 0)
        species_cards.append({
            "scientific_name": sci_name,
            "common_name": common_name,
            "photo_url": inat_info.get("photo_url"),
            "expected_score": round(scores["expected"], 3),
            "confidence": scores["confidence"],
            "last_seen_date": ebird_info.get("last_seen_date"),
            "has_historical": scores["baseline"] > 0,
            "has_recent": scores["recent"] > 0,
            "habitat_filtered": False,
            "rarity_event": scores.get("rarity_event", False),
            "category": get_species_category(common_name),
            "photo_appeal": get_photo_appeal(common_name, local_count, scores.get("rarity_event", False)),
        })

    has_water = check_water_habitat(lat, lon, radius_km)
    species_cards = apply_habitat_filter(species_cards, has_water)
    species_cards.sort(key=lambda x: x["expected_score"], reverse=True)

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
        "has_water":     has_water,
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
        "target_date_display": f"{target_date.strftime('%B')} {target_date.day}, {target_date.year}",
        "season": season_for_date(target_date),
    }

    if lat is not None:
        radius_km = round(radius * KM_PER_MILE)
        try:
            ebird_records = fetch_recent_sightings(lat, lon, radius_km)
        except Exception:
            ebird_records = []

        try:
            inat_all, inat_season = fetch_species_counts(lat, lon, radius_km, target_date=target_date)
        except Exception:
            inat_all, inat_season = [], []

        recent_scores = compute_recent_score(ebird_records)
        baseline_scores = compute_baseline_score(inat_all, inat_season)
        expected = compute_expected_scores(baseline_scores, recent_scores)

        ebird_meta = get_ebird_metadata(ebird_records)
        inat_meta = get_inat_metadata(inat_all)

        scores = expected.get(scientific_name, {})
        ebird_info = ebird_meta.get(scientific_name, {})
        inat_info = inat_meta.get(scientific_name, {})
        common_name = ebird_info.get("common_name") or inat_info.get("common_name", scientific_name)

        context.update({
            "common_name": common_name,
            "photo_url": inat_info.get("photo_url"),
            "taxon_id": inat_info.get("taxon_id"),
            "wikipedia_url": inat_info.get("wikipedia_url", ""),
            "expected_score": round(scores.get("expected", 0), 3),
            "baseline_score": round(scores.get("baseline", 0), 3),
            "recent_score": round(scores.get("recent", 0), 3),
            "confidence": scores.get("confidence", ""),
            "last_seen_date": ebird_info.get("last_seen_date"),
            "has_historical": scores.get("baseline", 0) > 0,
            "has_recent": scores.get("recent", 0) > 0,
            "rarity_event": scores.get("rarity_event", False),
            "ebird_sightings": [r for r in ebird_records if r.get("sciName") == scientific_name],
            "category": get_species_category(common_name),
            "photo_appeal": get_photo_appeal(common_name, inat_info.get("local_count", 0)),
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
