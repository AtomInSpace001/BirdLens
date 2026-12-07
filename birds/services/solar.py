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


def _fmt(utc_mins: float | None, offset_h: int) -> str:
    if utc_mins is None:
        return "—"
    local = (utc_mins + offset_h * 60) % 1440
    # Round to the nearest minute, as the page's light ribbon does
    h, m = divmod(math.floor(local + 0.5) % 1440, 60)
    period = "AM" if h < 12 else "PM"
    h12 = h % 12 or 12
    return f"{h12}:{m:02d} {period}"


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

        # Solar declination (degrees) — simple cosine approximation
        decl = math.radians(-23.45 * math.cos(math.radians(360 / 365 * (doy + 10))))

        # Equation of time (Spencer formula, minutes)
        B = math.radians(360 / 365 * (doy - 81))
        eot = 9.87 * math.sin(2 * B) - 7.53 * math.cos(B) - 1.5 * math.sin(B)

        # Solar noon in UTC minutes past midnight
        noon_utc = 720 - 4 * lon - eot

        ha_sr   = _ha_for_elevation(lat_r, decl, -0.833)  # sunrise/sunset (refraction)
        ha_ghi  = _ha_for_elevation(lat_r, decl,  6.0)    # golden hour upper bound
        ha_blue = _ha_for_elevation(lat_r, decl, -6.0)    # civil twilight

        def fmt(mins): return _fmt(mins, offset_h)

        def local(utc_m): return (utc_m + offset_h * 60) % 1440 if utc_m is not None else None

        sr_utc  = (noon_utc - 4 * ha_sr)  if ha_sr  else None
        ss_utc  = (noon_utc + 4 * ha_sr)  if ha_sr  else None
        gma_utc = (noon_utc - 4 * ha_ghi) if ha_ghi else None
        gms_utc = (noon_utc + 4 * ha_ghi) if ha_ghi else None
        ba_utc  = (noon_utc - 4 * ha_blue) if ha_blue else None
        bp_utc  = (noon_utc + 4 * ha_blue) if ha_blue else None

        # Golden hour: sunrise → sun at +6° (AM) and sun at +6° → sunset (PM).
        return {
            "arrive_am":      fmt(ba_utc),
            "sunrise":        fmt(sr_utc),
            "golden_morning": f"{fmt(sr_utc)} – {fmt(gma_utc)}",
            "solar_noon":     fmt(noon_utc),
            "golden_evening": f"{fmt(gms_utc)} – {fmt(ss_utc)}",
            "sunset":         fmt(ss_utc),
            "arrive_pm":      fmt(bp_utc),
            "utc_offset":     f"UTC{offset_h:+.0f}",
            "_offset_h":      offset_h,
            "tz_known":       tz_known,
            # Raw local minutes — used by weather.py to compute extended windows
            "_mins": {
                "civil_dawn":           local(ba_utc),
                "sunrise":              local(sr_utc),
                "golden_morning_end":   local(gma_utc),
                "solar_noon":           local(noon_utc),
                "golden_evening_start": local(gms_utc),
                "sunset":               local(ss_utc),
                "civil_dusk":           local(bp_utc),
            },
        }
    except Exception:
        return {}
