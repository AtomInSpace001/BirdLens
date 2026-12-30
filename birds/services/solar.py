"""
Sunrise/sunset and golden hour calculator — pure Python, no external dependencies.
Uses the formulas of NOAA's solar calculator (Meeus, Astronomical Algorithms),
worked out at the moment of each sunrise or sunset rather than once a day. Within
a minute or so of published times, for a flat horizon and ordinary air.

Elevation thresholds used:
  -6.0°  civil twilight — sky brightens, usable for manual-focus/tripod setup
  -0.833° sunrise/sunset — sun at horizon (with refraction correction)
  +6.0°  golden hour upper — warm low-angle light ends; enough light for
          autofocus and 1/1000s+ shutter speeds throughout this window

Golden hour is therefore sunrise→+6° (AM) and +6°→sunset (PM), matching the
window where cameras can reliably capture sharp, well-lit bird shots with warm
directional light. Civil twilight ("Arrive by") is shown separately as the
earliest practical time to arrive and set up equipment.
"""
import math
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from core.dates import clock

try:
    from timezonefinder import TimezoneFinder
    _tf = TimezoneFinder()
except Exception:
    _tf = None


J2000 = date(2000, 1, 1).toordinal() + 0.5   # noon on January 1, 2000 (UTC), which the formulas count from


def _local_timezone(lat: float, lon: float) -> ZoneInfo | None:
    """The IANA time zone at lat/lon, or None if timezonefinder is missing or finds none."""
    if _tf is None:
        return None
    tz_name = _tf.timezone_at(lat=lat, lng=lon)
    return ZoneInfo(tz_name) if tz_name else None


def now_at(lat: float, lon: float) -> datetime:
    """The time it is there. Its day is the place's today, which the server's isn't always:
    an evening in Seattle is already tomorrow in UTC."""
    now, tz = datetime.now(timezone.utc), _local_timezone(lat, lon)
    return now.astimezone(tz) if tz else now + timedelta(hours=round(lon / 15))


def _utc_offset_hours(lat: float, lon: float, target_date: date) -> float:
    """Return the true UTC offset (hours, including DST) for lat/lon on target_date.
    Falls back to longitude-based estimate if the time zone is unknown."""
    tz = _local_timezone(lat, lon)
    if tz is not None:
        dt = datetime(target_date.year, target_date.month, target_date.day, 12, 0, tzinfo=tz)
        return dt.utcoffset().total_seconds() / 3600
    return round(lon / 15)


def _sun_at(day: date, utc_minutes: float = 720) -> tuple[float, float]:
    """The sun's declination (radians) and the equation of time (minutes a sundial
    runs ahead of the clock) at a moment: so many minutes past the day's UTC midnight."""
    centuries = (day.toordinal() - J2000 + utc_minutes / 1440) / 36525
    mean_longitude = math.radians((280.46646 + centuries * (36000.76983 + centuries * 0.0003032)) % 360)
    anomaly = math.radians(357.52911 + centuries * (35999.05029 - 0.0001537 * centuries))
    eccentricity = 0.016708634 - centuries * (0.000042037 + 0.0000001267 * centuries)
    centre = (math.sin(anomaly) * (1.914602 - centuries * (0.004817 + 0.000014 * centuries))
              + math.sin(2 * anomaly) * (0.019993 - 0.000101 * centuries) + math.sin(3 * anomaly) * 0.000289)
    node = math.radians(125.04 - 1934.136 * centuries)
    longitude = mean_longitude + math.radians(centre - 0.00569 - 0.00478 * math.sin(node))
    tilt = math.radians(23.4392911 - centuries * 0.0130042 + 0.00256 * math.cos(node))
    declination = math.asin(math.sin(tilt) * math.sin(longitude))
    y = math.tan(tilt / 2) ** 2
    ahead = (y * math.sin(2 * mean_longitude) - 2 * eccentricity * math.sin(anomaly)
             + 4 * eccentricity * y * math.sin(anomaly) * math.cos(2 * mean_longitude)
             - 0.5 * y * y * math.sin(4 * mean_longitude) - 1.25 * eccentricity ** 2 * math.sin(2 * anomaly))
    return declination, 4 * math.degrees(ahead)


def _noon(lon: float, day: date) -> float:
    """When the sun is highest, in minutes past the day's UTC midnight."""
    return 720 - 4 * lon - _sun_at(day, 720 - 4 * lon)[1]


def _when_at(degrees_up: float, way: int, lat: float, lon: float, day: date) -> float | None:
    """When the sun is this high, before noon (way -1) or after it (1), in minutes
    past the day's UTC midnight. None if it never is that day."""
    lat_r, up = math.radians(lat), math.sin(math.radians(degrees_up))
    moment = _noon(lon, day)
    for _ in range(4):   # where the sun is depends on the time, which depends on where it is
        declination, ahead = _sun_at(day, moment)
        cos_angle = (up - math.sin(lat_r) * math.sin(declination)) / (math.cos(lat_r) * math.cos(declination))
        if abs(cos_angle) > 1:
            return None
        moment = 720 - 4 * lon - ahead + way * 4 * math.degrees(math.acos(cos_angle))
    return moment


def get_sun_directions(lat: float, day: date) -> tuple[float, float] | None:
    """Which way the low sun is halfway through the morning's golden hour and
    the evening's, in degrees clockwise from north. None where it never is:
    in a polar night, or a summer with no sunset."""
    lat_r, decl = math.radians(lat), _sun_at(day)[0]
    for degrees_up in (3.0, -0.833):   # in an Alaskan winter it hardly gets above the horizon
        up = math.radians(degrees_up)
        cos_direction = (math.sin(decl) - math.sin(lat_r) * math.sin(up)) / (math.cos(lat_r) * math.cos(up))
        if abs(cos_direction) <= 1:
            morning = math.degrees(math.acos(cos_direction))
            return morning, 360 - morning
    return None


def get_sun_times(lat: float, lon: float, target_date: date) -> dict:
    """
    Returns photographer-oriented sun times for the given location and date,
    in the place's local time including daylight saving (via timezonefinder;
    falls back to a longitude estimate if the time zone can't be found).
    """
    try:
        offset_h = _utc_offset_hours(lat, lon, target_date)
        # True when the offset came from the real time zone, so it includes DST
        tz_known = _local_timezone(lat, lon) is not None

        def both_ways(degrees_up):
            """Local minutes past midnight when the sun is this high, morning and evening."""
            found = [_when_at(degrees_up, way, lat, lon, target_date) for way in (-1, 1)]
            if None in found:
                return None, None
            return tuple((utc + offset_h * 60) % 1440 for utc in found)

        dawn, dusk = both_ways(-6.0)          # civil twilight
        sunrise, sunset = both_ways(-0.833)   # at the horizon, with refraction
        # Golden hour: sunrise → sun at +6° (AM) and sun at +6° → sunset (PM).
        golden_end, golden_start = both_ways(6.0)

        return {
            "golden_morning": f"{clock(sunrise)} – {clock(golden_end)}",
            "golden_evening": f"{clock(golden_start)} – {clock(sunset)}",
            "utc_offset":     f"UTC{offset_h:+.0f}",
            "_offset_h":      offset_h,
            "tz_known":       tz_known,
            # Local minutes past midnight, for the light ribbon and weather.py's windows
            "_mins": {
                "civil_dawn":           dawn,
                "sunrise":              sunrise,
                "golden_morning_end":   golden_end,
                "solar_noon":           (_noon(lon, target_date) + offset_h * 60) % 1440,
                "golden_evening_start": golden_start,
                "sunset":               sunset,
                "civil_dusk":           dusk,
            },
        }
    except Exception:
        return {}
