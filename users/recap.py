"""A trip's recap: what the photos added to it show, for users/_trip_recap.html.

Each photo is kept as its bird, its day and its shoot (models.TripPhoto). The
recap groups them by day and shoot, counts each bird's photos, says which
birds were new for the person's list, and puts the shoots (and the spots, when
the person asked LeBird to keep them) on a map.
"""
from collections import Counter, defaultdict
from datetime import date

from django.urls import reverse

from birds.directory import SENSITIVE

from .models import Trip, UserBird

SHOWN = 9   # birds a day's list shows before "Show N more"


def shoot_places(shoots) -> list[dict]:
    """Each shoot for a page that adds photos: its days, where it is as near as
    Photo ID asks (about 10 km), and exactly, with its radius, for working out
    which shoot a photo was taken at (js/trip-recap.js)."""
    return [{"id": s.pk, "first": s.date.isoformat(), "last": s.last_day.isoformat(),
             "lat": round(s.lat, 1), "lon": round(s.lon, 1), "at": [s.lat, s.lon], "miles": s.radius}
            for s in shoots]


def _day_words(day: date | None) -> str:
    return f"{day:%A}, {day:%B} {day.day}" if day else "Day unknown"


def recap(trip: Trip) -> dict:
    """The recap's headline, map and lists, for _trip_recap.html."""
    shoots = list(trip.shoots.all())
    order = {s.pk: i for i, s in enumerate(shoots)}
    names = {s.pk: s.short_name for s in shoots}
    photos = list(trip.photos.values_list("scientific_name", "common_name", "day", "shoot_id", "lat", "lon"))
    birds = {sci: common for sci, common, *_ in photos}
    mine = UserBird.objects.filter(user_id=trip.user_id, scientific_name__in=birds)
    found = dict(mine.values_list("scientific_name", "found_on"))
    photographed = set(mine.filter(photographed_on__isnull=False).values_list("scientific_name", flat=True))
    # New for their list: first found on the trip's days
    new = {sci for sci, day in found.items() if day and trip.date <= day <= trip.last_day}

    counts: dict[tuple, Counter] = defaultdict(Counter)
    for sci, _, day, shoot, _, _ in photos:
        counts[(day, shoot)][sci] += 1
    several = len(shoots) > 1
    groups = []
    # By day, the shoots in the trip's order, elsewhere after them; photos without a day last
    for (day, shoot), birds_there in sorted(counts.items(), key=lambda kv: (
            kv[0][0] is None, kv[0][0] or date.min, kv[0][1] is None, order.get(kv[0][1], 0))):
        where = names.get(shoot, "") if shoot else "Elsewhere on the trip"
        rows = [{
            "sci": sci, "common": birds[sci], "count": n, "new": sci in new,
            "found": bool(found.get(sci)), "photographed": sci in photographed,
            "url": reverse("birds:species_detail", args=[sci]),
        } for sci, n in sorted(birds_there.items(), key=lambda kv: (-kv[1], birds[kv[0]]))]
        groups.append({
            "day": day.isoformat() if day else "", "shoot": shoot or "",
            "title": _day_words(day), "where": where if several or not shoot else "",
            "birds": rows[:SHOWN], "more": rows[SHOWN:],
        })

    # The map: each shoot's circle with its number of birds, and the spots kept,
    # one for each bird and day
    by_shoot: dict[int, set] = defaultdict(set)
    for sci, _, _, shoot, _, _ in photos:
        if shoot:
            by_shoot[shoot].add(sci)
    spots, seen = [], set()
    for sci, common, day, _, lat, lon in photos:
        if lat is None or lon is None or common in SENSITIVE or (sci, day) in seen:
            continue
        seen.add((sci, day))
        spots.append({"lat": lat, "lon": lon, "common": common, "day": _day_words(day) if day else ""})
    the_map = {
        "shoots": [{"lat": s.lat, "lon": s.lon, "miles": s.radius, "name": s.short_name, "birds": len(by_shoot[s.pk])}
                   for s in shoots],
        "spots": spots,
    }
    return {
        "photos": len(photos),
        "birds": len(birds),
        "new": len(new),
        "groups": groups,
        "map": the_map if photos else None,
        "scientific_names": sorted(birds),
    }
