"""Recordings of a bird's song and calls for its species page.

From xeno-canto (labelled song/call, graded A-E) when XENO_CANTO_API_KEY is
set; otherwise, or when xeno-canto fails, from iNaturalist observations
with sounds. The key stays on the server: answers carry only the file and
page links, the recordist and the licence.
"""
import re

import requests
from django.conf import settings

from core.lookups import LookupCache

XENO_CANTO_URL = "https://xeno-canto.org/api/3/recordings"
INAT_OBSERVATIONS_URL = "https://api.inaturalist.org/v1/observations"
HEADERS = {"User-Agent": "BirdLens/1.0 (+https://github.com/AtomInSpace001/BirdLens)"}
TIMEOUT = (4, 12)
MAX_SOUNDS = 3
US_PLACE_ID = 1  # iNaturalist's place id for the United States
INAT_LICENSES = "cc0,cc-by,cc-by-nc,cc-by-sa,cc-by-nc-sa,cc-by-nd,cc-by-nc-nd"
# Clips this long or shorter are best for learning a sound; longer ones rank lower
GOOD_LENGTH_S = 60

# Recordings don't change; keep answers for a week per bird
_lookups = LookupCache(ttl=7 * 24 * 3600)


class SoundsError(Exception):
    pass


def get_sounds(scientific_name: str) -> dict | None:
    """Up to three recordings, best song first, then best call, then one more.

    Returns {"source": "xeno-canto" | "iNaturalist", "sounds": [...]}, each
    sound {"label", "file", "page", "recordist", "place", "licence",
    "licence_url", "length"}, or None when neither source has any.
    """
    key = settings.XENO_CANTO_API_KEY
    if key:
        sounds = _lookups.lookup(("xeno-canto", scientific_name), _xeno_canto, scientific_name, key)
        if sounds:
            return {"source": "xeno-canto", "sounds": sounds}
    sounds = _lookups.lookup(("inaturalist", scientific_name), _inaturalist, scientific_name)
    if sounds:
        return {"source": "iNaturalist", "sounds": sounds}
    return None


def _get_json(url, params):
    response = requests.get(url, params=params, headers=HEADERS, timeout=TIMEOUT)
    response.raise_for_status()
    data = response.json()
    if isinstance(data, dict) and data.get("error"):
        raise SoundsError(str(data["error"])[:200])
    return data


# ── xeno-canto ───────────────────────────────────────────────────────────────

def _xeno_canto(scientific_name: str, key: str) -> list[dict]:
    def search(query):
        return _get_json(XENO_CANTO_URL, {"query": query, "key": key, "per_page": 100}).get("recordings") or []

    # Quality A or B ("better than C"), recorded in the US, where its
    # dialects match what a US birder hears; anywhere if the US has few.
    species = f'sp:"{scientific_name}" q:">C"'
    recordings = search(f'{species} cnt:"United States"')
    if len(recordings) < MAX_SOUNDS:
        seen = {r.get("id") for r in recordings}
        recordings += [r for r in search(species) if r.get("id") not in seen]
    return _pick_xeno_canto(recordings)


def _seconds(length: str) -> int:
    """'4:08' -> 248; unknown lengths count as long."""
    try:
        parts = [int(p) for p in str(length).split(":")]
    except ValueError:
        return 10**6
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + part
    return seconds


def _rank(recording: dict) -> tuple:
    """Best first: quality A before B, clips of a minute or less, newest."""
    try:
        newest = -int(recording.get("id", 0))
    except ValueError:
        newest = 0
    length = _seconds(recording.get("length", ""))
    return (recording.get("q") != "A", length > GOOD_LENGTH_S, length, newest)


def _sound_kind(sound_type: str) -> str:
    """'song', 'call', or 'other' from xeno-canto's free-text type."""
    text = (sound_type or "").lower()
    if "song" in text:
        return "song"
    if "call" in text:
        return "call"
    return "other"


def _label(sound_type: str) -> str:
    kind = _sound_kind(sound_type)
    if kind == "song":
        return "Song"
    first = (sound_type or "").split(",")[0].strip()
    return first[:1].upper() + first[1:] if first else "Recording"


def _licence(url: str) -> tuple[str, str]:
    """('CC BY-NC-SA 4.0', 'https://creativecommons.org/licenses/by-nc-sa/4.0/')."""
    url = url or ""
    if url.startswith("//"):
        url = "https:" + url
    match = re.search(r"/licenses/([a-z-]+)/([\d.]+)", url)
    if match:
        return f"CC {match.group(1).upper()} {match.group(2)}", url
    if "publicdomain/zero" in url:
        return "CC0", url
    return "See recording page", url


def _pick_xeno_canto(recordings: list[dict]) -> list[dict]:
    usable = [
        r for r in recordings
        if r.get("file") and r.get("status", "identified") == "identified"
    ]
    usable.sort(key=_rank)
    picked: list[dict] = []
    # Best song, best call, then the best of what's left
    for kind in ("song", "call"):
        match = next((r for r in usable if _sound_kind(r.get("type")) == kind and r not in picked), None)
        if match:
            picked.append(match)
    for recording in usable:
        if len(picked) >= MAX_SOUNDS:
            break
        if recording not in picked:
            picked.append(recording)
    sounds = []
    for r in picked[:MAX_SOUNDS]:
        licence, licence_url = _licence(r.get("lic", ""))
        place = ", ".join(part for part in (r.get("loc"), r.get("cnt")) if part)
        sounds.append({
            "label": _label(r.get("type", "")),
            "file": r["file"],
            "page": r.get("url") or f"https://xeno-canto.org/{r.get('id')}",
            "recordist": r.get("rec") or "Unknown recordist",
            "place": place,
            "catalogue": f"XC{r.get('id')}",
            "licence": licence,
            "licence_url": licence_url,
            "length": r.get("length") or "",
        })
    return sounds


# ── iNaturalist ──────────────────────────────────────────────────────────────

def _inaturalist(scientific_name: str) -> list[dict]:
    params = {
        "taxon_name": scientific_name,
        "sounds": "true",
        "quality_grade": "research",
        "sound_license": INAT_LICENSES,
        "order_by": "votes",
        "per_page": 20,
    }
    results = _get_json(INAT_OBSERVATIONS_URL, {**params, "place_id": US_PLACE_ID}).get("results") or []
    sounds = _pick_inaturalist(results)
    if len(sounds) < MAX_SOUNDS:
        more = _get_json(INAT_OBSERVATIONS_URL, params).get("results") or []
        seen = {s["page"] for s in sounds}
        sounds += [s for s in _pick_inaturalist(more) if s["page"] not in seen]
    return sounds[:MAX_SOUNDS]


def _inat_licence(code: str) -> str:
    """'cc-by-nc' -> 'CC BY-NC'."""
    code = (code or "").lower()
    if code.startswith("cc-"):
        return "CC " + code[3:].upper()
    return code.upper()


def _pick_inaturalist(observations: list[dict]) -> list[dict]:
    sounds = []
    for obs in observations:
        sound = next(
            (s for s in obs.get("sounds") or []
             if s.get("file_url") and (s.get("license_code") or "").lower().startswith("cc")),
            None,
        )
        if not sound:
            continue  # e.g. linked from SoundCloud, with no file to play here
        user = obs.get("user") or {}
        sounds.append({
            "label": "Recording",
            "file": sound["file_url"],
            "page": obs.get("uri") or f"https://www.inaturalist.org/observations/{obs.get('id')}",
            "recordist": user.get("name") or user.get("login") or "iNaturalist user",
            "place": obs.get("place_guess") or "",
            "catalogue": f"iNaturalist {obs.get('id')}",
            "licence": _inat_licence(sound.get("license_code", "")),
            "licence_url": "",
            "length": "",
        })
        if len(sounds) == MAX_SOUNDS:
            break
    return sounds
