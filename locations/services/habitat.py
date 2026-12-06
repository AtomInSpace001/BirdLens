import requests

OVERPASS_URL = "https://overpass-api.de/api/interpreter"


def check_water_habitat(lat: float, lon: float, radius_km: int) -> bool:
    """
    Query OpenStreetMap via Overpass API to detect water bodies within radius_km.
    Returns True if any water features exist (lakes, rivers, wetlands, canals).
    Returns True on error so we never over-filter on a failed lookup.
    """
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
            timeout=12,
        )
        response.raise_for_status()
        elements = response.json().get("elements", [])
        if elements:
            total = int(elements[0].get("tags", {}).get("total", "0"))
            return total > 0
    except Exception:
        pass
    return True  # fail open — don't filter if Overpass is unavailable
