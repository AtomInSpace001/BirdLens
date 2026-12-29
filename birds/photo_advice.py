"""Photography advice for a shoot (the results page) and for a trip's plan:
where to stand for the light and the wind, the settings to start from, what to
bring, and how to photograph the kinds of birds likely there.

What it says about the birds is LeBird's field notes, word for word
(data/family_guides.json). The rest is worked out from the sun and the
forecast, by the rules the Learn guides give (templates/learn/light.html and
camera-settings.html): if one changes, change the other.
"""
from birds.field_guide import get_field_notes
from birds.services.solar import get_sun_directions
from birds.services.weather import DRIZZLE, FOG
from core.geo import compass_name

START = ("1/1000 s for a still bird and 1/2500 s or faster in flight, your lens's widest aperture, "
         "and auto ISO.")
THICK_CLOUD = 80      # over this much, the sun's direction hardly matters
SOME_CLOUD = 40
BREEZE_MPH = 8        # with less wind than this, it hardly matters which way birds take off and land
STORM = 95            # weather codes from here up are thunderstorms: no day to be out
SHOWER_POSSIBLE = 25  # % chance of rain
COLD_F = 40

KINDS_SHOWN = 4       # the rest are folded away
NAMES_SHOWN = 4
LIKELIEST = 30        # a shoot's subjects are picked from this many of its likeliest birds
SUBJECTS = 12

LOW_FAMILIES = {"Anatidae", "Scolopacidae", "Charadriidae", "Recurvirostridae", "Podicipedidae"}
CAR_FAMILIES = {"Accipitridae", "Falconidae"}


def for_day(lat: float, day, weather: dict) -> dict:
    """Where to stand, "morning" and "evening" or, when thick cloud makes them
    the same, "all_day"; and "iso", what to expect. {} in a thunderstorm."""
    if weather.get("weather_code", 0) >= STORM:
        return {}
    wind = weather["wind_degrees"] if weather.get("wind_mph", 0) >= BREEZE_MPH else None
    if _thick_cloud(weather):
        stands = {"all_day": _under_cloud(wind)}
    else:
        stands = {part: _in_low_sun(sun, wind)
                  for part, sun in zip(("morning", "evening"), get_sun_directions(lat, day) or ())}
    return {**stands, "iso": _iso(weather)}


def _thick_cloud(weather: dict) -> bool:
    return weather.get("cloud_cover", 0) > THICK_CLOUD or weather.get("weather_code", 0) >= min(FOG)


def _under_cloud(wind: float | None) -> str:
    anywhere = ("With no direct sun, the light is even from every side: when you find a bird, step left, right "
                "or lower until the background behind it is far and plain.")
    if wind is None:
        return anywhere
    return (f"{anywhere} For flight, put the {compass_name(wind)} wind behind you and face {compass_name(wind + 180)}: "
            "birds take off and land into it, toward you.")


def _in_low_sun(sun: float, wind: float | None) -> str:
    facing = sun + 180
    light = f"The low sun is in the {compass_name(sun)}: keep it behind you and face {compass_name(facing)}."
    if wind is None:
        return light
    from_side = (wind - facing) % 360   # 0 is in your face, 90 from your right
    if 135 <= from_side <= 225:
        return (f"{light} The {compass_name(wind)} wind is behind you too, and birds take off and land into it, "
                "so they'll come toward you: a good time for flight.")
    if from_side <= 45 or from_side >= 315:
        return (f"{light} The {compass_name(wind)} wind is in your face, and birds take off and land into it, "
                "so they'll fly away from you: look for birds at rest.")
    return (f"{light} Birds take off and land into the {compass_name(wind)} wind, so they'll pass you "
            f"to the {'right' if from_side < 180 else 'left'}.")


def _iso(weather: dict) -> str:
    """Each step of cloud costs about a stop of light."""
    low = 3200 if _thick_cloud(weather) else 1600 if weather.get("cloud_cover", 0) >= SOME_CLOUD else 800
    words = f"At 1/1000 s, expect about ISO {low * 2} early and late and {low} in between"
    return f"{words}." if weather else f"{words}, or four times that under thick cloud."


def shoot_subjects(cards: list[dict]) -> list[dict]:
    """The birds a shoot's advice is for, from the results page's cards, the
    likeliest first: those photographers seek out, then the rest. These are
    the birds it puts first, as a trip's plan does the ones they want to see."""
    likeliest = sorted(cards[:LIKELIEST], key=lambda c: c["photo_appeal"] != "high")[:SUBJECTS]
    return [{"sci": c["scientific_name"], "common": c["common_name"], "wanted": c["photo_appeal"] == "high"}
            for c in likeliest]


def for_birds(birds: list[dict]) -> dict:
    """The birds' field notes, one for each kind: {"kinds": [...], "more_kinds":
    [...]}. The kinds with a wanted bird come first, then those that cover the
    most birds."""
    kinds: dict[str, dict] = {}
    for bird in birds:
        notes = get_field_notes(bird["common"], bird["sci"])
        kind = kinds.setdefault(notes["about"], {
            "about": notes["about"][0].upper() + notes["about"][1:], "birds": [], "wanted": False,
            "settings": notes["settings"], "approach": notes["approach"], "ethics": notes["ethics"],
        })
        kind["birds"].append(bird["common"])
        kind["wanted"] = kind["wanted"] or bird["wanted"]
    ordered = sorted(kinds.values(), key=lambda k: (not k["wanted"], -len(k["birds"])))
    for kind in ordered:
        kind["more"] = len(kind["birds"]) - NAMES_SHOWN
        kind["birds"] = kind["birds"][:NAMES_SHOWN] if kind["birds"] != [kind["about"]] else []   # Osprey: Osprey
    return {"kinds": ordered[:KINDS_SHOWN], "more_kinds": ordered[KINDS_SHOWN:]}


def to_bring(birds: list[dict], forecasts: list[dict]) -> list[str]:
    """What these birds and this weather call for, beyond a camera and a long lens."""
    families = {get_field_notes(b["common"], b["sci"])["family"] for b in birds}
    known = [f for f in forecasts if f]
    bring = []
    if families & LOW_FAMILIES:
        bring.append("Something to kneel or lie on: ducks and shorebirds look best from their own level.")
    if families & CAR_FAMILIES:
        bring.append("A beanbag for the car window: hawks and falcons often stay put for a stopped car.")
    if any(f["rain_prob"] >= SHOWER_POSSIBLE or (f["weather_code"] >= DRIZZLE and f["weather_code"] not in FOG)
           for f in known):
        bring.append("A rain cover, a dry bag and a lens cloth: there's a chance of rain or snow.")
    if any(f["temperature_f"] is not None and f["temperature_f"] <= COLD_F for f in known):
        bring.append("Spare batteries: cold drains them fast.")
    return bring
