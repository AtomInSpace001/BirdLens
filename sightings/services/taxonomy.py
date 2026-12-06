"""
eBird taxonomy cache: common name → scientific name mapping.

Fetched once per process from the eBird taxonomy API and held in memory.
Falls back to an empty dict on failure; callers must handle missing keys.
"""
import threading

import requests
from django.conf import settings

EBIRD_TAXONOMY_URL = "https://api.ebird.org/v2/ref/taxonomy/ebird"

_taxonomy: dict[str, str] = {}
_lock = threading.Lock()


def get_taxonomy() -> dict[str, str]:
    """
    Return {common_name: scientific_name} for all eBird species.
    Fetched once and cached for the lifetime of the process.
    """
    global _taxonomy
    if _taxonomy:
        return _taxonomy
    with _lock:
        if _taxonomy:
            return _taxonomy
        try:
            headers = {"X-eBirdApiToken": settings.EBIRD_API_KEY}
            resp = requests.get(
                EBIRD_TAXONOMY_URL,
                headers=headers,
                params={"fmt": "json"},
                timeout=30,
            )
            resp.raise_for_status()
            _taxonomy = {
                r["comName"]: r["sciName"]
                for r in resp.json()
                if r.get("comName") and r.get("sciName")
            }
        except Exception:
            pass
    return _taxonomy
