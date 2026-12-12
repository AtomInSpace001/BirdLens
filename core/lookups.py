"""Ask several outside services at once, each with its own cache and backoff.

Pages that combine data from several services (the place profile, a
species' field guide) ask them in parallel. One slow or broken service
leaves only its own part empty; it never holds up or hides the rest.
"""
import logging
import time
from concurrent.futures import ThreadPoolExecutor, wait

import requests

FAILURE_BACKOFF_SECONDS = 10 * 60

# How LeBird names itself to the free services it asks: the project's page,
# never a person's email
HEADERS = {"User-Agent": "BirdLens/1.0 (+https://github.com/AtomInSpace001/BirdLens)"}

logger = logging.getLogger(__name__)


class ServiceError(Exception):
    """A service answered with an error, or with something unusable."""


def get_json(url: str, params: dict | None = None, timeout=(4, 10)):
    """A service's JSON answer. Raises requests.RequestException when it can't
    be reached, and ServiceError when its answer is an error."""
    response = requests.get(url, params=params, headers=HEADERS, timeout=timeout)
    response.raise_for_status()
    data = response.json()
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
        except Exception as exc:
            logger.warning("Lookup %r failed: %s: %s", key, type(exc).__name__, exc)
            self._failed_at[key] = time.monotonic()
            return None
        expires = None if self.ttl is None else time.monotonic() + self.ttl
        self._answers[key] = (value, expires)
        self._failed_at.pop(key, None)
        return value


def run_all(jobs: dict, timeout: float, workers: int | None = None) -> dict:
    """Call every job (a function taking no arguments) at the same time, or
    at most workers at a time, to go easy on a service asked many times.

    Returns {name: answer}. A job that raises, or isn't done within timeout
    seconds, answers None; one already running may finish in the
    background, which fills its cache for next time.
    """
    pool = ThreadPoolExecutor(max_workers=max(min(len(jobs), workers or len(jobs)), 1))
    try:
        futures = {name: pool.submit(job) for name, job in jobs.items()}
        wait(futures.values(), timeout=timeout)
        return {
            name: future.result() if future.done() and future.exception() is None else None
            for name, future in futures.items()
        }
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
