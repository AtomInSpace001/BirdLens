"""A trip as a calendar: an event for each morning and evening of its shoots,
written out as an iCalendar file (RFC 5545), which every calendar app reads.

The trip page offers the file to download, and a private link to the same thing
that a calendar app can subscribe to (users.views). Nothing here asks an
outside service: the times are worked out from the sun (birds.services.solar).
"""
import math
from datetime import UTC, datetime, timedelta

from birds.services.solar import get_sun_times
from core.dates import clock

REMINDER = "PT1H"         # an hour before each event
CHECK_AGAIN = "PT6H"      # how often to ask a subscribed calendar to look for changes
NOON = "solar_noon"


def trip_events(trip, trip_url: str) -> list[dict]:
    """The trip's outings in order of time: [{"uid", "start" and "end" (UTC),
    "summary", "place", "lat", "lon", "notes", "url"}]. A day on which it never
    gets dark, or light, has no such morning or evening."""
    events = []
    for shoot in trip.shoots.all():
        for day in shoot.days:
            sun = get_sun_times(shoot.lat, shoot.lon, day)
            for part in shoot.parts:
                window = _window(part, sun.get("_mins", {}))
                if window is None:
                    continue
                midnight = datetime(day.year, day.month, day.day, tzinfo=UTC) - timedelta(hours=sun["_offset_h"])
                start, end, light = window
                events.append({
                    # The same for good, so a newer copy replaces this one instead of adding to it
                    "uid": f"shoot-{shoot.pk}-{day:%Y%m%d}-{part}@lebird",
                    "start": midnight + timedelta(minutes=start),
                    "end": midnight + timedelta(minutes=end),
                    "summary": f"{part.title()} shoot: {shoot.short_name}",
                    "place": shoot.place_name,
                    "lat": shoot.lat,
                    "lon": shoot.lon,
                    "notes": f"{light}\nWithin {shoot.radius} mile{'' if shoot.radius == 1 else 's'}. Your plan: {trip_url}",
                    "url": trip_url,
                })
    return sorted(events, key=lambda e: e["start"])


def _window(part: str, mins: dict) -> tuple[int, int, str] | None:
    """(start, end, what the light does) of a morning, from first light to the end
    of golden hour, or an evening, from golden hour to last light. The times are
    minutes past the day's midnight, before 0 or past 1440 for a northern summer's.
    A sun that never climbs out of golden light has it until noon, and from noon."""
    if part == "morning":
        times = (("First light", "civil_dawn"), ("sunrise", "sunrise"), ("golden until", "golden_morning_end"))
        start, end = _first(mins, "civil_dawn", "sunrise"), _first(mins, "golden_morning_end", NOON)
    else:
        times = (("Golden from", "golden_evening_start"), ("sunset", "sunset"), ("dark by", "civil_dusk"))
        start, end = _first(mins, "golden_evening_start", NOON), _first(mins, "civil_dusk", "sunset")
    if start is None or end is None:
        return None
    if start > end:   # round midnight: the morning began the day before, or the evening ends the day after
        start, end = (start - 1440, end) if part == "morning" else (start, end + 1440)
    light = ", ".join(f"{name} {clock(mins[key])}" for name, key in times if mins.get(key) is not None)
    return _minute(start), _minute(end), f"{light[0].upper()}{light[1:]}."


def _first(mins: dict, *names) -> float | None:
    return next((mins[name] for name in names if mins.get(name) is not None), None)


def _minute(minutes: float) -> int:
    return math.floor(minutes + 0.5)   # as core.dates.clock rounds them


# ── The file ─────────────────────────────────────────────────────────────────

def ics(name: str, events: list[dict], made: datetime, version: int) -> str:
    """The events as an iCalendar file. version: higher for each later copy, so
    calendar apps know which of two to keep."""
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//LeBird//Trips//EN", "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
        f"NAME:{_text(name)}", f"X-WR-CALNAME:{_text(name)}",
        f"REFRESH-INTERVAL;VALUE=DURATION:{CHECK_AGAIN}", f"X-PUBLISHED-TTL:{CHECK_AGAIN}",
    ]
    for e in events:
        lines += [
            "BEGIN:VEVENT", f"UID:{e['uid']}", f"DTSTAMP:{_utc(made)}", f"SEQUENCE:{version}",
            f"DTSTART:{_utc(e['start'])}", f"DTEND:{_utc(e['end'])}",
            f"SUMMARY:{_text(e['summary'])}", f"LOCATION:{_text(e['place'])}", f"GEO:{e['lat']:.6f};{e['lon']:.6f}",
            f"DESCRIPTION:{_text(e['notes'])}", f"URL:{e['url']}",
            "BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{_text(e['summary'])}", f"TRIGGER:-{REMINDER}", "END:VALARM",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "".join(_folded(line) + "\r\n" for line in lines)


def _utc(moment: datetime) -> str:
    return f"{moment.astimezone(UTC):%Y%m%dT%H%M%SZ}"


def _text(words: str) -> str:
    """Text as the format wants it: its own punctuation escaped, and no control characters."""
    for character in "\\;,":
        words = words.replace(character, "\\" + character)
    return "".join(c for c in words.replace("\n", "\\n") if c.isprintable())


def _folded(line: str) -> str:
    """The line in pieces of at most 75 bytes, each after the first starting with a space."""
    pieces, piece, size = [], "", 0
    for character in line:
        width = len(character.encode())
        if size + width > 75:
            pieces.append(piece)
            piece, size = " ", 1
        piece += character
        size += width
    return "\r\n".join([*pieces, piece])
