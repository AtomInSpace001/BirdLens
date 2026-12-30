import math
import re
from datetime import date

from django.conf import settings

from core.lookups import ask

EBIRD_URL = "https://api.ebird.org/v2/data/obs/geo/recent"
EBIRD_NOTABLE_URL = f"{EBIRD_URL}/notable"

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


def fetch_notable_sightings(lat: float, lon: float, radius_km: int = 25) -> list[dict]:
    """
    eBird's notable reports within radius_km (at most EBIRD_MAX_DIST_KM) over
    the last 14 days: birds rare here at this time of year, or rare in that
    number, by eBird's own checks. Unlike fetch_recent_sightings it has a
    record for every report, and it includes reports eBird's reviewers
    haven't checked yet. Raises requests.RequestException on failure.
    """
    params = {
        "lat": lat,
        "lng": lon,
        "back": 14,
        "dist": min(radius_km, EBIRD_MAX_DIST_KM),
        "maxResults": 1000,
        "fmt": "json",
    }
    return ask(EBIRD_NOTABLE_URL, params=params, headers=ebird_key(), timeout=15).json()


def not_turned_down(records: list[dict]) -> list[dict]:
    """The notable reports eBird's reviewers haven't turned down: those they
    accepted (obsValid) and those still waiting for them (not obsReviewed)."""
    return [r for r in records if r.get("obsValid") or not r.get("obsReviewed")]


def get_notable(records: list[dict]) -> dict[str, dict]:
    """
    Each bird's latest notable report, leaving out those eBird's reviewers
    turned down: {scientific name: {"common_name", "day", "place", "count",
    "confirmed"}}. place is "" where eBird marks the place private, often
    someone's home; count is None for a report without a number.
    """
    latest: dict[str, tuple] = {}
    for record in not_turned_down(records):
        sci_name = _BRACKET_RE.sub("", record.get("sciName", "")).strip()
        stamp = record.get("obsDt", "")
        try:
            day = date.fromisoformat(stamp[:10])
        except ValueError:
            continue
        confirmed = bool(record.get("obsValid"))
        order = (stamp, confirmed)   # the latest; on a tie, one that's confirmed
        if not sci_name or (sci_name in latest and latest[sci_name][0] >= order):
            continue
        count = record.get("howMany")
        latest[sci_name] = (order, {
            "common_name": record.get("comName", ""),
            "day": day,
            "place": "" if record.get("locationPrivate") else " ".join(str(record.get("locName") or "").split()),
            "count": count if isinstance(count, int) and not isinstance(count, bool) and count > 0 else None,
            "confirmed": confirmed,
        })
    return {sci_name: info for sci_name, (_, info) in latest.items()}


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
        sci_name: math.exp(-max(0, (today - info["last_seen_date"]).days) / TAU)   # it may be tomorrow there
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


