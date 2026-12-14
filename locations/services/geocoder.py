"""Addresses, and any place the bundled list doesn't have, looked up with
OpenStreetMap's Nominatim.

Its policy (https://operations.osmfoundation.org/policies/nominatim/) bans
apps that ask as people type, so this is only for a place someone has
pressed Search for. The suggestions under the box come from places.suggest.
"""
import hashlib
from datetime import timedelta

import requests
from django.core.cache import cache
from django.utils import timezone

from core.lookups import DAY, get_json

from .places import named_exactly

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
KEPT = timedelta(days=90)   # an address nobody has searched for since then is forgotten (the privacy page says so)


def _normalize_query(query: str) -> str:
    return " ".join(query.lower().split())


def _answer(lat, lon, name, raw) -> dict:
    return {"lat": float(lat), "lon": float(lon), "display_name": name, "kind": raw.get("addresstype", "")}


def geocode_address(query: str) -> list[dict] | None:
    """Up to 5 US places for what was typed, the best first, each with lat,
    lon, display_name and kind ("city", "state"...). Empty when nothing
    matches, None when the place search can't be reached.

    "Duvall, WA" is answered from the bundled list. The best match of any
    other search is kept in GeocodeCache, and that nothing matched for a day.
    """
    from locations.models import GeocodeCache

    known = named_exactly(query)
    if known:
        return [known]

    normalized = _normalize_query(query)[:500]
    cached = GeocodeCache.objects.filter(query_normalized=normalized).first()
    if cached:
        cached.save()  # bumps last_used_at via auto_now
        return [_answer(cached.lat, cached.lon, cached.display_name, cached.raw_json or {})]
    no_match = "no-place:" + hashlib.sha256(normalized.encode()).hexdigest()
    if cache.get(no_match):
        return []

    try:
        data = get_json(NOMINATIM_URL, {
            "q": query,
            "format": "jsonv2",
            "addressdetails": 1,
            "limit": 5,
            "countrycodes": "us",
        })
    except requests.RequestException:
        return None
    if not data:
        cache.set(no_match, True, DAY)
        return []

    best = data[0]
    GeocodeCache.objects.update_or_create(
        query_normalized=normalized,
        defaults={
            "lat": float(best["lat"]),
            "lon": float(best["lon"]),
            "display_name": best.get("display_name", ""),
            "raw_json": best,
        },
    )
    GeocodeCache.objects.filter(last_used_at__lt=timezone.now() - KEPT).delete()
    return [_answer(item["lat"], item["lon"], item.get("display_name", ""), item) for item in data]
