"""How LeBird asks outside services: politely, and several at once.

Most of these services are free and run by small teams, and they ban apps
that ask too much or don't say who they are. So every request goes through
ask(), which names LeBird, keeps each service under its limit across all
visitors and workers, and leaves a service alone once it refuses.
core/tests/test_lookups.py fails if any other module asks one directly.

Pages that combine data from several services (the place profile, a
species' field guide) ask them in parallel. One slow or broken service
leaves only its own part empty; it never holds up or hides the rest.
"""
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import requests
from django.db import connections

from core.limits import DAY, HOUR, MINUTE, count, store

FAILURE_BACKOFF_SECONDS = 10 * 60

# How LeBird names itself to the free services it asks: the project's page,
# never a person's email
HEADERS = {"User-Agent": "BirdLens/1.0 (+https://github.com/AtomInSpace001/BirdLens)"}

# The most LeBird asks of a service in a minute, an hour and a day, for all its
# visitors together, shortest first. Open-Meteo's free service allows 600, 5,000
# and 10,000, and 300,000 a month. iNaturalist turns apps away at about 60 a
# minute and asks for at most 10,000 a day. The others publish no number, so
# these stay modest.
MOST = {
    "api.inaturalist.org": ((MINUTE, 50), (DAY, 9000)),
    "api.ebird.org": ((MINUTE, 60),),
    "api.open-meteo.com": ((MINUTE, 300), (HOUR, 4500), (DAY, 9000)),
    "en.wikipedia.org": ((MINUTE, 60),),
    "xeno-canto.org": ((MINUTE, 60),),
}
# Seconds between requests. Nominatim's policy: one a second at the very most,
# and an app that goes over is banned.
SECONDS_APART = {"nominatim.openstreetmap.org": 1}
_EVERY = {MINUTE: "a minute", HOUR: "an hour", DAY: "a day"}
MAX_WAIT = 4                        # longest a request waits for its turn

REFUSED = {403, 406, 418, 451}      # "not you": asking again is what gets an app banned
REFUSED_PAUSE = 3600                # doubled each time it refuses again, up to a day
BUSY_PAUSE = FAILURE_BACKOFF_SECONDS   # "too many requests", when it doesn't say how long

logger = logging.getLogger(__name__)


class ServiceError(Exception):
    """A service answered with an error, or with something unusable."""


class ServiceBusy(requests.RequestException):
    """Not asked: LeBird is at its limit for the service, or is leaving it alone."""


def ask(url: str, params: dict | None = None, headers: dict | None = None,
        timeout=(4, 10), stream: bool = False) -> requests.Response:
    """GET from an outside service. Raises requests.RequestException when it
    can't be reached, answers with an error, or (ServiceBusy) isn't to be
    asked just now."""
    host = urlsplit(url).hostname or ""
    _wait_turn(host)
    response = requests.get(url, params=params, headers={**HEADERS, **(headers or {})},
                            timeout=timeout, stream=stream)
    _heed(host, response)
    response.raise_for_status()
    return response


def _wait_turn(host: str) -> None:
    """Returns when the service may be asked; raises ServiceBusy if that's not
    soon. Counted in a cache that production shares between workers."""
    left_alone = store.get(f"left-alone:{host}")
    if left_alone and time.time() < left_alone["until"]:
        raise ServiceBusy(f"{host} is being left alone after it answered {left_alone['status']}")

    apart = SECONDS_APART.get(host)
    if apart:
        give_up = time.monotonic() + MAX_WAIT
        # Whoever adds the key has the turn, and it's gone once the gap has passed
        while not store.add(f"turn:{host}", True, timeout=apart):
            if time.monotonic() > give_up:
                raise ServiceBusy(f"{host} has too many requests waiting")
            time.sleep(0.1)

    for seconds, most in MOST.get(host, ()):
        asked = count(f"asked:{host}", seconds)
        if asked > most:
            limit = f"LeBird's limit of {most} requests {_EVERY[seconds]}"
            if asked == most + 1:
                logger.warning("%s: at %s", host, limit)
            raise ServiceBusy(f"{host} is at {limit}")


def _heed(host: str, response: requests.Response) -> None:
    """Leave a service alone when it says so: for as long as it asks, or
    longer each time it refuses LeBird outright."""
    status = response.status_code
    if status in REFUSED:
        times = (store.get(f"left-alone:{host}") or {}).get("times", 0) + 1
        pause = min(REFUSED_PAUSE * 2 ** (times - 1), DAY)
    elif status == 429 or (status == 503 and response.headers.get("Retry-After")):
        times = 0
        pause = min(max(_retry_after(response.headers.get("Retry-After")), 60), DAY)
    else:
        return
    store.set(f"left-alone:{host}", {"until": time.time() + pause, "status": status, "times": times}, 2 * DAY)
    logger.error("%s answered %s, so LeBird won't ask it again for %s minutes. It said: %s",
                 host, status, round(pause / 60), " ".join((response.text or "").split())[:300])


def _retry_after(value: str | None) -> float:
    """Seconds to wait from a Retry-After header: a number, or a date."""
    value = (value or "").strip()
    if value.isdigit():
        return int(value)
    try:
        return (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
    except (TypeError, ValueError):
        return BUSY_PAUSE


def get_json(url: str, params: dict | None = None, timeout=(4, 10)):
    """A service's JSON answer. Raises requests.RequestException when it can't
    be reached, and ServiceError when its answer is an error."""
    data = ask(url, params=params, timeout=timeout).json()
    if isinstance(data, dict) and data.get("error"):
        raise ServiceError(str(data["error"])[:200])
    return data


class LookupCache:
    """Answers kept by key, plus a pause after a failure.

    A lookup that raises is remembered as failed: for backoff seconds the
    same key answers None without asking again, so a service that is down
    isn't asked on every page view. Answers (None included, meaning "no
    data") are kept for ttl seconds, or for the life of the process.
    """

    def __init__(self, ttl: float | None = None, backoff: float = FAILURE_BACKOFF_SECONDS):
        self.ttl = ttl
        self.backoff = backoff
        self._answers: dict = {}
        self._failed_at: dict = {}

    def clear(self):
        self._answers.clear()
        self._failed_at.clear()

    def lookup(self, key, fn, *args):
        """fn(*args), or its kept answer; None if it failed recently."""
        now = time.monotonic()
        if key in self._answers:
            value, expires = self._answers[key]
            if expires is None or now < expires:
                return value
            del self._answers[key]
        failed = self._failed_at.get(key)
        if failed is not None and now - failed < self.backoff:
            return None
        try:
            value = fn(*args)
        except ServiceBusy:
            return None   # it wasn't asked, so there's no failure to remember
        except Exception as exc:
            # Without the address's query, which can hold a key
            logger.warning("Lookup %r failed: %s: %s", key, type(exc).__name__, re.sub(r"\?\S*", "?...", str(exc)))
            self._failed_at[key] = time.monotonic()
            return None
        expires = None if self.ttl is None else time.monotonic() + self.ttl
        self._answers[key] = (value, expires)
        self._failed_at.pop(key, None)
        return value


def _run_one(job):
    """job(), then close the database connection its thread opened to read the cache."""
    try:
        return job()
    finally:
        connections.close_all()


def run_all(jobs: dict, timeout: float, workers: int | None = None) -> dict:
    """Call every job (a function taking no arguments) at the same time, or
    at most workers at a time, to go easy on a service asked many times.

    Returns {name: answer}. A job that raises, or isn't done within timeout
    seconds, answers None; one already running may finish in the
    background, which fills its cache for next time.
    """
    pool = ThreadPoolExecutor(max_workers=max(min(len(jobs), workers or len(jobs)), 1))
    try:
        futures = {name: pool.submit(_run_one, job) for name, job in jobs.items()}
        wait(futures.values(), timeout=timeout)
        return {
            name: future.result() if future.done() and future.exception() is None else None
            for name, future in futures.items()
        }
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
