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
   and saves it as AAC in .m4a, with a spectrogram drawn as a .webp
6. writes sounds.json: each bird's recordings, credits and licences

    python -m venv sounds-env
    sounds-env/Scripts/python -m pip install -r scripts/requirements-sounds.txt
    sounds-env/Scripts/python scripts/build_sounds.py --out "<BIRDLENS_DATA_DIR>/sounds"

It saves sounds.json after every bird, so it can be stopped and run again to
carry on (--redo starts birds again). Downloads, about 10 GB, are kept in --work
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
# practices), so a run keeps well inside: 2 GB an hour, and it stops after 15 GB, to carry on
# another day. All 1,428 birds take about 10 GB.
HOURLY_BYTES = 2 << 30
RUN_BYTES = 15 << 30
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


def pick(scored: list[dict], keep: int = KEEP) -> list[dict]:
    """The best `keep`, confirmed ones first, from different recordists where there are enough good ones;
    none scoring under MIN_SCORE, unless that leaves nothing: then the one best."""
    ranked = sorted((c for c in scored if c["score"] > 0), key=lambda c: (not c["confirmed"], -c["score"]))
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


# The Twilight colours: the card's surface, through blue hour, to amber and its pale end. Faint sound
# stays near the surface, so a quiet background reads as the card, not as a haze.
STOPS = [(0.0, (0x31, 0x4d, 0x48)), (0.5, (0x3d, 0x5f, 0x86)), (0.8, (0xf5, 0xcc, 0x72)), (1.0, (0xfb, 0xf3, 0xdc))]
SPEC_TOP_HZ = 11000
SPEC_STRETCH = 0.7       # pitch goes up as (height ** (1 / 0.7)): low voices get room, songbirds stay mid
SPEC_RANGE_DB = 50       # shown below the loudest sound
SPEC_SIZE = (800, 200)   # drawn at twice the size it shows


def colours(v: np.ndarray) -> np.ndarray:
    out = np.zeros(v.shape + (3,), np.float32)
    for (a, ca), (b, cb) in zip(STOPS, STOPS[1:]):
        m = (v >= a) & (v <= b)
        t = ((v - a) / (b - a))[m][:, None]
        out[m] = np.array(ca) * (1 - t) + np.array(cb) * t
    return out.astype(np.uint8)


def shading(db: np.ndarray, freqs: np.ndarray) -> np.ndarray:
    """0 to 1 for each moment and pitch: hum turned down, then the 50 dB under the loudest sound,
    curved so the background stays dark; nothing under 150 Hz, where wind and traffic rumble."""
    keep = freqs >= LOW_CUT_HZ
    db = without_hum(db, keep)
    top = np.percentile(db[:, keep], 99.9)
    v = np.clip((db - (top - SPEC_RANGE_DB)) / SPEC_RANGE_DB, 0, 1) ** 2.2
    v[:, ~keep] = 0
    return v


def stretched_rows(v: np.ndarray, freqs: np.ndarray, rows: int) -> np.ndarray:
    """The pitches resampled to `rows` rows, bottom first, on the stretched scale up to SPEC_TOP_HZ:
    an owl's hoot (400 Hz) a tenth of the way up instead of a few pixels, 4 kHz near the middle."""
    wanted = SPEC_TOP_HZ * (np.arange(rows) / (rows - 1)) ** (1 / SPEC_STRETCH)
    at = np.interp(wanted, freqs, np.arange(len(freqs)))
    low = np.floor(at).astype(int)
    high = np.minimum(low + 1, len(freqs) - 1)
    weight = at - low
    return v[:, low] * (1 - weight) + v[:, high] * weight


def spectrogram_image(audio: np.ndarray, rate: int):
    """Time across, pitch up on the stretched scale to 11 kHz, in the card's colours."""
    from PIL import Image
    width, height = SPEC_SIZE
    n = 2048   # fine enough in pitch for low voices, once stretched
    db, freqs = stft_db(audio, rate, n, max(64, (len(audio) - n) // (width * 2) or 64))
    v = stretched_rows(shading(db, freqs), freqs, height)
    return Image.fromarray(colours(v.T[::-1]), "RGB").resize((width, height), Image.LANCZOS)


def save_spectrogram(audio: np.ndarray, rate: int, out: Path):
    part = out.with_name(out.stem + ".part" + out.suffix)
    spectrogram_image(audio, rate).save(part, "WEBP", quality=80, method=6)
    part.replace(out)


def save_manifest(manifest: dict, path: Path):
    part = path.with_suffix(".part")
    part.write_text(json.dumps(manifest, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    part.replace(path)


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
    for c in pick(scored):
        whole, start = c["whole"], c["start"]
        audio = decode(c["raw"], OUT_RATE)
        if not whole:
            audio = audio[int(start * OUT_RATE): int((start + CLIP_S) * OUT_RATE)]
        audio = even_loudness(audio)
        encode(audio, out / f"{c['key']}.m4a")
        save_spectrogram(audio, OUT_RATE, out / f"{c['key']}.webp")
        kept.append({
            "file": f"{c['key']}.m4a", "spectrogram": f"{c['key']}.webp",
            "label": c["label"], "page": c["page"], "recordist": c["recordist"], "place": c["place"],
            "catalogue": c["catalogue"], "licence": c["licence"], "licence_url": c["licence_url"],
            "source": c["source"], "length": length_text(len(audio) / OUT_RATE),
            "shortened": None if whole else f"{length_text(start)} to {length_text(start + CLIP_S)} "
                                            f"of {length_text(c['seconds'])}",
            "score": c["score"], "confirmed": c["confirmed"],
        })
    return kept


def us_birds() -> list[dict]:
    families = json.loads(US_BIRDS.read_text(encoding="utf-8"))["families"]
    return [{"sci": sci, "common": common} for info in families.values() for common, sci in info["species"]]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    default_data = os.environ.get("BIRDLENS_DATA_DIR") or str(Path.home() / "BirdLensData")
    parser.add_argument("--out", default=str(Path(default_data) / "sounds"))
    parser.add_argument("--work", default=str(Path.home() / "lebird-sounds-work"),
                        help="where downloads are kept, out of the data folder")
    parser.add_argument("--only", default="", help="scientific names, comma-separated")
    parser.add_argument("--limit", type=int, default=0, help="stop after this many birds")
    parser.add_argument("--redo", action="store_true", help="build birds already in sounds.json again")
    args = parser.parse_args(argv)

    out = Path(args.out)
    work = Path(args.work)
    out.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    manifest_path = out / "sounds.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    manifest.setdefault("birds", {})
    manifest.update({"built": date.today().isoformat(), "model": "BirdNET 2.4 (CC BY-NC-SA 4.0), to choose only"})

    birds = us_birds()
    if args.only:
        wanted = {s.strip() for s in args.only.split(",")}
        birds = [b for b in birds if b["sci"] in wanted]
    if not args.redo:
        birds = [b for b in birds if b["sci"] not in manifest["birds"]]
    if args.limit:
        birds = birds[:args.limit]

    import birdnet
    model = birdnet.load("acoustic", "2.4", "tf", library="litert")
    labels = birdnet_labels(model)
    by_common = {name.split("_")[-1].lower(): name for name in model.species_list}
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
                print(f"{i}/{len(birds)} {bird['common']}: skipped ({type(e).__name__}: {e})", flush=True)
                continue
            old = {s["file"] for s in manifest["birds"].get(bird["sci"], [])} - {s["file"] for s in kept}
            for name in old:   # recordings this bird no longer uses
                for f in (out / name, out / name.replace(".m4a", ".webp")):
                    f.unlink(missing_ok=True)
            manifest["birds"][bird["sci"]] = kept
            save_manifest(manifest, manifest_path)
            print(f"{i}/{len(birds)} {bird['common']}: {len(kept)} kept ({fetcher.total / 2**20:.0f} MB so far), scores "
                  f"{[(s['score'], 'confirmed' if s['confirmed'] else 'unconfirmed') for s in kept]}, "
                  f"{time.monotonic() - started:.0f} s", flush=True)


if __name__ == "__main__":   # BirdNET starts helper processes, which import this file again on Windows
    sys.exit(main())
