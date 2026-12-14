"""
Sunrise/sunset and golden hour calculator — pure Python, no external dependencies.
Uses the NOAA simplified solar position algorithm (accurate to ~1-2 minutes
for latitudes between 60°S and 60°N).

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
from datetime import date, datetime
from zoneinfo import ZoneInfo

from core.dates import clock

try:
    from timezonefinder import TimezoneFinder
    _tf = TimezoneFinder()
except Exception:
    _tf = None


def _local_timezone(lat: float, lon: float) -> ZoneInfo | None:
    """The IANA time zone at lat/lon, or None if timezonefinder is missing or finds none."""
    if _tf is None:
        return None
    tz_name = _tf.timezone_at(lat=lat, lng=lon)
    return ZoneInfo(tz_name) if tz_name else None


def _utc_offset_hours(lat: float, lon: float, target_date: date) -> float:
    """Return the true UTC offset (hours, including DST) for lat/lon on target_date.
    Falls back to longitude-based estimate if the time zone is unknown."""
    tz = _local_timezone(lat, lon)
    if tz is not None:
        dt = datetime(target_date.year, target_date.month, target_date.day, 12, 0, tzinfo=tz)
        return dt.utcoffset().total_seconds() / 3600
    return round(lon / 15)


def _ha_for_elevation(lat_r: float, decl: float, elev_deg: float) -> float | None:
    """Hour angle (degrees) for the given solar elevation. Returns None if sun never reaches it."""
    cos_ha = (
        math.sin(math.radians(elev_deg)) - math.sin(lat_r) * math.sin(decl)
    ) / (math.cos(lat_r) * math.cos(decl))
    if abs(cos_ha) > 1.0:
        return None
    return math.degrees(math.acos(cos_ha))


def _declination(day: date) -> float:
    """The sun's declination in radians, by a simple cosine approximation."""
    return math.radians(-23.45 * math.cos(math.radians(360 / 365 * (day.timetuple().tm_yday + 10))))


def get_sun_directions(lat: float, day: date) -> tuple[float, float] | None:
    """Which way the low sun is halfway through the morning's golden hour and
    the evening's, in degrees clockwise from north. None where it never is:
    in a polar night, or a summer with no sunset."""
    lat_r, decl = math.radians(lat), _declination(day)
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
        doy = target_date.timetuple().tm_yday
        lat_r = math.radians(lat)
        offset_h = _utc_offset_hours(lat, lon, target_date)
        # True when the offset came from the real time zone, so it includes DST
        tz_known = _local_timezone(lat, lon) is not None

        decl = _declination(target_date)

        # Equation of time (Spencer formula, minutes)
        B = math.radians(360 / 365 * (doy - 81))
        eot = 9.87 * math.sin(2 * B) - 7.53 * math.cos(B) - 1.5 * math.sin(B)

        # Solar noon in UTC minutes past midnight
        noon_utc = 720 - 4 * lon - eot

        ha_sr   = _ha_for_elevation(lat_r, decl, -0.833)  # sunrise/sunset (refraction)
        ha_ghi  = _ha_for_elevation(lat_r, decl,  6.0)    # golden hour upper bound
        ha_blue = _ha_for_elevation(lat_r, decl, -6.0)    # civil twilight

        def around_noon(hour_angle):
            """Local minutes past midnight when the sun is at this angle, morning and evening."""
            if not hour_angle:
                return None, None
            return tuple((noon_utc + way * 4 * hour_angle + offset_h * 60) % 1440 for way in (-1, 1))

        dawn, dusk = around_noon(ha_blue)
        sunrise, sunset = around_noon(ha_sr)
        # Golden hour: sunrise → sun at +6° (AM) and sun at +6° → sunset (PM).
        golden_end, golden_start = around_noon(ha_ghi)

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
                "solar_noon":           (noon_utc + offset_h * 60) % 1440,
                "golden_evening_start": golden_start,
                "sunset":               sunset,
                "civil_dusk":           dusk,
            },
        }
    except Exception:
        return {}
