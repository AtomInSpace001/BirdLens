import requests

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"

# Nominatim asks for an identifying User-Agent; the project page names
# BirdLens without putting anyone's email in the code.
HEADERS = {
    "User-Agent": "BirdLens/1.0 (+https://github.com/AtomInSpace001/BirdLens)"
}


def _normalize_query(query: str) -> str:
    return " ".join(query.lower().split())


def geocode_address(query: str) -> list[dict] | None:
    """
    Return up to 5 US location results from Nominatim.
    Each result: {"lat": float, "lon": float, "display_name": str, "raw": dict}
    Checks GeocodeCache first; writes back on cache miss.
    Returns None on network error or no results.
    """
    from locations.models import GeocodeCache

    normalized = _normalize_query(query)

    try:
        cached = GeocodeCache.objects.get(query_normalized=normalized)
        cached.save()  # bumps last_used_at via auto_now
        return [
            {
                "lat": cached.lat,
                "lon": cached.lon,
                "display_name": cached.display_name,
                "raw": cached.raw_json,
            }
        ]
    except GeocodeCache.DoesNotExist:
        pass

    params = {
        "q": query,
        "format": "jsonv2",
        "addressdetails": 1,
        "limit": 5,
        "countrycodes": "us",
    }

    try:
        response = requests.get(
            NOMINATIM_URL, params=params, headers=HEADERS, timeout=10
        )
        response.raise_for_status()
    except requests.RequestException:
        return None

    data = response.json()
    if not data:
        return None

    results = [
        {
            "lat": float(item["lat"]),
            "lon": float(item["lon"]),
            "display_name": item.get("display_name", ""),
            "raw": item,
        }
        for item in data
    ]

    best = results[0]
    GeocodeCache.objects.update_or_create(
        query_normalized=normalized,
        defaults={
            "lat": best["lat"],
            "lon": best["lon"],
            "display_name": best["display_name"],
            "raw_json": best["raw"],
        },
    )

    return results
