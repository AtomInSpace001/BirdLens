"""
eBird taxonomy cache: common name → scientific name mapping, and each
species' eBird code (for asking eBird about one species).

Fetched once per process from the eBird taxonomy API and held in memory.
Falls back to an empty dict on failure, and doesn't ask again for a while;
callers must handle missing keys.
"""
import logging
import threading
import time

from core.lookups import FAILURE_BACKOFF_SECONDS, ask

from .ebird import ebird_key

EBIRD_TAXONOMY_URL = "https://api.ebird.org/v2/ref/taxonomy/ebird"

_taxonomy: dict[str, str] = {}
_codes: dict[str, str] = {}
_failed_at: float | None = None
_lock = threading.Lock()
logger = logging.getLogger(__name__)


def get_taxonomy() -> dict[str, str]:
    """
    Return {common_name: scientific_name} for all eBird species.
    Fetched once and cached for the lifetime of the process.
    """
    global _taxonomy, _codes, _failed_at
    if _taxonomy:
        return _taxonomy
    with _lock:
        if _taxonomy or (_failed_at is not None and time.monotonic() - _failed_at < FAILURE_BACKOFF_SECONDS):
            return _taxonomy
        try:
            rows = ask(EBIRD_TAXONOMY_URL, params={"fmt": "json"}, headers=ebird_key(), timeout=30).json()
            _codes = {
                r["sciName"]: r["speciesCode"]
                for r in rows
                if r.get("category") == "species" and r.get("sciName") and r.get("speciesCode")
            }
            _taxonomy = {
                r["comName"]: r["sciName"]
                for r in rows
                if r.get("comName") and r.get("sciName")
            }
        except Exception as exc:
            logger.warning("eBird's bird list failed to load: %s: %s", type(exc).__name__, exc)
            _failed_at = time.monotonic()
    return _taxonomy


def get_species_code(scientific_name: str) -> str | None:
    """eBird's code for a species ("coohaw" for Cooper's Hawk), or None."""
    get_taxonomy()
    return _codes.get(scientific_name)
