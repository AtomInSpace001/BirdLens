"""A ceiling on what LeBird sends in a month (settings.LEBIRD_MONTHLY_GB), for a host that
charges by the amount and can't stop at one. Azure gives 100 GB a month.

Most of it is Photo ID's model, 194 MB for each new browser. So that stops first, at four
fifths of the ceiling: the server can still identify the photos. At the ceiling, everything
stops until the next month. The owner is emailed at half, and at both of those
(core/alerts.py). One visitor can take a twenty-fifth of it an hour, enough for a club on
one wifi.

Each worker adds up what it sends, and writes that to the shared counts (core/limits.py)
20 MB at a time. So a page costs nothing extra, and most visitors' addresses are never
written down.
"""
import logging
import threading
import time
from collections import Counter

from django.conf import settings
from django.core.exceptions import MiddlewareNotUsed
from django.db import Error
from django.http import HttpResponse
from django.template.loader import render_to_string

from core.limits import DAY, HOUR, add, came_from, count, store, wants_page

STEP = 20 * 10 ** 6
MODEL_SHARE = 0.8
VISITOR_SHARE = 1 / 25

MARKS = (   # what the owner is told as each share of the month's has gone
    (0.5, "LeBird has sent half of the %(most)g GB it may send this month (LEBIRD_MONTHLY_GB)."),
    (MODEL_SHARE, "LeBird has sent %(gone).0f of the %(most)g GB it may send this month, so Photo ID's model "
                  "won't go to new browsers until %(back)s."),
    (1, "LeBird has sent all of the %(most)g GB it may send this month, so every page is off until %(back)s. "
        "To bring them back sooner, raise LEBIRD_MONTHLY_GB."),
)

logger = logging.getLogger(__name__)


def ceiling() -> float:
    return settings.LEBIRD_MONTHLY_GB * 10 ** 9


def _this_month() -> str:
    return time.strftime("sent:%Y-%m", time.gmtime(time.time()))


def back_on() -> str:
    """The first day of next month, which counts from nothing: "January 1"."""
    month = time.gmtime(time.time()).tm_mon
    return time.strftime("%B 1", (2000, month % 12 + 1, 1, 0, 0, 0, 0, 1, 0))


def model_can_go() -> bool:
    """Whether Photo ID's model can still go to new browsers this month."""
    return not ceiling() or store.get(_this_month(), 0) < ceiling() * MODEL_SHARE


def _size(request, response) -> int:
    if request.method == "HEAD" or response.status_code in (204, 304):
        return 0   # these have no body
    return int(response.headers.get("Content-Length") or 0)   # on every page and file


def _refuse(request, status: int, wait: int, **said):
    """A page for someone opening one, and next to nothing for a script, which may well be
    what used it all up."""
    response = HttpResponse(render_to_string("resting.html", said) if wants_page(request) else "", status=status)
    response["Retry-After"] = str(wait)
    response["Cache-Control"] = "no-store"
    response._has_been_logged = True   # or Django would log each one as an error, and those are emailed
    return response


class MonthlyCeiling:
    def __init__(self, get_response):
        if not ceiling():
            raise MiddlewareNotUsed
        self.get_response = get_response
        self._lock = threading.Lock()
        self._month = self._hour = None

    def __call__(self, request):
        # Without a warning, as the host's own requests as LeBird starts come through no proxy
        who = came_from(request, warn=False)
        self._turn_over()
        if self._full:
            return _refuse(request, 503, DAY, back=back_on())
        if who in self._had_their_share:
            wait = int(HOUR - time.time() % HOUR) + 1
            return _refuse(request, 429, wait, minutes=max(1, round(wait / 60)))
        response = self.get_response(request)
        self._sent(who, _size(request, response))
        return response

    def _turn_over(self):
        """As this worker starts, and as each hour and month does."""
        month, hour = _this_month(), int(time.time() // HOUR)
        with self._lock:
            if hour != self._hour:
                self._hour, self._visitors, self._had_their_share = hour, Counter(), set()
            if month != self._month:
                self._month, self._unwritten, self._full = month, 0, False
                try:
                    self._full = store.get(month, 0) >= ceiling()
                except Error:
                    pass   # the next step will tell

    def _sent(self, who: str, size: int):
        with self._lock:
            self._unwritten += size
            self._visitors[who] += size
            ours = theirs = 0
            if self._unwritten >= STEP:
                ours, self._unwritten = self._unwritten, 0
            if self._visitors[who] >= STEP:
                theirs = self._visitors.pop(who)
        try:
            if ours:
                total = add(self._month, ours, 32 * DAY)
                self._full = total >= ceiling()
                self._tell(total - ours, total)
            if theirs and count(f"sent:{who}", HOUR, theirs) >= ceiling() * VISITOR_SHARE:
                self._had_their_share.add(who)
        except Error as error:   # no page should break for this: these 20 MB go uncounted
            logger.warning("What LeBird sent couldn't be counted: %s", type(error).__name__)

    def _tell(self, before: int, total: int):
        for share, words in MARKS:
            if before < ceiling() * share <= total:   # so only one worker says it, once a month
                logger.error(words, {"gone": total / 10 ** 9, "most": settings.LEBIRD_MONTHLY_GB, "back": back_on()})
