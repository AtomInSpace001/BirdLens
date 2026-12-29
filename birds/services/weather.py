"""
Weather data for bird photography planning via Open-Meteo (free, no API key).

Bird photography quality logic based on established principles:
- 20-70% cloud cover is ideal: soft diffused light, no harsh shadows on feather
  detail, even exposure across light/dark plumage, large catchlights in eyes.
- Clear sunny days require strict golden hour timing; midday is unusable.
- High wind (>18 mph) drives birds into cover — activity drops sharply.
- Rain / thunderstorms = poor (birds shelter, camera risk).

Sources:
  rayhennessy.com/blog — "Using Light: When is Overcast Better?"
  dancadphotography.com — "Why I Love Cloudy Days For Bird Photography"
  wildlife-photography.uk — "Best Time of Day for Bird Photography"
"""
from datetime import date, datetime, timedelta, timezone

from birds.services.solar import get_sun_times
from core.dates import clock
from core.geo import KM_PER_MILE
from core.lookups import LookupCache, get_json

_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

FORECAST_DAYS = 7  # Open-Meteo forecasts today plus the next 6 days

WINDY_MPH = 18        # at or above this, birds stay in cover (rated Poor)
RAIN_LIKELY_PCT = 50  # chance of rain at which a shower is more likely than not
# Temperature, cloud cover and the chance of rain always show. Wind, humidity,
# visibility and feels-like show only when they're out of the ordinary for a shoot:
NOTABLE_WIND_MPH = 12  # breezy: small birds get restless (generate_insights' tips start here)
HUMID_PCT = 85         # muggy: a cold lens fogs over
DRY_PCT = 25           # very dry air
HAZY_MI = 6            # haze or fog softens distant birds
FEELS_APART_F = 5      # feels-like this far from the temperature
# The weather codes (WMO_LABEL) below
FOG = (45, 48)
DRIZZLE = 51           # from here up, something is falling
# Kept 15 minutes; a failed lookup is tried again on the next page view
_lookups = LookupCache(ttl=15 * 60, backoff=0)

_COMPASS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
            "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]

WMO_LABEL = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Foggy", 48: "Icy fog",
    51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle",
    61: "Light rain", 63: "Rain", 65: "Heavy rain",
    71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains",
    80: "Light showers", 81: "Showers", 82: "Heavy showers",
    85: "Snow showers", 86: "Heavy snow showers",
    95: "Thunderstorm", 96: "Thunderstorm + hail", 99: "Severe thunderstorm",
}

# Approximate cloud cover % implied by each WMO code (for forecast days).
_WMO_CLOUD = {
    0: 5,  1: 20, 2: 50, 3: 85,
    45: 95, 48: 95,
    51: 80, 53: 85, 55: 90,
    61: 80, 63: 85, 65: 90,
    71: 85, 73: 90, 75: 95, 77: 80,
    80: 75, 81: 80, 82: 85,
    85: 85, 86: 90,
    95: 90, 96: 90, 99: 95,
}


def _wind_compass(degrees: int) -> str:
    return _COMPASS[round(degrees / 22.5) % 16]


def _photo_quality(cloud_cover: int, wind_mph: float, weather_code: int,
                   rain_prob: int = 0, visibility_m: float | None = None) -> str:
    """How good the conditions are for photographing birds:

    Excellent: wind <8 mph, rain <15%, cloud 20-70%, visibility >8 km
    Good:      wind <12 mph, rain <30%
    Fair:      wind <18 mph
    Poor:      heavy rain, wind >=18 mph, or very poor visibility
    """
    if weather_code >= 95:
        return "Poor"   # thunderstorms
    if weather_code in (61, 63, 65, 80, 81, 82):
        return "Poor"   # rain: birds shelter, and the camera is at risk
    if visibility_m is not None and visibility_m < 1500:
        return "Poor"
    if wind_mph >= WINDY_MPH:
        return "Poor"

    vis_ok = visibility_m is None or visibility_m >= 8000
    if wind_mph < 8 and rain_prob < 15 and 20 <= cloud_cover <= 70 and vis_ok:
        return "Excellent"

    if wind_mph < 12 and rain_prob < 30:
        return "Good"

    return "Fair"


def generate_insights(cloud_cover: int, wind_mph: float, weather_code: int,
                      rain_prob: int, visibility_m: float | None = None,
                      temp_f: int | None = None) -> list[str]:
    """Up to 3 tips on wind, rain, heat and visibility, for beside the numbers
    themselves. The light is get_shoot_suggestions' job, and so is anything
    already falling or thick fog, so neither is said twice."""
    tips: list[str] = []

    if wind_mph >= WINDY_MPH:
        tips.append("Strong wind keeps birds in cover and shakes long lenses, so expect little activity.")
    elif wind_mph >= 12:
        tips.append("In this wind, small birds on open perches will be restless and harder to frame.")
    elif wind_mph < 5:
        tips.append("Calm air keeps a long lens steady, good for sharp portraits.")

    if weather_code < DRIZZLE:
        if rain_prob >= RAIN_LIKELY_PCT:
            tips.append("Birds shelter during showers: shoot between them, and bring a rain cover for your gear.")
        elif rain_prob >= 25:
            tips.append("A shower is possible: have a dry bag and lens cloth ready.")

    if temp_f is not None and temp_f >= 92 and cloud_cover < 25:
        tips.append("Heat under a clear sky can shimmer, which softens distant birds.")

    if visibility_m is not None and visibility_m < 5000 and weather_code not in FOG:
        tips.append("Haze will soften distant birds: get close, and keep the background far behind them.")

    return tips[:3]


def get_shoot_suggestions(sun_times: dict, cloud_cover: int, weather_code: int,
                          wind_mph: float = 0, rain_prob: int = 0) -> list:
    """
    Return weather-aware suggested shoot windows for bird photography.

    Strategy (based on field research):
    - Clear sky (<20%): golden hour strictly — harsh light within 1 h of sunrise
    - Partly cloudy (20-40%): extend golden hour ~45 min on each side; watch clouds
    - Ideal overcast (40-80%): all day — soft even light is the sweet spot for birds
    - Heavy overcast (>80%): all day but flat; boost ISO for flight shots
    - Rain/storm/fog: not recommended
    - Strong wind (>=18 mph, the same cut-off that rates the day Poor) or a
      likely shower: demote the windows, so the list never shows "best" times
      on a day rated poor for photography. generate_insights says why.

    Each item: {"label", "time_range", "priority" (1=best/2=good/0=avoid), "note"}
    """
    mins = sun_times.get("_mins", {})
    sr   = mins.get("sunrise")
    gm   = mins.get("golden_morning_end")
    ge   = mins.get("golden_evening_start")
    ss   = mins.get("sunset")

    if sr is None or ss is None:
        return []

    if weather_code >= 95:
        return [{"label": "Skip today", "time_range": "Thunderstorms", "priority": 0,
                 "note": "Lightning risk — stay indoors"}]
    if weather_code in (61, 63, 65, 80, 81, 82):
        return [{"label": "Not recommended", "time_range": "Rain", "priority": 0,
                 "note": "Birds sheltering under cover; camera risk"}]
    if weather_code in (51, 53, 55):
        return [{"label": "Marginal", "time_range": clock(sr) + " onward", "priority": 0,
                 "note": "Drizzle — protect lens, birds less active"}]
    if weather_code in FOG:
        return [{"label": "Wait for clearing", "time_range": "Post-fog", "priority": 0,
                 "note": "Fog limits autofocus range and background separation"}]
    if weather_code in (71, 73, 75, 77, 85, 86):
        return [{"label": "Marginal", "time_range": clock(sr) + " – " + clock(ss), "priority": 0,
                 "note": "Snow — birds active at feeders; protect gear"}]

    suggestions = []

    if cloud_cover < 20:
        am_end = clock(gm)
        pm_start = clock(ge)
        suggestions.append({
            "label": "Prime AM",
            "time_range": f"{clock(sr)} – {am_end}",
            "priority": 1,
            "note": "Golden low-angle light; soft shadows, warm tones on plumage",
        })
        suggestions.append({
            "label": "Prime PM",
            "time_range": f"{pm_start} – {clock(ss)}",
            "priority": 1,
            "note": "Same quality in reverse; birds active before roost",
        })
        if gm and ge:
            suggestions.append({
                "label": "Avoid midday",
                "time_range": f"{am_end} – {pm_start}",
                "priority": 0,
                "note": "Harsh overhead light — blown highlights on white plumage, dark eye sockets",
            })

    elif cloud_cover < 40:
        ext = 45
        am_end_ext = clock((gm + ext) if gm is not None else None)
        pm_start_ext = clock((ge - ext) if ge is not None else None)
        suggestions.append({
            "label": "Best AM",
            "time_range": f"{clock(sr)} – {am_end_ext}",
            "priority": 1,
            "note": "Warm light softened by cloud — better feather texture than full sun",
        })
        suggestions.append({
            "label": "Best PM",
            "time_range": f"{pm_start_ext} – {clock(ss)}",
            "priority": 1,
            "note": "Directional warmth with cloud diffusion — ideal bird portraits",
        })
        suggestions.append({
            "label": "Midday",
            "time_range": "Cloud-cover moments",
            "priority": 2,
            "note": "Watch for cloud-covered sun — brief windows of soft even light all day",
        })

    elif cloud_cover <= 80:
        suggestions.append({
            "label": "All day",
            "time_range": f"{clock(sr)} – {clock(ss)}",
            "priority": 1,
            "note": "Overcast is ideal — even light, no blown highlights, rich feather detail",
        })
        suggestions.append({
            "label": "Golden hour too",
            "time_range": sun_times.get("golden_morning", "AM") + " / " + sun_times.get("golden_evening", "PM"),
            "priority": 2,
            "note": "Warm tones still visible through thin cloud — a bonus on top of all-day shooting",
        })

    else:
        suggestions.append({
            "label": "All day",
            "time_range": f"{clock(sr)} – {clock(ss)}",
            "priority": 2,
            "note": "Flat, even light, with no harsh shadows to wait out",
        })

    if wind_mph >= WINDY_MPH or rain_prob >= RAIN_LIKELY_PCT:
        for s in suggestions:
            if s["priority"] == 1:
                s["priority"] = 2
    return suggestions


def get_light_suggestions(sun_times: dict) -> list:
    """Shooting windows from the sun alone, for days without a forecast.

    Golden hours are the safe default: low, warm, directional light whatever
    the sky does. Same item shape as get_shoot_suggestions.
    """
    mins = sun_times.get("_mins", {})
    sr, gm = mins.get("sunrise"), mins.get("golden_morning_end")
    ge, ss = mins.get("golden_evening_start"), mins.get("sunset")
    if None in (sr, gm, ge, ss):
        return []
    return [
        {
            "label": "Morning golden hour",
            "time_range": f"{clock(sr)} – {clock(gm)}",
            "priority": 1,
            "note": "Low, warm light on plumage, and birds are most active after dawn",
        },
        {
            "label": "Evening golden hour",
            "time_range": f"{clock(ge)} – {clock(ss)}",
            "priority": 1,
            "note": "Warm side light as birds feed before roosting",
        },
    ]


def _forecast(lat: float, lon: float, days: int, **fields: str) -> dict:
    """Open-Meteo's answer for the place, over days from today."""
    return get_json(
        _FORECAST_URL,
        {"latitude": lat, "longitude": lon, **fields, "timezone": "auto", "forecast_days": days},
        timeout=6,
    )


def get_weather(lat: float, lon: float, target_date: date) -> dict:
    """
    Fetch photographer-focused weather from Open-Meteo for the given location/date.
    {} for days outside the forecast, or when it can't be reached.
    """
    today = date.today()
    days_out = (target_date - today).days
    if not 0 <= days_out < FORECAST_DAYS:
        return {}
    place = (round(lat, 3), round(lon, 3), today)
    if days_out == 0:
        return _lookups.lookup((*place, "now"), _fetch_now, lat, lon) or {}
    week = _lookups.lookup((*place, "week"), _fetch_week, lat, lon)
    return _on_day(week, days_out, lat, lon, target_date) if week and week["daily"] else {}


def _fetch_now(lat: float, lon: float) -> dict:
    data = _forecast(
        lat, lon, 1,
        current=("temperature_2m,apparent_temperature,relative_humidity_2m,"
                 "cloud_cover,precipitation,wind_speed_10m,wind_direction_10m,"
                 "weather_code,visibility"),
        daily="precipitation_probability_max",
    )
    cur = data.get("current", {})
    return _described(
        weather_code=int(cur.get("weather_code", 0) or 0),
        cloud_cover=round(cur.get("cloud_cover", 0) or 0),
        wind_kmh=cur.get("wind_speed_10m", 0) or 0,
        wind_dir=int(cur.get("wind_direction_10m", 0) or 0),
        temp_c=cur.get("temperature_2m"),
        feels_c=cur.get("apparent_temperature"),
        humidity=round(cur.get("relative_humidity_2m", 0) or 0),
        rain_prob=int((data.get("daily", {}).get("precipitation_probability_max") or [0])[0] or 0),
        visibility_m=cur.get("visibility"),
        is_live=True,
    )


def _fetch_week(lat: float, lon: float) -> dict:
    """Every day Open-Meteo forecasts, and their hours, asked for once however many
    of them are wanted: {"daily": ..., "hourly": ...}, in the place's own time."""
    data = _forecast(
        lat, lon, FORECAST_DAYS,
        daily=("weather_code,temperature_2m_max,temperature_2m_min,"
               "wind_speed_10m_max,wind_direction_10m_dominant,"
               "precipitation_probability_max"),
        hourly="cloud_cover,precipitation_probability,wind_speed_10m,weather_code,visibility",
    )
    return {"daily": data.get("daily") or {}, "hourly": data.get("hourly") or {}}


def _on_day(week: dict, days_out: int, lat: float, lon: float, day: date) -> dict:
    daily = week["daily"]

    def value(name):
        values = daily.get(name) or []
        return values[days_out] if days_out < len(values) else None

    weather_code = int(value("weather_code") or 0)
    tmax, tmin = value("temperature_2m_max"), value("temperature_2m_min")
    # The cloud while the sun is up, as the week's table gives it; a guess from the
    # day's weather when the hours are missing
    hours, mins = _hours_of(week["hourly"], day), get_sun_times(lat, lon, day).get("_mins", {})
    cloud = _daylight_cloud(hours, mins)
    described = _described(
        weather_code=weather_code,
        cloud_cover=cloud if cloud is not None else _WMO_CLOUD.get(weather_code, 60),
        wind_kmh=value("wind_speed_10m_max") or 0,
        wind_dir=int(value("wind_direction_10m_dominant") or 0),
        temp_c=round((tmax + tmin) / 2) if tmax is not None and tmin is not None else None,
        rain_prob=int(value("precipitation_probability_max") or 0),
    )
    # As good as its better golden hour, like the week's table: a wet afternoon
    # doesn't spoil a clear morning. The whole day's rating when the hours are missing
    outings = {part: _outing(_between(hours, start, end)) for part, start, end in _golden_hours(mins)}
    quality, part = _better(outings)
    if quality:
        described.update(photo_quality=quality, photo_part=part,
                         photo_parts={part: outing["quality"] for part, outing in outings.items() if outing})
    return described


def _described(weather_code: int, cloud_cover: int, wind_kmh: float, wind_dir: int, temp_c: float | None,
               rain_prob: int, feels_c: float | None = None, humidity: int | None = None,
               visibility_m: float | None = None, is_live: bool = False) -> dict:
    """The weather as the pages show it, from Open-Meteo's numbers."""
    wind_mph = round(wind_kmh / KM_PER_MILE)
    temp_f  = round(temp_c  * 9 / 5 + 32) if temp_c  is not None else None
    feels_f = round(feels_c * 9 / 5 + 32) if feels_c is not None else None
    vis_mi  = round(visibility_m / (KM_PER_MILE * 1000), 1) if visibility_m is not None else None

    return {
        "condition":      WMO_LABEL.get(weather_code, "Unknown"),
        "cloud_cover":    cloud_cover,
        "wind_mph":       wind_mph,
        "wind_direction": _wind_compass(wind_dir),
        "wind_degrees":   wind_dir,
        "temperature_f":  temp_f,
        "feels_like_f":   feels_f,
        "humidity":       humidity,
        "rain_prob":      rain_prob,
        "visibility_mi":  vis_mi,
        # Which of the others are worth showing
        "shows": {
            "wind":       wind_mph >= NOTABLE_WIND_MPH,
            "humidity":   humidity is not None and (humidity >= HUMID_PCT or humidity <= DRY_PCT),
            "visibility": vis_mi is not None and vis_mi < HAZY_MI,
            "feels_like": feels_f is not None and temp_f is not None and abs(feels_f - temp_f) >= FEELS_APART_F,
        },
        "weather_code":   weather_code,
        "photo_quality":  _photo_quality(cloud_cover, wind_mph, weather_code, rain_prob, visibility_m),
        "photo_part":     "",   # "morning" or "evening" when only that one is so good (_on_day)
        "is_live":        is_live,
        "insights":       generate_insights(cloud_cover, wind_mph, weather_code, rain_prob, visibility_m, temp_f),
    }


# ── The week: each forecast day's morning and evening, for the results page ──

_RANK = {"Poor": 0, "Fair": 1, "Good": 2, "Excellent": 3}


def _at(values, i):
    return values[i] if values and i < len(values) else None


def _hours_of(hourly: dict, day: date) -> list[dict]:
    """The day's forecast hours, each with when it starts (minutes past the place's
    midnight) and its values. Open-Meteo gives the chance of rain for the hour before
    each time, so an hour's own is the next one's; the rest are as the hour starts."""
    times, prefix = hourly.get("time") or [], day.isoformat()
    late = {"precipitation_probability": 1}
    names = [name for name in hourly if name != "time"]
    return [{"start": int(t[11:13]) * 60, **{name: _at(hourly[name], i + late.get(name, 0)) for name in names}}
            for i, t in enumerate(times) if t[:10] == prefix]


def _between(hours: list[dict], start: float | None, end: float | None) -> list[dict]:
    """The hours that overlap start to end (minutes past midnight)."""
    if start is None or end is None:
        return []
    return [h for h in hours if h["start"] < end and h["start"] + 60 > start]


def _known(hours: list[dict], name: str) -> list:
    return [h[name] for h in hours if h.get(name) is not None]


def _daylight_cloud(hours: list[dict], mins: dict) -> int | None:
    """The average cloud cover from sunrise to sunset."""
    cloud = _known(_between(hours, mins.get("sunrise"), mins.get("sunset")), "cloud_cover")
    return round(sum(cloud) / len(cloud)) if cloud else None


def _outing(hours: list[dict]) -> dict | None:
    """A morning or an evening: its highest chance of rain, and how good it looks for
    photos (_photo_quality, from its average cloud and its worst wind, weather and haze)."""
    rain, cloud = _known(hours, "precipitation_probability"), _known(hours, "cloud_cover")
    if not rain and not cloud:
        return None
    wind, codes, seen = _known(hours, "wind_speed_10m"), _known(hours, "weather_code"), _known(hours, "visibility")
    top_rain = round(max(rain)) if rain else None
    quality = _photo_quality(
        round(sum(cloud) / len(cloud)) if cloud else 50,
        round(max(wind) / KM_PER_MILE) if wind else 0,
        int(max(codes)) if codes else 0,
        top_rain or 0,
        min(seen) if seen else None,
    )
    return {"rain": top_rain, "quality": quality}


def _golden_hours(mins: dict) -> tuple:
    """The day's two outings and when they start and end: first light to the end of
    golden hour, and golden hour to last light."""
    return (("morning", mins.get("civil_dawn"), mins.get("golden_morning_end")),
            ("evening", mins.get("golden_evening_start"), mins.get("civil_dusk")))


def _better(outings: dict) -> tuple[str, str]:
    """The better outing's rating, and which it is when only one is that good.
    ("", "") when neither has a forecast."""
    rated = {part: outing["quality"] for part, outing in outings.items() if outing}
    if not rated:
        return "", ""
    top = max(rated.values(), key=_RANK.get)
    parts = [part for part, quality in rated.items() if quality == top]
    return top, parts[0] if len(parts) == 1 else ""


def _and(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def get_week(lat: float, lon: float, target_date: date) -> dict | None:
    """The forecast's days, for the table under the shoot's weather. None when the
    shoot day isn't one of them, or the forecast can't be had. Otherwise:

    {"days": [...], "line": the best day in words, "has_best"}, each day {"day", "words" ("Thu,
    Dec 31"), "short" ("Thu 31"), "name" ("Today", "Tomorrow", "Thursday"), "morning",
    "evening", "cloud", "low_f", "high_f", "is_shoot", "best", "best_part"}.

    morning: first light to the end of golden hour; evening: golden hour to last
    light. Each is {"rain": highest chance %, "quality"}, or None, with "morning_why"
    / "evening_why" saying why: "Over" (today), "No golden hour" or "No forecast".
    cloud: the average from sunrise to sunset. best: the days whose better outing
    beats some other day's; best_part: "morning" or "evening" when only that one does.
    """
    today = date.today()
    if not 0 <= (target_date - today).days < FORECAST_DAYS:
        return None
    week = _lookups.lookup((round(lat, 3), round(lon, 3), today, "week"), _fetch_week, lat, lon)
    if not week or not week["daily"].get("time"):
        return None
    daily, days = week["daily"], []
    for i, iso in enumerate(daily["time"]):
        day = date.fromisoformat(iso)
        sun = get_sun_times(lat, lon, day)
        mins, hours = sun.get("_mins", {}), _hours_of(week["hourly"], day)
        there = datetime.now(timezone.utc) + timedelta(hours=sun.get("_offset_h", 0))
        now = there.hour * 60 + there.minute if there.date() == day else (-1 if there.date() < day else 24 * 60)
        row = {"day": day, "words": f"{day:%a}, {day:%b} {day.day}", "short": f"{day:%a} {day.day}",
               "name": {0: "Today", 1: "Tomorrow"}.get((day - today).days, f"{day:%A}"),
               "cloud": _daylight_cloud(hours, mins), "is_shoot": day == target_date, "best": False, "best_part": ""}
        for part, start, end in _golden_hours(mins):
            outing, why = None, ""
            if start is None or end is None:
                why = "No golden hour"
            elif now >= end:
                why = "Over"
            else:
                outing = _outing(_between(hours, start, end))
                why = "" if outing else "No forecast"
            row[part], row[part + "_why"] = outing, why
        low, high = _at(daily.get("temperature_2m_min"), i), _at(daily.get("temperature_2m_max"), i)
        row["low_f"] = round(low * 9 / 5 + 32) if low is not None else None
        row["high_f"] = round(high * 9 / 5 + 32) if high is not None else None
        days.append(row)

    shoot = next((d for d in days if d["is_shoot"]), None)
    if shoot is None:
        return None
    rated = [_better({"morning": d["morning"], "evening": d["evening"]}) for d in days]
    scores = [_RANK[quality] if quality else None for quality, _ in rated]
    known = [s for s in scores if s is not None]
    if known and min(known) < max(known):
        for d, score, (_, part) in zip(days, scores, rated):
            d["best"] = score == max(known)
            d["best_part"] = part if d["best"] else ""
    best = [f"{d['name']} {d['best_part']}".strip().replace("Today ", "This ") for d in days if d["best"]]
    if shoot["best"]:
        line = "Your shoot day looks as good as any this week."
    elif best:
        line = f"{_and(best)} {'looks' if len(best) == 1 else 'look'} best for photos."
    else:
        line = "Every day looks much the same for photos." if len(known) > 1 else ""
    return {"days": days, "line": line, "has_best": bool(best)}
