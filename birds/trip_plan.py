"""A trip's plan: which birds to go for, where to stand, and when.

The birds are the ones on the person's Want to see list that are likely there
then, and the best of the rest they haven't photographed: those the trip gives
a good chance of and few other places do, so Cape May in May is terns and an
oystercatcher, not its cardinals. The shoot's own place comes first: the eBird
hotspot it's at, or else every hotspot within its radius. The suggested places
are other hotspots that, with the trip's own, give the best chance of seeing
those birds: each one added is the one that does most for the birds the others
are likely to miss, and none is one the trip already goes to. Each day's morning
and evening are at the shoot's own place, with the birds reported most then, and
how to photograph them in that day's light and wind (photo_advice.py); a
suggested place joins the days once it's added as a shoot.

users.views.trip_plan_view shows it. Nothing is stored: opening a trip works it
out again.
"""
import math
from datetime import timedelta
from urllib.parse import quote

from birds import ethics, photo_advice, views
from birds.field_guide import get_field_notes, percent, time_of_day_headline, time_of_day_reported
from birds.services.solar import get_sun_times, now_at
from birds.services.weather import FORECAST_DAYS, get_shoot_suggestions, get_weather
from core.dates import clock, iso_week, month_day
from core.geo import KM_PER_MILE, compass_words, distance_km
from core.lookups import run_all
from sightings.services.best_places import CLOSED, hotspot_names
from sightings.services.hotspot_rates import get_rates_at
from sightings.services.local_rates import get_national_shares
from sightings.services.time_of_day import get_time_of_day

WANTED_SHOWN = 6      # birds from the Want to see list, the rest folded away
OTHERS_SHOWN = 6      # and from everything else
# A bird counts as likely when it's been seen there lately, or is on this share of the checklists
# around there at that time of year, or is on MIN_SHARE of those at one of the plan's places
LIKELY_RATE = 0.02
LIKELY_SCORE = 0.04   # for a bird the checklists can't measure, its score on the results page
LIKELY_RANK = 0.3     # and where there are no checklists, as in Alaska, scores are ranks: 0 to 1
PHOTOGENIC = 1.5      # a bird photographers seek out comes this much further up the others
# A morning worth this many evenings, for the plan's birds, is worth saying. Of nine
# places tried across the US and the year, none reached 2, and two reached this
CLEARLY_BETTER = 1.4
UNCOUNTED = 0.5       # how special a bird is when the data undercounts it: Rock Pigeon and the like
SPECIAL = 3           # reported here this many times as often as across the US is worth saying

MAX_PLACES = 3
REACH_MILES = (10, 25, 50)   # how far to look where there are too few hotspots within the trip's own radius
ENOUGH_HOTSPOTS = 3
MIN_APART_KM = 1.5           # closer than this, two hotspots are parts of one place
HALF_WORTH_MILES = 40        # a hotspot this far off has to be twice as good
WANTED_WEIGHT = 2.0          # a bird they asked to see counts double
WORTH_ADDING = 0.1           # another place adds at least this share of what the first one does
UNSURE = 10                  # checklists without the bird added to each hotspot's, so a lucky few don't win
MIN_SHARE = 0.05             # a bird on fewer of a place's checklists isn't a reason to go there
BIRDS_PER_PLACE = 5
AT_KM = 0.05                 # a shoot this close to a hotspot is at it: one picked on the map is right on it
SAME_NAME_KM = 3             # or this close to one of its name, the planner's place being the hotspot's
BIRDS_PER_VISIT = 3

MORNING = ("before_sunrise", "early", "mid_morning")
EVENING = ("late", "after_sunset")


def build_plan(lat: float, lon: float, radius: int, days: list, wanted: dict[str, str], done: set[str],
               name: str = "", trip_places=(), outings=("morning", "evening")) -> dict:
    """The plan, as templates/users/_trip_plan.html shows it.

    wanted: {scientific name: common name} of the birds they want to see; done:
    the birds they'd already photographed before the trip, which it leaves out
    (birds only found stay in: a photo of them is still to get). name:
    the shoot's place; trip_places: (name, lat, lon) of each of the trip's
    shoots, this one's too, so the places it suggests are new ones; outings:
    which of each day's two the shoot is for."""
    middle = days[len(days) // 2]
    data = views._score_species(lat, lon, round(radius * KM_PER_MILE), middle)
    cards = views._ranked_cards(data)

    others = [_bird(c, data, False) for c in cards
              if c["scientific_name"] not in wanted and c["scientific_name"] not in done and _likely(c, data)]
    others.sort(key=lambda b: _worth(b, len(days) * len(outings)), reverse=True)
    birds = [_bird(c, data, True) for c in cards if c["scientific_name"] in wanted] + others[:OTHERS_SHOWN]
    named = hotspot_names() or {}
    at = _hotspot_at(named, name, lat, lon)
    at_trip = {loc for place in trip_places if (loc := _hotspot_at(named, *place))} | ({at} if at else set())
    own, hotspots, shares, looked, area = _hotspots(birds, lat, lon, radius, iso_week(middle), named, at, at_trip)
    for hotspot in ([own] if own else []) + hotspots:
        _best_at(hotspot, birds, shares[hotspot["loc_id"]])
    birds = [b for b in birds if b["likely"] or b["place"]]
    _add_times(birds, lat, lon, middle)
    here = _place(own, birds, shares[own["loc_id"]], lat, lon) if own else None
    places = [_place(h, birds, shares[h["loc_id"]], lat, lon) for h in hotspots]
    likely = {b["sci"] for b in birds}
    place = _shoot_place(here, area, birds, name)
    plan_days = _days(days, place, birds, lat, lon, outings)

    return {
        "wanted": [b for b in birds if b["wanted"]][:WANTED_SHOWN],
        "more_wanted": [b for b in birds if b["wanted"]][WANTED_SHOWN:],
        "others": [b for b in birds if not b["wanted"]],
        "unlikely": sorted(({"sci": sci, "common": common} for sci, common in wanted.items() if sci not in likely),
                           key=lambda b: b["common"]),
        "owls": any(b["owl"] for b in birds),
        "here": _here(here, area, birds, at),
        "places": places,
        "looked_miles": looked if looked > radius else None,
        "days": plan_days,
        "better": _better_outing(place),
        "advice": {
            "start": photo_advice.START,
            **photo_advice.for_birds(birds),
            "bring": photo_advice.to_bring(birds, [d["weather"] for d in plan_days]),
            "bird_first": ethics.for_birds(views._need_room(cards, birds, data), days,
                                           views._nests_here(data, lat, lon, round(radius * KM_PER_MILE), middle.year)),
        },
        "total_species": len(cards),
        "data_note": views._data_note(lat, lon, data),
    }


def _likely(card: dict, data) -> bool:
    if card["has_recent"]:
        return True
    local = data.local_rates.get(card["scientific_name"])
    if local:
        return local["rate"] >= LIKELY_RATE
    return card["expected_score"] >= (LIKELY_SCORE if data.local_rates else LIKELY_RANK)


def _bird(card: dict, data, wanted: bool) -> dict:
    sci, common = card["scientific_name"], card["common_name"]
    local = data.local_rates.get(sci, {})
    names = views._dataset_names(sci, common)
    shares = get_national_shares()
    everywhere = sum(shares.get(name, 0) for name in names)
    return {
        "sci": sci,
        "common": common,
        "photo_url": card["photo_url"] or "",
        "photo_credit": card["photo_credit"],
        "wanted": wanted,
        "likely": _likely(card, data),
        # eBird hides where some birds are, and so does LeBird
        "names": [] if views._is_sensitive(names) else sorted(names),
        "owl": get_field_notes(common, sci)["family"] in views.ROOSTING_FAMILIES,
        "share": percent(local["rate"]) if local.get("rate", 0) >= 0.005 else "",
        "share_month": local.get("month", ""),   # when it isn't the trip's: views._august_rates
        "rate": local.get("rate") or card["expected_score"],
        # How many times as often as across the US it's reported here
        "times": local["rate"] / everywhere if everywhere and local.get("rate") else None,
        "special": _times_words(local["rate"] / everywhere) if everywhere and local.get("rate") else "",
        "photogenic": card["photo_appeal"] == "high",
        "seen": month_day(card["last_seen_date"]) if card["last_seen_date"] else "",
        "unusual": card["rarity_event"] and card["has_recent"],
        "place": None,      # the best of the plan's places for it: _best_at
        "time": "",         # its best part of the day, in words: _add_times
        "parts": {},
    }


def _times_words(times: float) -> str:
    if times < SPECIAL:
        return ""
    words = "Over 50" if times > 50 else f"{times:.0f}"
    return f"{words} times the US average"


def _worth(bird: dict, outings: int) -> float:
    """How good a reason a bird is to make the trip: the chance of it over every
    outing, more for one that's hard to see elsewhere or that photographs well."""
    chance = 1 - (1 - min(bird["rate"], 0.95)) ** outings
    return chance * math.sqrt(bird["times"] or UNCOUNTED) * (PHOTOGENIC if bird["photogenic"] else 1)


def _add_times(birds: list[dict], lat: float, lon: float, day) -> None:
    """Each bird's parts of the day, against its best one (1)."""
    found = run_all({b["sci"]: (lambda b=b: get_time_of_day(lat, lon, b["names"], day)) for b in birds if b["names"]},
                    timeout=10, workers=4) if birds else {}
    for bird in birds:
        tod = found.get(bird["sci"])
        if not time_of_day_reported(tod):
            continue
        bird["time"] = time_of_day_headline(tod)
        rates = {p["key"]: p["rate"] for p in tod["parts"] if not p["thin"] and p["rate"] is not None}
        bird["parts"] = {key: rate / max(rates.values()) for key, rate in rates.items()}


def _when(bird: dict, parts) -> float:
    """How good those parts of the day are for the bird, 0 to 1; 1 when it isn't known."""
    return max((bird["parts"][key] for key in parts if key in bird["parts"]), default=0 if bird["parts"] else 1)


# ── Where ────────────────────────────────────────────────────────────────────

def _hotspot_at(named: dict, name: str, lat: float, lon: float) -> str | None:
    """The hotspot a place is at, if any: one of its name close by, or else the
    nearest within AT_KM."""
    name, best = (name or "").strip().casefold(), None
    for loc, h in named.items():
        if abs(h["lat"] - lat) > 0.05 or abs(h["lon"] - lon) > 0.1:   # well beyond SAME_NAME_KM
            continue
        km = distance_km(lat, lon, h["lat"], h["lon"])
        same = bool(name) and h["name"].strip().casefold() == name
        if (same and km <= SAME_NAME_KM or km <= AT_KM) and (best is None or (not same, km) < best[0]):
            best = ((not same, km), loc)
    return best[1] if best else None


def _hotspots(birds: list[dict], lat: float, lon: float, radius: int, wk: int, named: dict,
              at: str | None, at_trip: set[str]) -> tuple:
    """(the hotspot the shoot is at, when it has enough checklists; the other
    hotspots to go to, the best first; {hotspot: {bird: share of its
    checklists}}; how many miles out they were looked for; ({hotspot:
    checklists}, {(hotspot, name): reports}) within the shoot's own radius)."""
    birds = [b for b in birds if b["names"]]
    if not named or not birds:
        return None, [], {}, radius, None
    near = sorted(((distance_km(lat, lon, h["lat"], h["lon"]) / KM_PER_MILE, loc) for loc, h in named.items()
                   if loc == at or not CLOSED.search(h["name"])))
    hotspots, shares, miles, area = [], {}, radius, None
    for miles in (radius, *(m for m in REACH_MILES if m > radius)):
        within = {loc: d for d, loc in near if d <= miles}
        answer = get_rates_at(within, {name for b in birds for name in b["names"]}, wk)
        if answer is None:
            return None, [], {}, radius, None
        checklists, reports = answer
        area = area or answer
        if len(set(checklists) - at_trip) >= ENOUGH_HOTSPOTS or miles == REACH_MILES[-1]:
            break
    for loc, n in checklists.items():
        hotspots.append({"loc_id": loc, "miles": within[loc], "checklists": n, **named[loc]})
        shares[loc] = {b["sci"]: sum(reports.get((loc, name), 0) for name in b["names"]) / n for b in birds}
    # The trip's own places count as chosen already: the others are there for what they miss
    trip = [h for h in hotspots if h["loc_id"] in at_trip]
    own = next((h for h in trip if h["loc_id"] == at), None)
    return own, _choose(birds, [h for h in hotspots if h["loc_id"] not in at_trip], shares, trip), shares, miles, area


def _choose(birds: list[dict], hotspots: list[dict], shares: dict, already=()) -> list[dict]:
    """Up to MAX_PLACES hotspots, each the one that adds most: a bird counts for
    less once it's likely at a place already chosen, or one in already, the
    trip's own places, which nothing close to is chosen either."""
    missing = {b["sci"]: WANTED_WEIGHT if b["wanted"] else 1.0 for b in birds}

    def chance(h, sci):
        return shares[h["loc_id"]][sci] * h["checklists"] / (h["checklists"] + UNSURE)

    def adds(h):
        return sum(weight * chance(h, sci) for sci, weight in missing.items()) / (1 + h["miles"] / HALF_WORTH_MILES)

    def take(h):
        for sci in missing:
            missing[sci] *= 1 - chance(h, sci)

    first = max((adds(h) for h in already), default=None) or None
    for h in already:
        take(h)
    chosen: list[dict] = []
    while len(chosen) < MAX_PLACES:
        apart = [h for h in hotspots if all(distance_km(h["lat"], h["lon"], c["lat"], c["lon"]) >= MIN_APART_KM
                                            for c in [*already, *chosen])]
        best = max(apart, key=lambda h: (adds(h), h["loc_id"]), default=None)
        if best is None or adds(best) <= (0 if first is None else WORTH_ADDING * first):
            break
        first = first or adds(best)
        chosen.append(best)
        take(best)
    return chosen


def _best_at(h: dict, birds: list[dict], shares: dict[str, float]) -> None:
    """Make this hotspot the place for the birds it's the best of the plan's places for."""
    for bird in birds:
        rate = shares.get(bird["sci"], 0)
        if rate >= MIN_SHARE and (bird["place"] is None or rate > bird["place"]["rate"]):
            bird["place"] = {"name": h["name"], "rate": rate, "share": percent(rate)}


def _ranked_at(birds: list[dict], shares: dict[str, float]) -> list[dict]:
    """The birds a place is a reason to go for, those they want to see first, then the commonest there."""
    return sorted((b for b in birds if shares.get(b["sci"], 0) >= MIN_SHARE),
                  key=lambda b: (b["wanted"], shares[b["sci"]]), reverse=True)


def _shown(here: list[dict], shares: dict[str, float]) -> list[dict]:
    return [{"common": b["common"], "sci": b["sci"], "wanted": b["wanted"], "share": percent(shares[b["sci"]])}
            for b in here[:BIRDS_PER_PLACE]]


def _visits(birds: list[dict], shares: dict[str, float]) -> dict:
    """A place's morning and evening: each (how good it is then, the birds to look for)."""
    here = _ranked_at(birds, shares)

    def visit(parts):
        ranked = sorted(((shares[b["sci"]] * _when(b, parts) * (WANTED_WEIGHT if b["wanted"] else 1), b["common"])
                         for b in here), reverse=True)
        return sum(worth for worth, _ in ranked), [common for worth, common in ranked[:BIRDS_PER_VISIT] if worth]

    return {"morning": visit(MORNING), "evening": visit(EVENING)}


def _place(h: dict, birds: list[dict], shares: dict[str, float], lat: float, lon: float) -> dict:
    here = _ranked_at(birds, shares)
    far = h["miles"]
    return {
        "loc_id": h["loc_id"],
        "name": h["name"],
        "where": f"{far:.0f} mile{'' if round(far) == 1 else 's'} {compass_words(lat, lon, h['lat'], h['lon'])}"
                 if far >= 0.5 else "Right there",
        "lat": h["lat"],
        "lon": h["lon"],
        "checklists": h["checklists"],
        "birds": _shown(here, shares),
        **_visits(birds, shares),
        "ebird_url": f"https://ebird.org/hotspot/{quote(h['loc_id'])}",
        "maps_url": f"https://www.google.com/maps/dir/?api=1&destination={h['lat']},{h['lon']}",
    }


def _here(place: dict | None, area, birds: list[dict], at: str | None) -> dict:
    """The shoot's own place, like a suggested one: at a hotspot, its checklists
    ({"hotspots": 0}); anywhere else, those of every hotspot within the shoot's
    radius together. ebird_url when it's at a hotspot, even one with too few."""
    ebird = f"https://ebird.org/hotspot/{quote(at)}" if at else ""
    if place:
        return {"checklists": place["checklists"], "hotspots": 0, "birds": place["birds"], "ebird_url": ebird}
    checklists, shares = _area_shares(area, birds)
    return {"checklists": sum(checklists.values()), "hotspots": len(checklists),
            "birds": _shown(_ranked_at(birds, shares), shares), "ebird_url": ebird}


def _area_shares(area, birds: list[dict]) -> tuple[dict, dict[str, float]]:
    """({hotspot: checklists} within the shoot's radius, {bird: share of all of them that report it})."""
    checklists, reports = area or ({}, {})
    total = sum(checklists.values())
    shares = {b["sci"]: sum(reports.get((loc, name), 0) for loc in checklists for name in b["names"]) / total
              for b in birds} if total else {}
    return checklists, shares


def _shoot_place(place: dict | None, area, birds: list[dict], name: str) -> dict | None:
    """Where the shoot's days go: the hotspot it's at, or else its own place, with the birds of every
    hotspot within its radius together. None without either."""
    if place:
        return place
    if not name:
        return None
    return {"name": name, **_visits(birds, _area_shares(area, birds)[1])}


# ── When ─────────────────────────────────────────────────────────────────────

def _better_outing(place: dict | None) -> str:
    """"morning" or "evening" when that one is clearly better for the plan's birds, else ""."""
    if not place:
        return ""
    morning, evening = place["morning"][0], place["evening"][0]
    if morning and morning >= CLEARLY_BETTER * evening:
        return "morning"
    return "evening" if evening and evening >= CLEARLY_BETTER * morning else ""


def _days(days: list, place: dict | None, birds: list[dict], lat: float, lon: float,
          parts=("morning", "evening")) -> list[dict]:
    """Each day's light, weather and outings (parts: the ones the shoot is for),
    at the shoot's own place (_shoot_place), each with the birds reported most at
    that time of day."""
    outings = {part: {"place": place, "birds": place[part][1]} for part in parts} if place else {}
    plan = []
    for day in days:
        sun = get_sun_times(lat, lon, day)
        mins = sun.get("_mins", {})
        weather = get_weather(lat, lon, day)   # one by one: the first answer holds every day
        if len(parts) == 1 and (rated := weather.get("photo_parts", {}).get(parts[0])):
            weather = {**weather, "photo_quality": rated, "photo_part": ""}   # the evening's own, not the morning's
        plan.append({
            "date": day,
            "sun": {name: clock(mins[name]) for name in mins if mins[name] is not None},
            "weather": weather,
            "light": _light(sun, weather),
            "advice": photo_advice.for_day(lat, day, weather),
            # Too far off for a forecast: the day it starts to have one
            "forecast_from": month_day(day - timedelta(days=FORECAST_DAYS - 1))
                             if day > now_at(lat, lon).date() + timedelta(days=FORECAST_DAYS - 1) else "",
            **outings,
        })
    return plan


def _light(sun: dict, weather: dict) -> str:
    """What the weather means for the day's light, when it isn't simply golden
    morning and evening: "All day: overcast is ideal…", or that it's a poor day."""
    if not weather:
        return ""
    ideas = get_shoot_suggestions(sun, weather.get("cloud_cover") or 0, weather.get("weather_code") or 0,
                                  wind_mph=weather.get("wind_mph") or 0, rain_prob=weather.get("rain_prob") or 0)
    if not ideas or ideas[0]["label"] in ("Prime AM", "Best AM"):
        return ""
    return f"{ideas[0]['label']}: {ideas[0]['note'][0].lower()}{ideas[0]['note'][1:]}"
