import requests

from core.lookups import LookupCache

OVERPASS_URL = "https://overpass-api.de/api/interpreter"

# Answers by (lat, lon, radius). The species list and each species page ask
# the same question for one search, and water doesn't move. Overpass is often
# overloaded, so a failed lookup isn't tried again for a while.
_lookups = LookupCache()


def check_water_habitat(lat: float, lon: float, radius_km: int) -> bool:
    """
    Query OpenStreetMap via Overpass API to detect water bodies within radius_km.
    Returns True if any water features exist (lakes, rivers, wetlands, canals).
    Returns True on error so we never over-filter on a failed lookup.
    """
    key = (round(lat, 4), round(lon, 4), radius_km)
    found = _lookups.lookup(key, _has_water, lat, lon, radius_km)
    return True if found is None else found


def _has_water(lat: float, lon: float, radius_km: int) -> bool:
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
    response = requests.post(
        OVERPASS_URL,
        data={"data": query},
        timeout=(4, 12),  # quick to give up connecting; Overpass has several addresses
    )
    response.raise_for_status()
    elements = response.json().get("elements", [])
    if not elements:
        raise ValueError("no count in Overpass's answer")
    return int(elements[0].get("tags", {}).get("total", "0")) > 0
