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
import math
import time as _time
import requests
from datetime import date

_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

_CACHE_TTL = 900  # 15 minutes
FORECAST_DAYS = 7  # Open-Meteo forecasts today plus the next 6 days

WINDY_MPH = 18        # at or above this, birds stay in cover (rated Poor)
RAIN_LIKELY_PCT = 50  # chance of rain at which a shower is more likely than not
_weather_cache: dict = {}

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

WMO_ICON = {
    0: "☀️", 1: "🌤️", 2: "⛅", 3: "☁️",
    45: "🌫️", 48: "🌫️",
    51: "🌦️", 53: "🌦️", 55: "🌧️",
    61: "🌧️", 63: "🌧️", 65: "🌧️",
    71: "🌨️", 73: "🌨️", 75: "🌨️", 77: "🌨️",
    80: "🌦️", 81: "🌧️", 82: "🌧️",
    85: "🌨️", 86: "🌨️",
    95: "⛈️", 96: "⛈️", 99: "⛈️",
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
                   rain_prob: int = 0, visibility_m: float | None = None) -> tuple:
    """Return (quality_label, hex_color, tip, emoji).

    Excellent: wind <8 mph, rain <15%, cloud 20-70%, visibility >8 km
    Good:      wind <12 mph, rain <30%
    Fair:      wind <18 mph
    Poor:      heavy rain, wind >=18 mph, or very poor visibility
    """
    if weather_code >= 95:
        return "Poor", "#dc2626", "Thunderstorms — stay home", "🔴"
    if weather_code in (61, 63, 65, 80, 81, 82):
        return "Poor", "#dc2626", "Rain — birds sheltering, camera at risk", "🔴"
    if visibility_m is not None and visibility_m < 1500:
        return "Poor", "#dc2626", "Very poor visibility — photography not viable", "🔴"
    if wind_mph >= WINDY_MPH:
        return "Poor", "#dc2626", "Strong winds — birds grounded and sheltering", "🔴"

    vis_ok = visibility_m is None or visibility_m >= 8000
    if wind_mph < 8 and rain_prob < 15 and 20 <= cloud_cover <= 70 and vis_ok:
        return "Excellent", "#16a34a", "Excellent soft lighting for bird photography", "🟢"

    if wind_mph < 12 and rain_prob < 30:
        return "Good", "#0284c7", "Good conditions — prioritise golden hour for warmest light", "🟡"

    return "Fair", "#d97706", "Fair conditions — some limitations for photography", "🟠"


def generate_insights(cloud_cover: int, wind_mph: float, weather_code: int,
                      rain_prob: int, visibility_m: float | None = None,
                      temp_f: int | None = None) -> list[str]:
    """Return up to 3 short photographer-focused condition insights."""
    msgs: list[str] = []

    # Lighting
    if weather_code >= 61:
        msgs.append("Rain limits bird activity and puts camera gear at risk.")
    elif 20 <= cloud_cover <= 50:
        msgs.append("Partly cloudy skies provide balanced, flattering light for bird portraits.")
    elif 50 < cloud_cover <= 70:
        msgs.append("Soft overcast — even exposure across plumage with no blown highlights.")
    elif cloud_cover < 20:
        msgs.append("Clear sky — shoot during golden hour; midday light will blow out white plumage.")
    else:
        msgs.append("Heavy overcast — flat even light all day; boost ISO for birds in flight.")

    # Wind
    if wind_mph >= 18:
        msgs.append("Strong winds will push birds into dense cover — expect reduced activity.")
    elif wind_mph >= 12:
        msgs.append("Moderate wind — small perched birds will be restless and harder to frame.")
    elif wind_mph < 5:
        msgs.append("Calm winds — ideal for long-lens stability and sharp bird portraits.")

    # Rain
    if rain_prob >= 50:
        msgs.append(f"Rain likely ({rain_prob}%) — birds will shelter; keep rain cover on your gear.")
    elif rain_prob >= 25:
        msgs.append(f"Rain possible ({rain_prob}%) — have a dry bag and lens cloth ready.")
    elif rain_prob >= 15:
        msgs.append(f"Small rain chance ({rain_prob}%) — worth monitoring before heading out.")

    # Heat shimmer
    if temp_f is not None and temp_f >= 92 and cloud_cover < 25:
        msgs.append("High heat with clear sky can cause shimmer that softens distant subjects.")

    # Visibility
    if visibility_m is not None and visibility_m < 5000:
        msgs.append("Reduced visibility will limit background separation and subject clarity.")

    return msgs[:3]


def _shooting_window(cloud_cover: int, weather_code: int) -> str:
    if weather_code >= 61:
        return "Not recommended today"
    if weather_code in (45, 48):
        return "Foggy — wait for clearing"
    if 40 <= cloud_cover <= 92:
        return "All day — soft light throughout"
    if cloud_cover < 20:
        return "Golden hour only (first/last ~45 min of light)"
    return "Golden hour preferred"


def _fmt_m(mins: float | None) -> str:
    if mins is None:
        return "—"
    # Round to the nearest minute, as the page's light ribbon does
    h, m = divmod(math.floor(mins + 0.5) % 1440, 60)
    period = "AM" if h < 12 else "PM"
    h12 = h % 12 or 12
    return f"{h12}:{m:02d} {period}"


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
      likely shower: lead with a warning and demote the windows, so the list
      never shows "best" times on a day rated poor for photography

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
        return [{"label": "Marginal", "time_range": _fmt_m(sr) + " onward", "priority": 0,
                 "note": "Drizzle — protect lens, birds less active"}]
    if weather_code in (45, 48):
        return [{"label": "Wait for clearing", "time_range": "Post-fog", "priority": 0,
                 "note": "Fog limits autofocus range and background separation"}]
    if weather_code in (71, 73, 75, 77, 85, 86):
        return [{"label": "Marginal", "time_range": _fmt_m(sr) + " – " + _fmt_m(ss), "priority": 0,
                 "note": "Snow — birds active at feeders; protect gear"}]

    suggestions = []

    if cloud_cover < 20:
        am_end = _fmt_m(gm)
        pm_start = _fmt_m(ge)
        suggestions.append({
            "label": "Prime AM",
            "time_range": f"{_fmt_m(sr)} – {am_end}",
            "priority": 1,
            "note": "Golden low-angle light; soft shadows, warm tones on plumage",
        })
        suggestions.append({
            "label": "Prime PM",
            "time_range": f"{pm_start} – {_fmt_m(ss)}",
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
        am_end_ext = _fmt_m((gm + ext) if gm is not None else None)
        pm_start_ext = _fmt_m((ge - ext) if ge is not None else None)
        suggestions.append({
            "label": "Best AM",
            "time_range": f"{_fmt_m(sr)} – {am_end_ext}",
            "priority": 1,
            "note": "Warm light softened by cloud — better feather texture than full sun",
        })
        suggestions.append({
            "label": "Best PM",
            "time_range": f"{pm_start_ext} – {_fmt_m(ss)}",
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
            "time_range": f"{_fmt_m(sr)} – {_fmt_m(ss)}",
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
            "time_range": f"{_fmt_m(sr)} – {_fmt_m(ss)}",
            "priority": 2,
            "note": "Flat even light — raise ISO (3200+) to keep 1/1000s+ shutter for flight shots",
        })

    warnings = []
    if wind_mph >= WINDY_MPH:
        warnings.append({
            "label": "Windy",
            "time_range": f"{round(wind_mph)} mph winds",
            "priority": 0,
            "note": "Strong wind keeps birds in cover and shakes long lenses — expect little activity",
        })
    if rain_prob >= RAIN_LIKELY_PCT:
        warnings.append({
            "label": "Rain likely",
            "time_range": f"{rain_prob}% chance",
            "priority": 0,
            "note": "Birds shelter during showers — bring a rain cover for your gear",
        })
    if warnings:
        for s in suggestions:
            if s["priority"] == 1:
                s["priority"] = 2
        return warnings + suggestions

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
            "time_range": f"{_fmt_m(sr)} – {_fmt_m(gm)}",
            "priority": 1,
            "note": "Low, warm light on plumage, and birds are most active after dawn",
        },
        {
            "label": "Evening golden hour",
            "time_range": f"{_fmt_m(ge)} – {_fmt_m(ss)}",
            "priority": 1,
            "note": "Warm side light as birds feed before roosting",
        },
    ]


def get_weather(lat: float, lon: float, target_date: date) -> dict:
    """
    Fetch photographer-focused weather from Open-Meteo for the given location/date.
    Results cached for 15 minutes to avoid redundant API calls.
    """
    cache_key = f"{round(lat, 3)},{round(lon, 3)},{target_date}"
    now_ts = _time.monotonic()
    cached = _weather_cache.get(cache_key)
    if cached and (now_ts - cached[1]) < _CACHE_TTL:
        return cached[0]

    today = date.today()
    days_out = (target_date - today).days
    if days_out < 0 or days_out >= FORECAST_DAYS:
        return {}

    try:
        if days_out == 0:
            resp = requests.get(
                _FORECAST_URL,
                params={
                    "latitude":  lat,
                    "longitude": lon,
                    "current": (
                        "temperature_2m,apparent_temperature,relative_humidity_2m,"
                        "cloud_cover,precipitation,wind_speed_10m,wind_direction_10m,"
                        "weather_code,visibility"
                    ),
                    "daily":    "precipitation_probability_max",
                    "timezone": "auto",
                    "forecast_days": 1,
                },
                timeout=6,
            )
            resp.raise_for_status()
            data = resp.json()
            cur = data.get("current", {})

            cloud_cover  = round(cur.get("cloud_cover", 0) or 0)
            wind_mph     = round((cur.get("wind_speed_10m", 0) or 0) / 1.60934)
            wind_dir     = int(cur.get("wind_direction_10m", 0) or 0)
            weather_code = int(cur.get("weather_code", 0) or 0)
            temp_c       = cur.get("temperature_2m")
            feels_c      = cur.get("apparent_temperature")
            humidity     = round(cur.get("relative_humidity_2m", 0) or 0)
            visibility_m = cur.get("visibility")

            daily     = data.get("daily", {})
            rain_prob = int(((daily.get("precipitation_probability_max") or [0])[0] or 0))
            is_live   = True

        else:
            resp = requests.get(
                _FORECAST_URL,
                params={
                    "latitude":  lat,
                    "longitude": lon,
                    "daily": (
                        "weather_code,temperature_2m_max,temperature_2m_min,"
                        "wind_speed_10m_max,wind_direction_10m_dominant,"
                        "precipitation_probability_max"
                    ),
                    "timezone": "auto",
                    "forecast_days": days_out + 1,
                },
                timeout=6,
            )
            resp.raise_for_status()
            data  = resp.json()
            daily = data.get("daily", {})

            weather_code = int((daily.get("weather_code") or [0])[days_out] or 0)
            wind_mph     = round(((daily.get("wind_speed_10m_max") or [0])[days_out] or 0) / 1.60934)
            wind_dir     = int((daily.get("wind_direction_10m_dominant") or [0])[days_out] or 0)
            tmax         = (daily.get("temperature_2m_max") or [None])[days_out]
            tmin         = (daily.get("temperature_2m_min") or [None])[days_out]
            temp_c       = round((tmax + tmin) / 2) if tmax is not None and tmin is not None else None
            feels_c      = None
            humidity     = None
            cloud_cover  = _WMO_CLOUD.get(weather_code, 60)
            rain_prob    = int((daily.get("precipitation_probability_max") or [0])[days_out] or 0)
            visibility_m = None
            is_live      = False

    except Exception:
        return {}

    quality, color, tip, emoji = _photo_quality(
        cloud_cover, wind_mph, weather_code, rain_prob, visibility_m
    )

    temp_f  = round(temp_c  * 9 / 5 + 32) if temp_c  is not None else None
    feels_f = round(feels_c * 9 / 5 + 32) if feels_c is not None else None
    vis_mi  = round(visibility_m / 1609.34, 1) if visibility_m is not None else None

    insights = generate_insights(
        cloud_cover, wind_mph, weather_code, rain_prob, visibility_m, temp_f
    )

    result = {
        "condition":      WMO_LABEL.get(weather_code, "Unknown"),
        "icon":           WMO_ICON.get(weather_code, "🌡️"),
        "cloud_cover":    cloud_cover,
        "wind_mph":       wind_mph,
        "wind_direction": _wind_compass(wind_dir),
        "temperature_f":  temp_f,
        "feels_like_f":   feels_f,
        "humidity":       humidity,
        "rain_prob":      rain_prob,
        "visibility_mi":  vis_mi,
        "weather_code":   weather_code,
        "photo_quality":  quality,
        "quality_color":  color,
        "quality_emoji":  emoji,
        "photo_tip":      tip,
        "shoot_window":   _shooting_window(cloud_cover, weather_code),
        "is_live":        is_live,
        "insights":       insights,
    }

    _weather_cache[cache_key] = (result, now_ts)
    return result
