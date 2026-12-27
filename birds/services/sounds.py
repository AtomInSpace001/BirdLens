"""Recordings of a bird's song and calls for its species page and the sound quiz.

First from LeBird's own (scripts/build_sounds.py, in SOUNDS_DIR): three a bird,
chosen with BirdNET for a clear voice, cut to their clearest 20 seconds, each
with a spectrogram, served from LeBird itself. A bird not there yet comes from
xeno-canto (labelled song/call, graded A-E) when XENO_CANTO_API_KEY is set;
otherwise, or when xeno-canto fails, from iNaturalist observations with sounds.
The key stays on the server: answers carry only the file and page links, the
recordist and the licence.
"""
import json
import re
import threading
from pathlib import Path

from django.conf import settings
from django.urls import reverse

from core.lookups import LookupCache, get_json

XENO_CANTO_URL = "https://xeno-canto.org/api/3/recordings"
INAT_OBSERVATIONS_URL = "https://api.inaturalist.org/v1/observations"
TIMEOUT = (4, 12)
MAX_SOUNDS = 3
US_PLACE_ID = 1  # iNaturalist's place id for the United States
INAT_LICENSES = "cc0,cc-by,cc-by-nc,cc-by-sa,cc-by-nc-sa,cc-by-nd,cc-by-nc-nd"
# Clips this long or shorter are best for learning a sound; longer ones rank lower
GOOD_LENGTH_S = 60

# Recordings don't change; keep answers for a week per bird
_lookups = LookupCache(ttl=7 * 24 * 3600)


def get_sounds(scientific_name: str) -> dict | None:
    """Up to three recordings, best song first, then best call, then one more.

    Returns {"source": "xeno-canto" | "iNaturalist", "sounds": [...]}, each
    sound {"label", "file", "page", "recordist", "place", "licence",
    "licence_url", "length"}, or None when neither source has any.
    """
    own = _from_library(scientific_name)
    if own:
        return own
    key = settings.XENO_CANTO_API_KEY
    if key:
        sounds = _lookups.lookup(("xeno-canto", scientific_name), _xeno_canto, scientific_name, key)
        if sounds:
            return {"source": "xeno-canto", "sounds": sounds}
    sounds = _lookups.lookup(("inaturalist", scientific_name), _inaturalist, scientific_name)
    if sounds:
        return {"source": "iNaturalist", "sounds": sounds}
    return None


# ── LeBird's own ─────────────────────────────────────────────────────────────

_library = {"mtime": None, "birds": {}, "files": frozenset()}
_library_lock = threading.Lock()


def _library_birds() -> dict:
    """sounds.json's birds, read again whenever the file changes; {} without one."""
    path = Path(settings.SOUNDS_DIR) / "sounds.json"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    with _library_lock:
        if _library["mtime"] != mtime:
            try:
                birds = json.loads(path.read_text(encoding="utf-8")).get("birds") or {}
            except (OSError, ValueError):
                birds = {}
            files = {s.get(k) for kept in birds.values() for s in kept
                     for k in ("file", "spectrogram", "spectrogram_clean")}
            _library.update(mtime=mtime, birds=birds, files=frozenset(f for f in files if f))
        return _library["birds"]


def library_file(name: str) -> Path | None:
    """The path of one of the library's files, by its name in sounds.json; None for any other name."""
    _library_birds()
    if name not in _library["files"]:
        return None
    return Path(settings.SOUNDS_DIR) / name


def _from_library(scientific_name: str) -> dict | None:
    kept = _library_birds().get(scientific_name)
    if not kept:   # not built yet, or the build found nothing clear enough: ask the sites
        return None
    sounds = [{
        "label": s.get("label") or "Recording",
        "file": reverse("birds:sound_file", args=[s["file"]]),
        "spectrogram": reverse("birds:sound_file", args=[s["spectrogram"]]) if s.get("spectrogram") else "",
        # The drawing with each pitch's steady background taken out, and the pitch under which
        # Clean up cuts the rumble while it plays (0: none, for a bird with a low voice)
        "spectrogram_clean": reverse("birds:sound_file", args=[s["spectrogram_clean"]])
                             if s.get("spectrogram_clean") else "",
        "cut_hz": int(s.get("cut_hz") or 0),
        "page": s["page"],
        "recordist": s.get("recordist") or "Unknown recordist",
        "place": s.get("place") or "",
        "catalogue": s.get("catalogue") or "",
        "licence": s.get("licence") or "",
        "licence_url": s.get("licence_url") or "",
        "length": s.get("length") or "",
        "seconds": s.get("seconds") or 0,   # the spectrogram's seconds, for its time marks
        "shortened": bool(s.get("shortened")),
    } for s in kept[:MAX_SOUNDS]]
    sources = sorted({s.get("source") or "iNaturalist" for s in kept[:MAX_SOUNDS]})
    return {"source": " and ".join(sources), "sounds": sounds, "picked": True}


# ── xeno-canto ───────────────────────────────────────────────────────────────

def _xeno_canto(scientific_name: str, key: str) -> list[dict]:
    def search(query):
        return get_json(XENO_CANTO_URL, {"query": query, "key": key, "per_page": 100}, TIMEOUT).get("recordings") or []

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
    results = get_json(INAT_OBSERVATIONS_URL, {**params, "place_id": US_PLACE_ID}, TIMEOUT).get("results") or []
    sounds = _pick_inaturalist(results)
    if len(sounds) < MAX_SOUNDS:
        more = get_json(INAT_OBSERVATIONS_URL, params, TIMEOUT).get("results") or []
        seen = {s["page"] for s in sounds}
        sounds += [s for s in _pick_inaturalist(more) if s["page"] not in seen]
    return sounds[:MAX_SOUNDS]


def _inat_licence(code: str) -> str:
    """'cc-by-nc' -> 'CC BY-NC'."""
    code = (code or "").lower()
    if code.startswith("cc-"):
        return "CC " + code[3:].upper()
    return code.upper()


def _inat_licence_url(code: str) -> str:
    """'cc-by-nc' -> its page. iNaturalist's licences are all version 4.0."""
    code = (code or "").lower()
    if code == "cc0":
        return "https://creativecommons.org/publicdomain/zero/1.0/"
    return f"https://creativecommons.org/licenses/{code[3:]}/4.0/" if code.startswith("cc-") else ""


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
            "licence_url": _inat_licence_url(sound.get("license_code", "")),
            "length": "",
        })
        if len(sounds) == MAX_SOUNDS:
            break
    return sounds
