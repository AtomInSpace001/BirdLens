import math
import re
from datetime import date

from django.conf import settings

from core.lookups import ask

EBIRD_URL = "https://api.ebird.org/v2/data/obs/geo/recent"

# eBird uses bracket notation for subspecies groups returned by the API, e.g.
#   "Junco hyemalis [oreganus Group]"  →  "Junco hyemalis"
#   "Setophaga coronata [coronata Group]"  →  "Setophaga coronata"
# iNaturalist always uses the bare species name. Strip brackets so the two
# sources can be joined on a common key.
_BRACKET_RE = re.compile(r'\s*[\[\(][^\]\)]*[\]\)]')


def ebird_key() -> dict:
    """The header every request to eBird's API needs."""
    return {"X-eBirdApiToken": settings.EBIRD_API_KEY}


# The farthest eBird's recent sightings reach around a point; it refuses more
EBIRD_MAX_DIST_KM = 50


def fetch_recent_sightings(lat: float, lon: float, radius_km: int = 25) -> list[dict]:
    """
    Fetch up to 500 bird sightings within radius_km (at most EBIRD_MAX_DIST_KM),
    last 14 days. Higher maxResults gives a more representative checklist sample
    for frequency scoring. Raises requests.RequestException on failure.
    """
    params = {
        "lat": lat,
        "lng": lon,
        "maxResults": 500,
        "back": 14,
        "dist": min(radius_km, EBIRD_MAX_DIST_KM),
        "fmt": "json",
    }
    return ask(EBIRD_URL, params=params, headers=ebird_key(), timeout=15).json()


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
    return {
        sci_name: math.exp(-(today - info["last_seen_date"]).days / TAU)
        for sci_name, info in get_ebird_metadata(records).items()
    }


def get_ebird_metadata(records: list[dict]) -> dict[str, dict]:
    """
    Extract per-species metadata, keeping the most recent sighting date.
    Returns {scientific_name: {"common_name": str, "last_seen_date": date}}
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
            }

    return metadata


