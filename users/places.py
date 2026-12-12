"""Place history that follows a signed-in person between devices.

Each browser keeps its own list of past searches (birdlens_places in
localStorage). When someone is signed in, the browser sends its list and gets
back the account's list, which it keeps from then on. Sending the same list
twice changes nothing: counts and times only ever take the larger value, so
two devices that each searched a place three times show three, never six.
"""
from datetime import date, datetime, timezone

from django.db import IntegrityError, transaction

from core.geo import on_map

from .models import PlaceSearch

MAX_PLACES = 30      # as many as the browser keeps
ALWAYS_KEPT = 10     # the latest ten stay; past those, the most searched
MAX_INCOMING = 100   # entries read from one request
MAX_COUNT = 100_000
# The browser's own location: its coordinates go stale, and it's where the
# person is, so it stays on the device that found it
HERE = "My location"


def _when(ms) -> datetime | None:
    try:
        seconds = float(ms) / 1000
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _clean(entry) -> dict | None:
    """One browser entry, checked; None when it isn't a usable place."""
    if not isinstance(entry, dict):
        return None
    name = entry.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 300 or name == HERE:
        return None
    try:
        lat, lon = float(entry.get("lat")), float(entry.get("lon"))
    except (TypeError, ValueError):
        return None
    if not on_map(lat, lon):
        return None
    last = _when(entry.get("last"))
    if last is None or last.year < 2020:
        return None
    last = min(last, datetime.now(timezone.utc))
    try:
        count = max(1, min(int(entry.get("count") or 1), MAX_COUNT))
    except (TypeError, ValueError):
        count = 1
    radius = entry.get("radius")
    radius = radius if isinstance(radius, int) and 1 <= radius <= 100 else None
    visit = None
    if isinstance(entry.get("date"), str):
        try:
            visit = date.fromisoformat(entry["date"])
        except ValueError:
            pass
    return {"name": name, "lat": lat, "lon": lon, "last": last, "count": count,
            "radius": radius, "date": visit}


def as_browser_list(user) -> list[dict]:
    """The account's places, in the browser's format, latest first."""
    return [
        {
            "name": p.name, "lat": p.lat, "lon": p.lon, "count": p.count,
            "last": int(p.last_used.timestamp() * 1000),
            **({"radius": p.radius} if p.radius else {}),
            **({"date": p.date.isoformat()} if p.date else {}),
        }
        for p in user.place_searches.order_by("-last_used")
    ]


def _trim(user) -> None:
    places = list(user.place_searches.order_by("-last_used"))
    if len(places) <= MAX_PLACES:
        return
    keep = places[:ALWAYS_KEPT] + sorted(
        places[ALWAYS_KEPT:], key=lambda p: (p.count, p.last_used), reverse=True,
    )[:MAX_PLACES - ALWAYS_KEPT]
    user.place_searches.exclude(pk__in=[p.pk for p in keep]).delete()


def _merge_once(user, entries: list[dict]) -> None:
    with transaction.atomic():
        existing = {p.name: p for p in user.place_searches.filter(name__in=[e["name"] for e in entries])}
        for e in entries:
            row = existing.get(e["name"])
            if row is None:
                existing[e["name"]] = PlaceSearch.objects.create(
                    user=user, name=e["name"], lat=e["lat"], lon=e["lon"], radius=e["radius"],
                    date=e["date"], count=e["count"], last_used=e["last"],
                )
                continue
            changed = False
            if e["count"] > row.count:
                row.count, changed = e["count"], True
            if e["last"] > row.last_used:
                # The newer search says where the place is and what was planned
                row.last_used, row.lat, row.lon = e["last"], e["lat"], e["lon"]
                row.radius = e["radius"] or row.radius
                row.date = e["date"] or row.date
                changed = True
            if changed:
                row.save()
        _trim(user)


def merge(user, incoming) -> list[dict]:
    """Add a browser's list to the account's and return the account's list."""
    entries: dict[str, dict] = {}
    for raw in (incoming if isinstance(incoming, list) else [])[:MAX_INCOMING]:
        e = _clean(raw)
        # A place searched before the history was cleared stays cleared
        if e is None or (user.places_cleared_at and e["last"] <= user.places_cleared_at):
            continue
        same = entries.get(e["name"])
        if same is None or e["last"] > same["last"]:
            entries[e["name"]] = e
    if entries:
        try:
            _merge_once(user, list(entries.values()))
        except IntegrityError:
            # Another tab added the same place at the same moment: merge with it
            _merge_once(user, list(entries.values()))
    return as_browser_list(user)
