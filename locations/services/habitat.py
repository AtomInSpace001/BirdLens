import time

import requests

OVERPASS_URL = "https://overpass-api.de/api/interpreter"

# Answers by (lat, lon, radius). The species list and each species page ask
# the same question for one search, and water doesn't move.
_cache: dict[tuple, bool] = {}

# Overpass is often overloaded. After a failed lookup, assume water (so
# nothing is penalized) for a while instead of waiting on it again.
FAILURE_BACKOFF_SECONDS = 10 * 60
_failed_at: dict[tuple, float] = {}


def check_water_habitat(lat: float, lon: float, radius_km: int) -> bool:
    """
    Query OpenStreetMap via Overpass API to detect water bodies within radius_km.
    Returns True if any water features exist (lakes, rivers, wetlands, canals).
    Returns True on error so we never over-filter on a failed lookup.
    """
    key = (round(lat, 4), round(lon, 4), radius_km)
    if key in _cache:
        return _cache[key]
    if key in _failed_at and time.monotonic() - _failed_at[key] < FAILURE_BACKOFF_SECONDS:
        return True

    radius_m = radius_km * 1000
    query = f"""
[out:json][timeout:10];
(
  way["natural"="water"](around:{radius_m},{lat},{lon});
  relation["natural"="water"](around:{radius_m},{lat},{lon});
  way["waterway"~"^(river|canal|stream|drain)$"](around:{radius_m},{lat},{lon});
  way["natural"="wetland"](around:{radius_m},{lat},{lon});
  relation["natural"="wetland"](around:{radius_m},{lat},{lon});
);
out count;
"""
    try:
        response = requests.post(
            OVERPASS_URL,
            data={"data": query},
            timeout=(4, 12),  # quick to give up connecting; Overpass has several addresses
        )
        response.raise_for_status()
        elements = response.json().get("elements", [])
        if elements:
            total = int(elements[0].get("tags", {}).get("total", "0"))
            _cache[key] = total > 0
            return _cache[key]
    except Exception:
        pass
    _failed_at[key] = time.monotonic()
    return True  # fail open: don't penalize waterbirds when the lookup fails
