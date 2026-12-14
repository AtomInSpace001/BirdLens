"""Dates and times in the words LeBird's pages use, and the weeks of its data."""
import math
from datetime import date


def iso_week(day: date) -> int:
    """The day's ISO week, 1 to 52: week 53 is folded into 52, as in the eBird data."""
    return min(day.isocalendar().week, 52)


def week_monday(year: int, wk: int) -> date:
    """Monday of ISO week wk (53 folds into 52)."""
    return date.fromisocalendar(year, min(wk, 52), 1)


def week_first_day(year: int, wk: int) -> date:
    """The day a week is named by: its Monday, or January 1 when week 1
    starts in late December (2026's week 1 starts December 29, 2025)."""
    return max(week_monday(year, wk), date(year, 1, 1))


def month_day(day: date) -> str:
    """"December 6"."""
    return f"{day.strftime('%B')} {day.day}"


def long_date(day: date) -> str:
    """"December 6, 2026"."""
    return f"{month_day(day)}, {day.year}"


def date_range(first: date, last: date) -> str:
    """ "December 19 to 21, 2026", "December 30, 2026 to January 2, 2027", or one day."""
    if first == last:
        return long_date(first)
    if first.year != last.year:
        return f"{long_date(first)} to {long_date(last)}"
    end = str(last.day) if first.month == last.month else month_day(last)
    return f"{month_day(first)} to {end}, {last.year}"


def part_of_month(day: date) -> str:
    """"early December", "mid-December" or "late December"."""
    month = day.strftime("%B")
    if day.day <= 10:
        return f"early {month}"
    if day.day <= 20:
        return f"mid-{month}"
    return f"late {month}"


def clock(minutes: float | None) -> str:
    """Minutes past midnight as "5:41 AM", to the nearest minute, as the
    results page's light ribbon shows them; a dash for None."""
    if minutes is None:
        return "—"
    h, m = divmod(math.floor(minutes + 0.5) % 1440, 60)
    return f"{h % 12 or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"
