import math
import re
from collections import defaultdict
from datetime import date

import requests
from django.conf import settings

EBIRD_URL = "https://api.ebird.org/v2/data/obs/geo/recent"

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
