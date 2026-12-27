"""Build LeBird's own recordings: three per bird, chosen for a clear voice, each with its spectrogram.

For every bird on the US list (birds/data/us_birds.json) it:
1. finds candidate recordings with a Creative Commons licence: research-grade
   iNaturalist observations, best voted first, recorded in the US (anywhere if
   the US has too few), and xeno-canto's A and B grades when XENO_CANTO_API_KEY
   is set
2. downloads them, gently: a second or more between questions to each site
3. scores each with BirdNET (how surely, and how much of the time, it hears
   this bird, and whether other birds or engines, dogs or voices are louder)
   and with how far the bird's band stands above the recording's background
4. keeps the three best, from different recordists where it can
5. cuts each to its clearest 20 seconds (a recording whose licence forbids
   changes, ND, is kept whole, and only if it's short), evens its loudness,
   and saves it as AAC in .m4a, with two spectrograms drawn as .webp: as
   made, and cleaned up (each pitch's steady background taken out)
6. writes sounds.json: each bird's recordings, credits and licences

    python -m venv sounds-env
    sounds-env/Scripts/python -m pip install -r scripts/requirements-sounds.txt
    sounds-env/Scripts/python scripts/build_sounds.py --out "<BIRDLENS_DATA_DIR>/sounds"

It saves sounds.json after every bird, so it can be stopped and run again to
carry on (--redo starts birds again; --redraw draws every spectrogram again from
the saved recordings, with no downloads). Downloads, about 16 GB, are kept in --work
(default: lebird-sounds-work in your home folder, out of the data folder that is
copied to the server) so a second run needn't fetch them; delete it afterwards.
Like the eBird data, the output goes in the data folder, never in this
repository or the Docker image.

The recordings keep their own licences: LeBird shows each one's recordist,
place, page and licence, and says when it was shortened. BirdNET's model
(K. Lisa Yang Center for Conservation Bioacoustics and Chemnitz University of
Technology) is CC BY-NC-SA 4.0: it only chooses recordings here, offline, and
is neither shipped nor served, but its non-commercial terms still apply to
using it, so LeBird must stay free of charges and ads while it relies on this.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import date
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
US_BIRDS = ROOT / "birds" / "data" / "us_birds.json"
HEADERS = {"User-Agent": "BirdLens/1.0 (+https://github.com/AtomInSpace001/BirdLens)"}
INAT_OBSERVATIONS_URL = "https://api.inaturalist.org/v1/observations"
XENO_CANTO_URL = "https://xeno-canto.org/api/3/recordings"
INAT_LICENSES = "cc0,cc-by,cc-by-nc,cc-by-sa,cc-by-nc-sa,cc-by-nd,cc-by-nc-nd"
US_PLACE_ID = 1

KEEP = 3                 # recordings kept per bird
CANDIDATES = 15          # recordings scored per bird, from each source
MAX_DOWNLOAD = 8 << 20   # bytes: longer recordings than this are skipped
API_GAP_S = 1.1          # between questions to iNaturalist's or xeno-canto's API
FILE_GAP_S = 0.3         # between file downloads
# iNaturalist may block for good past 5 GB of media an hour or 24 GB a day (its API's recommended
# practices), so a run keeps well inside: 2 GB an hour, and it stops after 20 GB, to carry on
# another day. All 1,428 birds take about 16 GB.
HOURLY_BYTES = 2 << 30
RUN_BYTES = 20 << 30
CLIP_S = 20              # a clip's length; recordings up to KEEP_WHOLE_S are kept whole
KEEP_WHOLE_S = 25
ND_LONGEST_S = 45        # a no-changes (ND) recording longer than this isn't used
SEGMENT_S = 3.0          # BirdNET's window
LOW_CUT_HZ = 150         # below this is wind and traffic rumble, not birds worth hearing
MODEL_RATE = 48000       # BirdNET listens at 48 kHz
OUT_RATE = 44100
BIT_RATE = 64000
SURE = 0.5               # BirdNET confidence that counts as hearing the bird
MIN_SCORE = 0.2          # below this a recording isn't kept, unless a bird has nothing better
# BirdNET's labels for sounds that aren't birds
NOT_BIRDS = ("Human vocal", "Human non-vocal", "Human whistle", "Engine", "Dog", "Siren", "Power tools",
             "Gun", "Fireworks", "Environmental", "Noise")


# ── Candidates ───────────────────────────────────────────────────────────────

def inat_licence(code: str) -> tuple[str, str]:
    """'cc-by-nc' -> ('CC BY-NC 4.0', its page); iNaturalist's licences are all version 4.0."""
    code = (code or "").lower()
    if code == "cc0":
        return "CC0", "https://creativecommons.org/publicdomain/zero/1.0/"
    if code.startswith("cc-"):
        return f"CC {code[3:].upper()} 4.0", f"https://creativecommons.org/licenses/{code[3:]}/4.0/"
    return "", ""


def xc_licence(url: str) -> tuple[str, str]:
    url = url or ""
    if url.startswith("//"):
        url = "https:" + url
    match = re.search(r"/licenses/([a-z-]+)/([\d.]+)", url)
    if match:
        return f"CC {match.group(1).upper()} {match.group(2)}", url
    if "publicdomain/zero" in url:
        return "CC0", url
    return "", ""


def from_inaturalist(observations: list[dict]) -> list[dict]:
    """Candidates from iNaturalist observations: the first CC-licensed sound file of each."""
    out = []
    for obs in observations:
        sound = next((s for s in obs.get("sounds") or []
                      if s.get("file_url") and (s.get("license_code") or "").lower().startswith("cc")), None)
        if not sound:
            continue   # e.g. on SoundCloud, with no file to fetch
        licence, licence_url = inat_licence(sound["license_code"])
        if not licence:
            continue
        user = obs.get("user") or {}
        out.append({
            "key": f"inat-{obs['id']}",
            "url": sound["file_url"],
            "page": obs.get("uri") or f"https://www.inaturalist.org/observations/{obs['id']}",
            "recordist": user.get("name") or user.get("login") or "iNaturalist user",
            "place": obs.get("place_guess") or "",
            "catalogue": f"iNaturalist {obs['id']}",
            "licence": licence, "licence_url": licence_url,
            "label": "Recording",
            "source": "iNaturalist",
        })
    return out


def xc_label(sound_type: str) -> str:
    text = (sound_type or "").lower()
    if "song" in text:
        return "Song"
    first = (sound_type or "").split(",")[0].strip()
    return first[:1].upper() + first[1:] if first else "Recording"


def from_xeno_canto(recordings: list[dict]) -> list[dict]:
    out = []
    for r in recordings:
        licence, licence_url = xc_licence(r.get("lic", ""))
        if not (r.get("file") and licence):
            continue
        out.append({
            "key": f"xc-{r['id']}",
            "url": r["file"],
            "page": r.get("url") or f"https://xeno-canto.org/{r['id']}",
            "recordist": r.get("rec") or "Unknown recordist",
            "place": ", ".join(p for p in (r.get("loc"), r.get("cnt")) if p),
            "catalogue": f"XC{r['id']}",
            "licence": licence, "licence_url": licence_url,
            "label": xc_label(r.get("type", "")),
            "source": "xeno-canto",
        })
    return out


class OutOfBudget(Exception):
    """This run has downloaded RUN_BYTES: stop, and carry on another day."""


class Fetcher:
    """Questions to each site, a gap apart, with LeBird's User-Agent; downloads within the byte budget."""

    def __init__(self, clock=time.monotonic, sleep=time.sleep):
        import requests
        self.session = requests.Session()
        self.session.headers.update(HEADERS)
        self.last: dict[str, float] = {}
        self.clock, self.sleep = clock, sleep
        self.downloads: list[tuple[float, int]] = []   # (when, bytes) in the last hour
        self.total = 0

    def within_budget(self, size: int):
        """Waits until the last hour's downloads leave room for `size` more bytes; raises OutOfBudget
        once the run has had its share."""
        if self.total + size > RUN_BYTES:
            raise OutOfBudget
        while True:
            now = self.clock()
            self.downloads = [(t, n) for t, n in self.downloads if t > now - 3600]
            if sum(n for _, n in self.downloads) + size <= HOURLY_BYTES or not self.downloads:
                return
            self.sleep(self.downloads[0][0] + 3600 - now + 1)

    def counted(self, size: int):
        self.downloads.append((self.clock(), size))
        self.total += size

    def wait(self, site: str, gap: float):
        pause = self.last.get(site, 0) + gap - time.monotonic()
        if pause > 0:
            time.sleep(pause)
        self.last[site] = time.monotonic()

    def json(self, url: str, params: dict) -> dict:
        self.wait(url, API_GAP_S)
        for attempt in range(3):
            r = self.session.get(url, params=params, timeout=(5, 30))
            if r.status_code == 429:   # asked to slow down: wait, then try again
                time.sleep(60 * (attempt + 1))
                continue
            r.raise_for_status()
            return r.json()
        r.raise_for_status()
        return {}

    def file(self, url: str, path: Path) -> bool:
        """Downloads url to path, unless it's there already or too big. True when the file is there."""
        if path.exists():
            return True
        self.within_budget(MAX_DOWNLOAD)
        self.wait("files", FILE_GAP_S)
        with self.session.get(url, stream=True, timeout=(5, 60)) as r:
            if r.status_code != 200 or int(r.headers.get("Content-Length") or 0) > MAX_DOWNLOAD:
                return False
            data = bytearray()
            for chunk in r.iter_content(1 << 16):
                data += chunk
                if len(data) > MAX_DOWNLOAD:
                    break
            self.counted(len(data))   # what was fetched counts, kept or not
            if len(data) > MAX_DOWNLOAD:
                return False
        part = path.with_suffix(path.suffix + ".part")
        part.write_bytes(bytes(data))
        part.replace(path)
        return True

    def candidates(self, scientific: str, xc_key: str) -> list[dict]:
        params = {"taxon_name": scientific, "sounds": "true", "quality_grade": "research",
                  "sound_license": INAT_LICENSES, "order_by": "votes", "per_page": 30}
        found = from_inaturalist(self.json(INAT_OBSERVATIONS_URL, {**params, "place_id": US_PLACE_ID})
                                 .get("results") or [])[:CANDIDATES]
        if len(found) < CANDIDATES:
            seen = {c["key"] for c in found}
            more = from_inaturalist(self.json(INAT_OBSERVATIONS_URL, params).get("results") or [])
            found += [c for c in more if c["key"] not in seen][:CANDIDATES - len(found)]
        if xc_key:
            species = f'sp:"{scientific}" q:">C"'
            recordings = self.json(XENO_CANTO_URL, {"query": f'{species} cnt:"United States"', "key": xc_key,
                                                    "per_page": 50}).get("recordings") or []
            found += from_xeno_canto(recordings)[:CANDIDATES]
        return found


# ── Listening ────────────────────────────────────────────────────────────────

def decode(path: Path, rate: int) -> np.ndarray:
    """The recording as mono float samples at rate."""
    import av
    with av.open(str(path)) as f:
        resampler = av.AudioResampler(format="flt", layout="mono", rate=rate)
        chunks = [a.to_ndarray().reshape(-1) for frame in f.decode(audio=0) for a in resampler.resample(frame)]
        chunks += [a.to_ndarray().reshape(-1) for a in resampler.resample(None)]
    return np.concatenate(chunks).astype(np.float32) if chunks else np.zeros(0, np.float32)


def stft_db(audio: np.ndarray, rate: int, n: int = 1024, hop: int = 512) -> tuple[np.ndarray, np.ndarray]:
    """Loudness in dB at each moment (rows) and pitch (columns), and the pitches."""
    if len(audio) < n * 2:
        audio = np.pad(audio, (0, n * 2 - len(audio)))
    frames = np.lib.stride_tricks.sliding_window_view(audio, n)[::hop] * np.hanning(n)
    return 20 * np.log10(np.abs(np.fft.rfft(frames, axis=1)) + 1e-9), np.fft.rfftfreq(n, 1 / rate)


def without_hum(db: np.ndarray, keep: np.ndarray) -> np.ndarray:
    """Pitches that sound all the way through (hum, a drone of insects) turned down to the usual floor."""
    floor = np.percentile(db, 30, axis=0)
    return db - np.clip(floor - np.median(floor[keep]), 0, None)


def clarity_db(audio: np.ndarray, rate: int) -> float:
    """How far the background sits below the loudest sound, from 150 Hz to 11 kHz, in dB: wind,
    traffic, rain, hiss and crowds of other birds bring it close (the haze a spectrogram shows);
    a clear voice over quiet scores 45 or more, a noisy recording 25 or less."""
    db, freqs = stft_db(audio, rate)
    keep = (freqs >= LOW_CUT_HZ) & (freqs <= 11000)
    db = without_hum(db, keep)[:, keep]
    return float(np.percentile(db, 99.9) - np.median(db))


def segments(predictions, label: str) -> list[dict]:
    """BirdNET's answers per 3-second window: this bird's confidence, and the loudest other sound's."""
    windows: dict[float, dict] = {}
    for start, name, confidence in predictions:
        w = windows.setdefault(float(start), {"start": float(start), "target": 0.0, "other": 0.0, "noise": 0.0})
        if name == label:
            w["target"] = max(w["target"], confidence)
        elif name.split("_")[-1] in NOT_BIRDS or name.split("_")[0] in NOT_BIRDS:
            w["noise"] = max(w["noise"], confidence)
        else:
            w["other"] = max(w["other"], confidence)
    return [windows[k] for k in sorted(windows)]


def score(windows: list[dict], seconds: float, clarity: float) -> tuple[float, bool]:
    """(0 to 1, confirmed), judged on the part that would be kept (the windows given, `seconds` long).
    Confirmed when BirdNET surely hears this bird somewhere in it: then how much of it is surely the
    bird, how sure at best, and a clear background, less the time others are louder or engines, dogs
    or voices are heard. Unconfirmed (BirdNET doesn't know the bird well, or doesn't hear it), only a
    clear background without louder others counts, and these come after every confirmed one. A clip
    of a few seconds is too short to learn from, so it counts for less."""
    n = max(1, int(np.ceil(seconds / SEGMENT_S)))
    targets = [w["target"] for w in windows]
    crowded = min(1.0, sum(w["other"] > max(w["target"], 0.3) for w in windows) / n)
    noisy = min(1.0, sum(w["noise"] >= 0.3 for w in windows) / n)
    clear = min(1.0, max(0.0, (clarity - 20) / 30))
    long_enough = min(1.0, 0.5 + seconds / 16)
    if not targets or max(targets) < SURE:
        return round(0.8 * clear * (1 - crowded) * (1 - noisy) * long_enough, 3), False
    heard = min(1.0, sum(t >= SURE for t in targets) / n)
    best = float(np.mean(sorted(targets, reverse=True)[:3]))
    # A noisy background scales it all down: however sure BirdNET is, a haze is hard to learn from
    value = (0.5 * best + 0.5 * heard - 0.4 * crowded - 0.4 * noisy) * (0.25 + 0.75 * clear) * long_enough
    return round(max(0.0, value), 3), True


def clearest_window(windows: list[dict], seconds: float, length: float = CLIP_S) -> float:
    """Where the clip starts: the stretch of `length` seconds where BirdNET hears the bird best."""
    if seconds <= length:
        return 0.0
    best_start, best_sum = 0.0, -1.0
    for w in windows:
        start = min(w["start"], seconds - length)
        total = sum(x["target"] - 0.5 * x["other"] for x in windows if start <= x["start"] < start + length)
        if total > best_sum:
            best_start, best_sum = start, total
    return max(0.0, best_start - 0.5)   # half a second of lead-in


def pick(scored: list[dict], keep: int = KEEP, heard: bool = False) -> list[dict]:
    """The best `keep`, confirmed ones first, from different recordists where there are enough good ones;
    none scoring under MIN_SCORE, unless that leaves nothing: then the one best.

    With heard (BirdNET knows this bird), only recordings BirdNET heard it in: a research-grade
    observation names the bird seen, not the loudest voice, so a quiet duck's recording can be all
    blackbird. A bird with none plays the sites' recordings live instead."""
    ranked = sorted((c for c in scored if c["score"] > 0 and (c["confirmed"] or not heard)),
                    key=lambda c: (not c["confirmed"], -c["score"]))
    good = [c for c in ranked if c["score"] >= MIN_SCORE] or ranked[:1]
    chosen: list[dict] = []
    for c in good:
        if len(chosen) < keep and c["recordist"] not in {x["recordist"] for x in chosen}:
            chosen.append(c)
    for c in good:
        if len(chosen) < keep and c not in chosen:
            chosen.append(c)
    return chosen


def no_changes(licence: str) -> bool:
    """'CC BY-NC-ND 4.0' -> True: the recording may be shared only as it is."""
    parts = licence.split()
    return len(parts) > 1 and "ND" in parts[1].split("-")


def length_text(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 60}:{s % 60:02d}"


# ── Writing ──────────────────────────────────────────────────────────────────

def even_loudness(audio: np.ndarray) -> np.ndarray:
    peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
    return (audio * min(0.9 / peak, 8.0) if peak else audio).astype(np.float32)


def encode(audio: np.ndarray, out: Path):
    import av
    part = out.with_name(out.stem + ".part" + out.suffix)
    with av.open(str(part), "w", format="mp4") as f:
        stream = f.add_stream("aac", rate=OUT_RATE, layout="mono")
        stream.codec_context.bit_rate = BIT_RATE
        for i in range(0, len(audio), 1024):
            frame = av.AudioFrame.from_ndarray(audio[i:i + 1024].reshape(1, -1), format="flt", layout="mono")
            frame.sample_rate = OUT_RATE
            frame.pts = i
            for packet in stream.encode(frame):
                f.mux(packet)
        for packet in stream.encode(None):
            f.mux(packet)
    part.replace(out)


# Spectrograms are black on light grey, quiet light and loud dark, on a plain scale of pitch with
# seconds across, as birders know them from field guides. Each recording has two: as it was made,
# and cleaned up, with each pitch's steady background (hiss, wind, traffic, insects) taken out. The
# page shows the one its Clean up switch asks for, scrolls it as the sound plays, with the whole
# recording small underneath, and with Clean up on also cuts the rumble under the bird while it plays
# (LeBird.soundPlayer).
SPEC_VERSION = 3         # in the files' names, so browsers that kept an older drawing fetch this one
SPEC_TOP_HZ = 12000      # the page labels 4, 8 and 12 kHz
SPEC_ROWS = 240          # 50 Hz a row
SPEC_PX_PER_S = 100      # the page shows about 110 pixels a second; the whole recording is squeezed below
SPEC_RANGE_DB = 55       # shown below the loudest sound
SPEC_GAMMA = 2.4         # keeps a recording's background faint, so its calls stand out
GAP_DB = 75              # quieter than this under the loudest sound is a gap the encoder left, not sound
CLEAN_PERCENTILE = 20    # a pitch's usual background: what it's at or under a fifth of the time
CLEAN_MARGIN_DB = 9      # a sound must stand this far above that background to be drawn
CLEAN_FLOOR_DB = 70      # nothing further than this under the loudest sound counts as background
CLEAN_GAMMA = 1.2
CUT_SHARE = 0.8          # the rumble cut sits a little under the bird's lowest pitch,
CUT_HZ = (100, 1500)     # and within these
# Families with low voices, or calls a recording can't be counted on to show (an owl's hoot under a
# songbird's chorus): no rumble cut, so Clean up never takes away the bird itself, only the drawing's haze
LOW_VOICES = {
    "Strigidae", "Tytonidae", "Columbidae", "Phasianidae", "Cracidae", "Tinamidae", "Casuariidae",
    "Struthionidae", "Rheidae", "Anatidae", "Anseranatidae", "Ardeidae", "Ciconiidae", "Threskiornithidae",
    "Phoenicopteridae", "Pelecanidae", "Phalacrocoracidae", "Anhingidae", "Sulidae", "Fregatidae",
    "Diomedeidae", "Procellariidae", "Alcidae", "Gruidae", "Rallidae", "Gaviidae", "Cuculidae",
    "Musophagidae", "Bucerotidae", "Ramphastidae",
}


def spectrogram_name(key: str, clean: bool = False) -> str:
    return f"{key}-s{SPEC_VERSION}{'c' if clean else ''}.webp"


def entry_files(s: dict) -> list[str]:
    """The files of a recording's entry in sounds.json: its .m4a and its two drawings."""
    return [n for n in (s.get("file"), s.get("spectrogram"), s.get("spectrogram_clean")) if n]


def with_background(db: np.ndarray, keep: np.ndarray) -> np.ndarray:
    """Each pitch's usual background added back as energy. Encoders (MP3, AAC) drop quiet sound
    next to loud notes; drawn as they are, those gaps would show as blank blocks in the haze, so
    they're filled with the background measured where nothing was dropped, and fade into it at their
    edges. A pitch that is mostly silent has no background to speak of (its few sounds aren't one),
    so it gets next to none."""
    top = np.percentile(db[:, keep], 99.9)
    heard = np.where(db < top - GAP_DB, np.nan, db)
    mostly = (~np.isnan(heard)).sum(axis=0) > len(db) / 2
    floor = np.full(db.shape[1], top - GAP_DB)
    floor[mostly] = np.nanmedian(heard[:, mostly], axis=0)
    return 10 * np.log10(10 ** (db / 10) + 10 ** (floor / 10))


def smoothed(db: np.ndarray) -> np.ndarray:
    """Each cell averaged as energy with its 8 neighbours (about 15 ms by 130 Hz), so noise that only
    now and then pokes above the background doesn't scatter as dots."""
    p = np.pad(10 ** (db / 10), 1, mode="edge")
    rows, cols = db.shape
    mean = sum(p[1 + i:1 + i + rows, 1 + j:1 + j + cols] for i in (-1, 0, 1) for j in (-1, 0, 1)) / 9
    return 10 * np.log10(mean + 1e-18)


def cleaned(db: np.ndarray, keep: np.ndarray) -> np.ndarray:
    """0 to 1: how far each moment and pitch stands above that pitch's usual background, which is
    taken away. A pitch sounding most of the time (hum, a drone of insects, a steady wind) is
    background all through, so it goes too. Encoder gaps don't count as background."""
    top = np.percentile(db[:, keep], 99.9)
    lowest = top - CLEAN_FLOOR_DB
    heard = np.where(db < top - GAP_DB, np.nan, db)
    enough = (~np.isnan(heard)).sum(axis=0) > len(db) / 5
    floor = np.full(db.shape[1], lowest)
    floor[enough] = np.nanpercentile(heard[:, enough], CLEAN_PERCENTILE, axis=0)
    above = smoothed(db) - np.maximum(floor, lowest)
    peak = np.percentile(above[:, keep], 99.9)
    v = np.clip((above - CLEAN_MARGIN_DB) / max(1.0, peak - CLEAN_MARGIN_DB), 0, 1) ** CLEAN_GAMMA
    v[:, ~keep] = 0
    return v


def as_made(db: np.ndarray, keep: np.ndarray) -> np.ndarray:
    """0 to 1: the recording as it is, within SPEC_RANGE_DB of its loudest: hum turned down, nothing
    under 150 Hz, where wind and traffic rumble, and the encoder's gaps filled."""
    db = without_hum(with_background(db, keep), keep)
    top = np.percentile(db[:, keep], 99.9)
    v = np.clip((db - (top - SPEC_RANGE_DB)) / SPEC_RANGE_DB, 0, 1) ** SPEC_GAMMA
    v[:, ~keep] = 0
    return v


def lowest_pitch(v: np.ndarray, freqs: np.ndarray) -> float:
    """Where the sound starts from the bottom: the pitch under which 2% of a cleaned drawing lies."""
    energy = v.sum(axis=0)
    if energy.sum() <= 0:
        return 0.0
    return float(freqs[np.searchsorted(np.cumsum(energy) / energy.sum(), 0.02)])


def rumble_cut(lowest_hz: float) -> int:
    """The pitch under which the page cuts the rumble when Clean up is on."""
    return round(min(CUT_HZ[1], max(CUT_HZ[0], CUT_SHARE * lowest_hz)))


def set_cuts(sounds: list[dict], family: str) -> bool:
    """Every recording of a bird gets the same cut, under the lowest any of them starts at: one with
    other birds singing over a quiet call mustn't cut the call. 0 is none (LOW_VOICES). Whether any changed."""
    lows = [s["low_hz"] for s in sounds if s.get("low_hz")]
    cut = rumble_cut(min(lows)) if lows and family not in LOW_VOICES else 0
    changed = any(s.get("cut_hz") != cut for s in sounds)
    for s in sounds:
        s["cut_hz"] = cut
    return changed


def _image(v: np.ndarray, freqs: np.ndarray, seconds: float):
    """Seconds across at SPEC_PX_PER_S, 0 to 12 kHz up, light for quiet and black for loud."""
    from PIL import Image
    at = np.interp(np.linspace(0, SPEC_TOP_HZ, SPEC_ROWS), freqs, np.arange(len(freqs)))
    low = np.floor(at).astype(int)
    high = np.minimum(low + 1, len(freqs) - 1)
    v = v[:, low] * (1 - (at - low)) + v[:, high] * (at - low)
    width = max(1, round(seconds * SPEC_PX_PER_S))
    pixels = (255 * (1 - v.T[::-1])).astype(np.uint8)
    return Image.fromarray(pixels, "L").resize((width, SPEC_ROWS), Image.LANCZOS)


def drawings(audio: np.ndarray, rate: int):
    """(the drawing as made, the cleaned one, the lowest pitch it shows in Hz), from one pass over the sound."""
    db, freqs = stft_db(audio, rate, 1024, max(64, rate // (SPEC_PX_PER_S * 2)))
    keep = freqs >= LOW_CUT_HZ
    seconds = len(audio) / rate
    clean = cleaned(db, keep)
    return (_image(as_made(db, keep), freqs, seconds), _image(clean, freqs, seconds),
            round(lowest_pitch(clean, freqs)))


def spectrogram_image(audio: np.ndarray, rate: int, clean: bool = False):
    return drawings(audio, rate)[1 if clean else 0]


def save_spectrograms(audio: np.ndarray, rate: int, out: Path, key: str) -> int:
    """Both drawings of a recording, saved under their names; the lowest pitch they show."""
    made, clean, low = drawings(audio, rate)
    for image, name in ((made, spectrogram_name(key)), (clean, spectrogram_name(key, clean=True))):
        part = out / (Path(name).stem + ".part.webp")
        image.save(part, "WEBP", quality=60, method=6)
        part.replace(out / name)
    return low


def save_manifest(manifest: dict, path: Path, tries: int = 20):
    part = path.with_suffix(".part")
    part.write_text(json.dumps(manifest, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    for attempt in range(tries):
        try:
            part.replace(path)
            return
        except PermissionError:   # Windows: LeBird is reading the old one at that moment
            if attempt == tries - 1:
                raise
            time.sleep(0.25)


# ── A bird ───────────────────────────────────────────────────────────────────

def birdnet_labels(model) -> dict[str, str]:
    """BirdNET's label for each scientific name (its taxonomy differs from eBird's in places)."""
    return {name.split("_")[0]: name for name in model.species_list}


def listen(session, audio: np.ndarray) -> list[tuple[float, str, float]]:
    """BirdNET's five likeliest sounds in each 3-second window, from a session kept open for the run
    (starting its processes for every recording would take seconds each)."""
    result = session.run_arrays((audio, MODEL_RATE))
    return [(float(r["start_time"]), str(r["species_name"]), float(r["confidence"]))
            for r in result.to_structured_array()]


def judge(windows: list[dict], audio: np.ndarray, rate: int, whole: bool) -> dict:
    """Where its clip would start, and its score and whether BirdNET confirms the bird, on that clip."""
    seconds = len(audio) / rate
    start = 0.0 if whole else clearest_window(windows, seconds)
    end = seconds if whole else min(seconds, start + CLIP_S)
    in_clip = [w for w in windows if start - SEGMENT_S < w["start"] < end]
    value, confirmed = score(in_clip, end - start, clarity_db(audio[int(start * rate): int(end * rate)], rate))
    return {"start": start, "score": value, "confirmed": confirmed}


def build_bird(bird: dict, fetcher: Fetcher, session, labels: dict, by_common: dict, out: Path, work: Path,
               xc_key: str) -> list[dict]:
    label = labels.get(bird["sci"]) or by_common.get(bird["common"].lower())
    scored = []
    for c in fetcher.candidates(bird["sci"], xc_key):
        raw = work / (c["key"] + (Path(c["url"].split("?")[0]).suffix.lower() or ".audio"))
        try:
            if not fetcher.file(c["url"], raw):
                continue
            audio = decode(raw, MODEL_RATE)
        except Exception as e:   # a file that won't download or decode is just passed over
            print(f"    {c['key']}: {type(e).__name__}", flush=True)
            continue
        seconds = len(audio) / MODEL_RATE
        if seconds < 1 or (no_changes(c["licence"]) and seconds > ND_LONGEST_S):
            continue
        whole = seconds <= KEEP_WHOLE_S or no_changes(c["licence"])
        # Without a BirdNET label for this bird (its taxonomy differs), the windows are empty: unconfirmed
        windows = segments(listen(session, audio), label or "")
        scored.append({**c, "raw": raw, "seconds": seconds, "whole": whole,
                       **judge(windows, audio, MODEL_RATE, whole)})
    kept = []
    for c in pick(scored, heard=bool(label)):
        whole, start = c["whole"], c["start"]
        audio = decode(c["raw"], OUT_RATE)
        if not whole:
            audio = audio[int(start * OUT_RATE): int((start + CLIP_S) * OUT_RATE)]
        audio = even_loudness(audio)
        encode(audio, out / f"{c['key']}.m4a")
        low = save_spectrograms(audio, OUT_RATE, out, c["key"])
        kept.append({
            "file": f"{c['key']}.m4a", "spectrogram": spectrogram_name(c["key"]),
            "spectrogram_clean": spectrogram_name(c["key"], clean=True), "low_hz": low,
            "seconds": round(len(audio) / OUT_RATE, 2),
            "label": c["label"], "page": c["page"], "recordist": c["recordist"], "place": c["place"],
            "catalogue": c["catalogue"], "licence": c["licence"], "licence_url": c["licence_url"],
            "source": c["source"], "length": length_text(len(audio) / OUT_RATE),
            "shortened": None if whole else f"{length_text(start)} to {length_text(start + CLIP_S)} "
                                            f"of {length_text(c['seconds'])}",
            "score": c["score"], "confirmed": c["confirmed"],
        })
    set_cuts(kept, bird.get("family", ""))
    return kept


def us_birds() -> list[dict]:
    families = json.loads(US_BIRDS.read_text(encoding="utf-8"))["families"]
    return [{"sci": sci, "common": common, "family": family}
            for family, info in families.items() for common, sci in info["species"]]


def needs_recheck(kept: list[dict] | None, known: bool, rechecked: bool = False) -> bool:
    """Whether --recheck builds a bird again: it has no recording, or BirdNET knows it and didn't
    hear it in one of them; not one an earlier --recheck already built, which may have found none."""
    return not rechecked and (not kept or (known and any(not s["confirmed"] for s in kept)))


def named_files(manifest: dict) -> set[str]:
    return {n for sounds in manifest["birds"].values() for s in sounds for n in entry_files(s)}


def remove_unnamed(out: Path, manifest: dict, names) -> None:
    """Deletes those of `names` that sounds.json no longer names: called after saving it, so a stop
    in between leaves a spare file, never a missing one. A recording can be listed under two birds
    (a split, a subspecies), so one bird dropping it isn't enough."""
    named = named_files(manifest)
    for name in set(names) - named:
        (out / name).unlink(missing_ok=True)


def redraw(manifest: dict, manifest_path: Path, out: Path) -> int:
    """Every spectrogram drawn again from its saved .m4a, for a new drawing style: no downloads,
    and saved after each bird, so it can be stopped and run again to carry on. A recording whose
    .m4a is missing is dropped from sounds.json (build the bird again with --redo --only to replace
    it), and files sounds.json doesn't name are tidied away at the end."""
    birds = manifest["birds"]
    families = {b["sci"]: b["family"] for b in us_birds()}
    for i, (sci, sounds) in enumerate(sorted(birds.items()), 1):
        before = {n for s in sounds for n in entry_files(s)}
        changed, kept = False, []
        for s in sounds:
            key = Path(s["file"]).stem
            name, clean = spectrogram_name(key), spectrogram_name(key, clean=True)
            if (s.get("spectrogram") == name and s.get("spectrogram_clean") == clean and "low_hz" in s
                    and (out / name).exists() and (out / clean).exists() and s.get("seconds")):
                kept.append(s)
                continue
            if not (out / s["file"]).exists():
                print(f"    {sci}: {s['file']} is missing, dropped", flush=True)
                changed = True
                continue
            audio = decode(out / s["file"], OUT_RATE)
            s["low_hz"] = save_spectrograms(audio, OUT_RATE, out, key)
            s["spectrogram"], s["spectrogram_clean"] = name, clean
            s["seconds"] = round(len(audio) / OUT_RATE, 2)
            kept.append(s)
            changed = True
        changed = set_cuts(kept, families.get(sci, "")) or changed
        if changed:
            birds[sci] = kept
            save_manifest(manifest, manifest_path)
            remove_unnamed(out, manifest, before)
        if i % 100 == 0 or i == len(birds):
            print(f"{i}/{len(birds)} birds redrawn", flush=True)
    remove_unnamed(out, manifest, [p.name for p in out.iterdir()
                                   if p.suffix in (".m4a", ".webp") and p.name.startswith(("inat-", "xc-"))])
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    default_data = os.environ.get("BIRDLENS_DATA_DIR") or str(Path.home() / "BirdLensData")
    parser.add_argument("--out", default=str(Path(default_data) / "sounds"))
    parser.add_argument("--work", default=str(Path.home() / "lebird-sounds-work"),
                        help="where downloads are kept, out of the data folder")
    parser.add_argument("--only", default="", help="scientific names, comma-separated")
    parser.add_argument("--limit", type=int, default=0, help="stop after this many birds")
    parser.add_argument("--redo", action="store_true", help="build birds already in sounds.json again")
    parser.add_argument("--recheck", action="store_true",
                        help="build again the birds BirdNET knows that have a recording it didn't hear them "
                             "in, and the birds with none")
    parser.add_argument("--redraw", action="store_true",
                        help="draw the spectrograms in sounds.json again from the saved recordings")
    args = parser.parse_args(argv)

    out = Path(args.out)
    work = Path(args.work)
    out.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    manifest_path = out / "sounds.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    manifest.setdefault("birds", {})
    manifest.update({"built": date.today().isoformat(), "model": "BirdNET 2.4 (CC BY-NC-SA 4.0), to choose only"})

    if args.redraw:
        return redraw(manifest, manifest_path, out)

    birds = us_birds()
    if args.only:
        wanted = {s.strip() for s in args.only.split(",")}
        birds = [b for b in birds if b["sci"] in wanted]
    import birdnet
    model = birdnet.load("acoustic", "2.4", "tf", library="litert")
    labels = birdnet_labels(model)
    by_common = {name.split("_")[-1].lower(): name for name in model.species_list}

    rechecked = set(manifest.get("rechecked", []))
    if args.recheck:
        birds = [b for b in birds if needs_recheck(manifest["birds"].get(b["sci"]),
                                                   bool(labels.get(b["sci"]) or by_common.get(b["common"].lower())),
                                                   b["sci"] in rechecked)]
    elif not args.redo:
        birds = [b for b in birds if b["sci"] not in manifest["birds"]]
    if args.limit:
        birds = birds[:args.limit]
    fetcher = Fetcher()
    xc_key = os.environ.get("XENO_CANTO_API_KEY", "")
    print(f"{len(birds)} birds to build into {out}", flush=True)
    with model.predict_session(top_k=5, default_confidence_threshold=0.05, n_workers=2) as session:
        for i, bird in enumerate(birds, 1):
            started = time.monotonic()
            try:
                kept = build_bird(bird, fetcher, session, labels, by_common, out, work, xc_key)
            except OutOfBudget:
                print(f"Stopped after {fetcher.total / 2**30:.1f} GB of downloads, to stay well inside "
                      "iNaturalist's limits. Run it again tomorrow to carry on.", flush=True)
                break
            except Exception as e:   # a site down: leave the bird out of sounds.json, for the next run
                said = str(e).replace(xc_key, "<key>") if xc_key else str(e)   # a failed URL carries the key
                print(f"{i}/{len(birds)} {bird['common']}: skipped ({type(e).__name__}: {said})", flush=True)
                continue
            before = {n for s in manifest["birds"].get(bird["sci"], []) for n in entry_files(s)}
            manifest["birds"][bird["sci"]] = kept
            if args.recheck:
                rechecked.add(bird["sci"])
                manifest["rechecked"] = sorted(rechecked)
            save_manifest(manifest, manifest_path)
            remove_unnamed(out, manifest, before)   # recordings and drawings this bird no longer uses
            print(f"{i}/{len(birds)} {bird['common']}: {len(kept)} kept ({fetcher.total / 2**20:.0f} MB so far), scores "
                  f"{[(s['score'], 'confirmed' if s['confirmed'] else 'unconfirmed') for s in kept]}, "
                  f"{time.monotonic() - started:.0f} s", flush=True)


if __name__ == "__main__":   # BirdNET starts helper processes, which import this file again on Windows
    sys.exit(main())
