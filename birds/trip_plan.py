"""A trip's plan: which birds to go for, where to stand, and when.

The birds are the ones on the person's Want to see list that are likely there
then, and the best of the rest they haven't found: those the trip gives a good
chance of and few other places do, so Cape May in May is terns and an
oystercatcher, not its cardinals. The places are the eBird hotspots that
together give the best chance of seeing those birds: each one added is the one
that does most for the birds the others are likely to miss. Each day then has a
place for its morning and one for its evening, matched to when the birds there
are reported, and how to photograph them in that day's light and wind
(photo_advice.py).

users.views.trip_plan_view shows it. Nothing is stored: opening a trip works it
out again.
"""
import math
from collections import Counter
from datetime import date, timedelta
from urllib.parse import quote

from birds import photo_advice, views
from birds.field_guide import get_field_notes, percent, time_of_day_headline, time_of_day_reported
from birds.services.solar import get_sun_times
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
OUTINGS_A_DAY = 2     # a morning and an evening, each another chance at a bird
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
BIRDS_PER_VISIT = 3

MORNING = ("before_sunrise", "early", "mid_morning")
EVENING = ("late", "after_sunset")


def build_plan(lat: float, lon: float, radius: int, days: list, wanted: dict[str, str], found: set[str]) -> dict:
    """The plan, as templates/users/_trip_plan.html shows it.

    wanted: {scientific name: common name} of the birds they want to see; found:
    the birds they'd already found before the trip, which it leaves out."""
    middle = days[len(days) // 2]
    data = views._score_species(lat, lon, round(radius * KM_PER_MILE), middle)
    cards = views._ranked_cards(data)

    others = [_bird(c, data, False) for c in cards
              if c["scientific_name"] not in wanted and c["scientific_name"] not in found and _likely(c, data)]
    others.sort(key=lambda b: _worth(b, len(days) * OUTINGS_A_DAY), reverse=True)
    birds = [_bird(c, data, True) for c in cards if c["scientific_name"] in wanted] + others[:OTHERS_SHOWN]
    hotspots, shares, looked = _hotspots(birds, lat, lon, radius, iso_week(middle))
    for hotspot in hotspots:
        _best_at(hotspot, birds, shares[hotspot["loc_id"]])
    birds = [b for b in birds if b["likely"] or b["place"]]
    _add_times(birds, lat, lon, middle)
    places = [_place(h, birds, shares[h["loc_id"]], lat, lon) for h in hotspots]
    likely = {b["sci"] for b in birds}
    plan_days = _days(days, places, birds, lat, lon)

    return {
        "wanted": [b for b in birds if b["wanted"]][:WANTED_SHOWN],
        "more_wanted": [b for b in birds if b["wanted"]][WANTED_SHOWN:],
        "others": [b for b in birds if not b["wanted"]],
        "unlikely": sorted(({"sci": sci, "common": common} for sci, common in wanted.items() if sci not in likely),
                           key=lambda b: b["common"]),
        "owls": any(b["owl"] for b in birds),
        "places": places,
        "looked_miles": looked if looked > radius else None,
        "days": plan_days,
        "advice": {
            "start": photo_advice.START,
            **photo_advice.for_birds(birds),
            "bring": photo_advice.to_bring(birds, [d["weather"] for d in plan_days]),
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

def _hotspots(birds: list[dict], lat: float, lon: float, radius: int, wk: int) -> tuple[list[dict], dict, int]:
    """(the hotspots to go to, the best first; {hotspot: {bird: share of its
    checklists}}; how many miles out they were looked for)."""
    named = hotspot_names()
    birds = [b for b in birds if b["names"]]
    if not named or not birds:
        return [], {}, radius
    near = sorted(((distance_km(lat, lon, h["lat"], h["lon"]) / KM_PER_MILE, loc) for loc, h in named.items()
                   if not CLOSED.search(h["name"])))
    hotspots, shares, miles = [], {}, radius
    for miles in (radius, *(m for m in REACH_MILES if m > radius)):
        within = {loc: d for d, loc in near if d <= miles}
        answer = get_rates_at(within, {name for b in birds for name in b["names"]}, wk)
        if answer is None:
            return [], {}, radius
        checklists, reports = answer
        if len(checklists) >= ENOUGH_HOTSPOTS or miles == REACH_MILES[-1]:
            break
    for loc, n in checklists.items():
        hotspots.append({"loc_id": loc, "miles": within[loc], "checklists": n, **named[loc]})
        shares[loc] = {b["sci"]: sum(reports.get((loc, name), 0) for name in b["names"]) / n for b in birds}
    return _choose(birds, hotspots, shares), shares, miles


def _choose(birds: list[dict], hotspots: list[dict], shares: dict) -> list[dict]:
    """Up to MAX_PLACES hotspots, each the one that adds most: a bird counts for
    less once it's likely at a place already chosen."""
    missing = {b["sci"]: WANTED_WEIGHT if b["wanted"] else 1.0 for b in birds}

    def chance(h, sci):
        return shares[h["loc_id"]][sci] * h["checklists"] / (h["checklists"] + UNSURE)

    def adds(h):
        return sum(weight * chance(h, sci) for sci, weight in missing.items()) / (1 + h["miles"] / HALF_WORTH_MILES)

    chosen: list[dict] = []
    first = None
    while len(chosen) < MAX_PLACES:
        apart = [h for h in hotspots
                 if all(distance_km(h["lat"], h["lon"], c["lat"], c["lon"]) >= MIN_APART_KM for c in chosen)]
        best = max(apart, key=lambda h: (adds(h), h["loc_id"]), default=None)
        if best is None or adds(best) <= (0 if first is None else WORTH_ADDING * first):
            break
        first = first or adds(best)
        chosen.append(best)
        for sci in missing:
            missing[sci] *= 1 - chance(best, sci)
    return chosen


def _best_at(h: dict, birds: list[dict], shares: dict[str, float]) -> None:
    """Make this hotspot the place for the birds it's the best of the plan's places for."""
    for bird in birds:
        rate = shares.get(bird["sci"], 0)
        if rate >= MIN_SHARE and (bird["place"] is None or rate > bird["place"]["rate"]):
            bird["place"] = {"name": h["name"], "rate": rate, "share": percent(rate)}


def _place(h: dict, birds: list[dict], shares: dict[str, float], lat: float, lon: float) -> dict:
    here = sorted((b for b in birds if shares.get(b["sci"], 0) >= MIN_SHARE),
                  key=lambda b: (b["wanted"], shares[b["sci"]]), reverse=True)

    def visit(parts):
        """(how good it is then, the birds to look for)."""
        ranked = sorted(((shares[b["sci"]] * _when(b, parts) * (WANTED_WEIGHT if b["wanted"] else 1), b["common"])
                         for b in here), reverse=True)
        return sum(worth for worth, _ in ranked), [common for worth, common in ranked[:BIRDS_PER_VISIT] if worth]

    far = h["miles"]
    return {
        "loc_id": h["loc_id"],
        "name": h["name"],
        "where": f"{far:.0f} mile{'' if round(far) == 1 else 's'} {compass_words(lat, lon, h['lat'], h['lon'])}"
                 if far >= 0.5 else "Right there",
        "checklists": h["checklists"],
        "birds": [{"common": b["common"], "sci": b["sci"], "wanted": b["wanted"], "share": percent(shares[b["sci"]])}
                  for b in here[:BIRDS_PER_PLACE]],
        "morning": visit(MORNING),
        "evening": visit(EVENING),
        "ebird_url": f"https://ebird.org/hotspot/{quote(h['loc_id'])}",
        "maps_url": f"https://www.google.com/maps/dir/?api=1&destination={h['lat']},{h['lon']}",
    }


# ── When ─────────────────────────────────────────────────────────────────────

def _days(days: list, places: list[dict], birds: list[dict], lat: float, lon: float) -> list[dict]:
    """Each day's light, weather and two outings. The places take turns, each
    going to the time of day its birds are reported most."""
    visits: Counter = Counter()
    plan = []
    for day in days:
        sun = get_sun_times(lat, lon, day)
        mins = sun.get("_mins", {})
        weather = get_weather(lat, lon, day)   # one by one: the first answer holds every day
        outings, been = {}, None
        for part in ("morning", "evening"):
            options = [p for p in places if p["loc_id"] != been] or places
            place = min(options, key=lambda p: (visits[p["loc_id"]], -p[part][0]), default=None)
            if place:
                been = place["loc_id"]
                visits[been] += 1
                outings[part] = {"place": place, "birds": place[part][1]}
        plan.append({
            "date": day,
            "sun": {name: clock(mins[name]) for name in mins if mins[name] is not None},
            "weather": weather,
            "light": _light(sun, weather),
            "advice": photo_advice.for_day(lat, day, weather),
            # Too far off for a forecast: the day it starts to have one
            "forecast_from": month_day(day - timedelta(days=FORECAST_DAYS - 1))
                             if day > date.today() + timedelta(days=FORECAST_DAYS - 1) else "",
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
