import math
import re
from collections import defaultdict
from datetime import date

import requests
from django.conf import settings

from core.lookups import LookupCache

EBIRD_URL = "https://api.ebird.org/v2/data/obs/geo/recent"
# eBird's own limits for nearby sightings: 50 km and 30 days
MAX_NEARBY_KM = 50
MAX_NEARBY_DAYS = 30
# Hotspots asked for: every one near a city (Seattle has about 350 for a common
# bird), so ranking them by checklists can't miss the busiest
MAX_NEARBY_RESULTS = 1000
_species_nearby = LookupCache(ttl=3600)

# eBird uses bracket notation for subspecies groups returned by the API, e.g.
#   "Junco hyemalis [oreganus Group]"  →  "Junco hyemalis"
#   "Setophaga coronata [coronata Group]"  →  "Setophaga coronata"
# iNaturalist always uses the bare species name. Strip brackets so the two
# sources can be joined on a common key.
_BRACKET_RE = re.compile(r'\s*[\[\(][^\]\)]*[\]\)]')


def fetch_recent_sightings(lat: float, lon: float, radius_km: int = 25) -> list[dict]:
    """
    Fetch up to 500 bird sightings within radius_km, last 14 days.
    Higher maxResults gives a more representative checklist sample for frequency scoring.
    Raises requests.RequestException on failure.
    """
    headers = {"X-eBirdApiToken": settings.EBIRD_API_KEY}
    params = {
        "lat": lat,
        "lng": lon,
        "maxResults": 500,
        "back": 14,
        "dist": radius_km,
        "fmt": "json",
    }
    response = requests.get(EBIRD_URL, headers=headers, params=params, timeout=15)
    response.raise_for_status()
    return response.json()


def compute_recent_score(records: list[dict]) -> dict[str, float]:
    """
    Compute per-species frequency-weighted recency score from eBird records.

    Score = exp(-min_days_ago / TAU)

    Note: the eBird /obs/geo/recent endpoint returns one record per species
    (the most recent sighting), so checklist frequency cannot be computed from
    this response — every species appears in exactly 1 of N checklists, making
    frequency a constant that adds no ranking signal. Pure recency is used instead.

    TAU = 14 days: a sighting today → 1.0, 7 days ago → 0.61, 14 days ago → 0.37.

    Returns {scientific_name: score}.
    """
    TAU = 14.0
    today = date.today()

    # Group records by species
    species_records: dict[str, list[dict]] = defaultdict(list)
    for r in records:
        sci_name = _BRACKET_RE.sub("", r.get("sciName", "")).strip()
        if sci_name:
            species_records[sci_name].append(r)

    scores: dict[str, float] = {}
    for sci_name, recs in species_records.items():
        # Most-recent sighting decay
        min_days_ago = float("inf")
        for r in recs:
            obs_str = r.get("obsDt", "")[:10]
            try:
                obs_date = date.fromisoformat(obs_str)
                days = (today - obs_date).days
                if days < min_days_ago:
                    min_days_ago = days
            except ValueError:
                pass

        if min_days_ago == float("inf"):
            continue

        scores[sci_name] = math.exp(-min_days_ago / TAU)

    return scores


def get_ebird_metadata(records: list[dict]) -> dict[str, dict]:
    """
    Extract per-species metadata, keeping the most recent sighting date.
    Returns {scientific_name: {"common_name": str, "last_seen_date": date, "ebird_species_code": str}}
    """
    metadata: dict[str, dict] = {}

    for record in records:
        sci_name = _BRACKET_RE.sub("", record.get("sciName", "")).strip()
        if not sci_name:
            continue

        obs_date_str = record.get("obsDt", "")[:10]
        try:
            obs_date = date.fromisoformat(obs_date_str)
        except ValueError:
            continue

        existing = metadata.get(sci_name)
        if existing is None or obs_date > existing["last_seen_date"]:
            metadata[sci_name] = {
                "common_name": record.get("comName", ""),
                "last_seen_date": obs_date,
                "ebird_species_code": record.get("speciesCode", ""),
            }

    return metadata


def fetch_species_nearby(species_code: str, lat: float, lon: float,
                         radius_km: int = MAX_NEARBY_KM, days: int = MAX_NEARBY_DAYS) -> list[dict]:
    """Public eBird hotspots within radius_km where the species was reported
    in the last days, nearest first: [{"name", "loc_id", "lat", "lon",
    "distance_km", "last_seen" (YYYY-MM-DD), "count" (None when uncounted)}].

    Only hotspots: a private location (someone's yard) is never listed. eBird
    leaves out sensitive species altogether, so an empty list means "not
    shown", not "not there". Raises requests.RequestException on failure."""
    response = requests.get(
        f"{EBIRD_URL}/{species_code}",
        headers={"X-eBirdApiToken": settings.EBIRD_API_KEY},
        params={"lat": round(lat, 4), "lng": round(lon, 4), "dist": min(radius_km, MAX_NEARBY_KM),
                "back": min(days, MAX_NEARBY_DAYS), "hotspot": "true", "maxResults": MAX_NEARBY_RESULTS, "fmt": "json"},
        timeout=15,
    )
    response.raise_for_status()
    spots = {}
    for r in response.json():
        loc = r.get("locId")
        if not loc or r.get("locationPrivate") or r.get("lat") is None or r.get("lng") is None:
            continue
        seen = (r.get("obsDt") or "")[:10]
        if loc in spots and spots[loc]["last_seen"] >= seen:
            continue
        spots[loc] = {
            "name": r.get("locName") or "Unnamed hotspot",
            "loc_id": loc,
            "lat": r["lat"],
            "lon": r["lng"],
            "distance_km": round(_distance_km(lat, lon, r["lat"], r["lng"]), 1),
            "last_seen": seen,
            "count": r.get("howMany"),
        }
    return sorted(spots.values(), key=lambda s: (s["distance_km"], s["name"]))


def get_species_nearby(species_code: str, lat: float, lon: float) -> list[dict] | None:
    """fetch_species_nearby within eBird's 50 km, kept for an hour; None
    when eBird can't be reached."""
    key = (species_code, round(lat, 3), round(lon, 3))
    return _species_nearby.lookup(key, fetch_species_nearby, species_code, lat, lon)


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(a))
