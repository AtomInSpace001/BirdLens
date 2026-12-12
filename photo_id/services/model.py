"""Photo ID's models on the server.

Everything is read from settings.PHOTO_ID_DIR (by default the photo_id folder in
BIRDLENS_DATA_DIR), made by scripts/build_photo_id.py:

  manifest.json   what the folder holds, by file name, size and hash
  vision          BioCLIP 2's image half (ONNX): 224 x 224 pixels -> a
                  normalised 768-number summary of the photo
  detector        the bird finder, YOLOX-S (ONNX): a 640 x 640 letterbox ->
                  boxes for the 80 COCO classes, of which "bird" is one
  labels, text    one row per US bird, in the same order: its names and the
                  summary of its description, worked out once at build time
  generic         "a photo of a bird" and everyday things that aren't birds

The browser runs the same two model files to sort a folder (the sort page), so
a photo gets the same answer either way.

Each worker process loads the models once, on first use, then runs one photo
at a time (PHOTO_ID_PARALLEL) on PHOTO_ID_THREADS threads: a burst of photos
waits its turn instead of crowding out the rest of the site.
"""
import json
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from django.conf import settings

MANIFEST = "manifest.json"
MODEL_SIZE = 224
DETECT_SIZE = 640
PAD = 114
BIRD_CLASS = 14
MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)
# A photo waits at most this long for its turn before the server says it's busy
WAIT_SECONDS = 20


class Unavailable(Exception):
    """The model files aren't there: Photo ID isn't set up on this server."""


class Busy(Exception):
    """Every slot is identifying another photo; try again in a moment."""


@dataclass
class Models:
    version: str
    vision: object          # onnxruntime.InferenceSession
    detector: object
    labels: list[dict]      # {"sci", "common"}, one per row of text
    text: np.ndarray        # (birds, 768) float32, unit length
    generic: np.ndarray     # (prompts, 768) float32, unit length
    generic_birds: int      # the first rows of generic describe a bird
    scale: float            # BioCLIP's logit scale


_manifest_cache: dict = {}
_models: Models | None = None
_load_lock = threading.Lock()
_slots: threading.BoundedSemaphore | None = None


def folder() -> Path:
    return Path(settings.PHOTO_ID_DIR)


def forget() -> None:
    """Drop the loaded models and the cached manifest: they're read again on
    next use. For tests; a server picks up a rebuilt folder when it restarts."""
    global _models, _slots
    with _load_lock:
        _models = None
        _slots = None
        _manifest_cache.clear()


def read_manifest() -> dict | None:
    """The folder's manifest, or None when it's missing or broken. Kept until
    the file changes."""
    path = folder() / MANIFEST
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return None
    cached = _manifest_cache.get(str(path))
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        for key in ("version", "vision", "detector", "labels", "text", "generic"):
            manifest[key]   # noqa: B018 - every part must be named
    except (OSError, ValueError, KeyError, TypeError):
        manifest = None
    _manifest_cache[str(path)] = (stamp, manifest)
    return manifest


def _files(manifest: dict) -> list[str]:
    return [manifest["vision"]["file"], manifest["detector"]["file"], manifest["labels"],
            manifest["text"], manifest["generic"]]


def available() -> bool:
    manifest = read_manifest()
    return bool(manifest) and all((folder() / name).is_file() for name in _files(manifest))


def browser_files() -> dict | None:
    """The model files the sort page downloads: {"vision": {...}, "detector": {...}},
    each with its file name and size in bytes."""
    manifest = read_manifest()
    if not manifest or not available():
        return None
    return {key: {"file": manifest[key]["file"], "bytes": (folder() / manifest[key]["file"]).stat().st_size}
            for key in ("vision", "detector")}


def _session(path: Path):
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = max(1, int(settings.PHOTO_ID_THREADS))
    options.inter_op_num_threads = 1
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def _unit(rows: np.ndarray) -> np.ndarray:
    rows = rows.astype(np.float32)
    return rows / np.linalg.norm(rows, axis=1, keepdims=True)


def models() -> Models:
    """The loaded models, loading them the first time. Raises Unavailable."""
    global _models, _slots
    if _models is not None:
        return _models
    with _load_lock:
        if _models is not None:
            return _models
        manifest = read_manifest()
        if not manifest or not available():
            raise Unavailable("Photo ID's model files aren't in " + str(folder()))
        base = folder()
        labels = json.loads((base / manifest["labels"]).read_text(encoding="utf-8"))
        text = _unit(np.load(base / manifest["text"]))
        generic = _unit(np.load(base / manifest["generic"]))
        if len(labels) != len(text):
            raise Unavailable("The labels and text embeddings don't match")
        _slots = threading.BoundedSemaphore(max(1, int(settings.PHOTO_ID_PARALLEL)))
        _models = Models(
            version=manifest["version"],
            vision=_session(base / manifest["vision"]["file"]),
            detector=_session(base / manifest["detector"]["file"]),
            labels=labels, text=text, generic=generic,
            generic_birds=int(manifest.get("generic_birds", 2)),
            scale=float(manifest.get("logit_scale", 100.0)),
        )
        return _models


def _run(session, feeds: dict):
    if not _slots.acquire(timeout=WAIT_SECONDS):
        raise Busy("Every Photo ID slot is busy")
    try:
        return session.run(None, feeds)
    finally:
        _slots.release()


# ---------------------------------------------------------------------------
# Pixels in, numbers out
# ---------------------------------------------------------------------------

def model_pixels(rgb: np.ndarray) -> np.ndarray:
    """224 x 224 x 3 RGB (0-255) -> BioCLIP's input, channels first and normalised,
    exactly as the browser's modelInput makes it."""
    a = (rgb.astype(np.float32) / 255.0 - MEAN) / STD
    return a.transpose(2, 0, 1)


def embed(rgb: np.ndarray) -> np.ndarray:
    """The photo's 768-number summary, from its 224 x 224 x 3 RGB square."""
    m = models()
    out = _run(m.vision, {"pixels": model_pixels(rgb)[None]})[0][0]
    return out.astype(np.float32)


def letterbox(rgb: np.ndarray) -> tuple[np.ndarray, float]:
    """The bird finder's input from an RGB photo already scaled to fit 640 x 640:
    placed at the top left on grey, blue-green-red, 0-255."""
    h, w = rgb.shape[:2]
    if max(h, w) > DETECT_SIZE:
        raise ValueError("Scale the photo to fit 640 x 640 first")
    canvas = np.full((DETECT_SIZE, DETECT_SIZE, 3), PAD, dtype=np.float32)
    canvas[:h, :w] = rgb[:, :, ::-1]
    return canvas.transpose(2, 0, 1)[None], 1.0


def _grid() -> tuple[np.ndarray, np.ndarray]:
    cells, strides = [], []
    for stride in (8, 16, 32):
        n = DETECT_SIZE // stride
        ys, xs = np.meshgrid(np.arange(n), np.arange(n), indexing="ij")
        cells.append(np.stack((xs, ys), 2).reshape(-1, 2))
        strides.append(np.full((n * n, 1), stride))
    return np.concatenate(cells).astype(np.float32), np.concatenate(strides).astype(np.float32)


GRID, STRIDES = _grid()


def _overlap(a, b) -> float:
    w = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    h = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = w * h
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def decode_birds(output: np.ndarray, scale: float = 1.0, min_score: float = 0.1) -> list[dict]:
    """Birds in the bird finder's answer (8400 rows of 85), surest first, in the
    photo's pixels: [{"score", "box": [x1, y1, x2, y2]}]. The browser's
    findBirds does the same."""
    out = output.reshape(-1, 85)
    score = out[:, 4] * out[:, 5 + BIRD_CLASS]
    keep = np.flatnonzero(score >= min_score)
    if not keep.size:
        return []
    xy = (out[keep, :2] + GRID[keep]) * STRIDES[keep]
    wh = np.exp(out[keep, 2:4]) * STRIDES[keep]
    boxes = np.concatenate([xy - wh / 2, xy + wh / 2], axis=1) / scale
    found = sorted(({"score": float(s), "box": [float(v) for v in b]} for s, b in zip(score[keep], boxes)),
                   key=lambda f: -f["score"])
    kept: list[dict] = []
    for f in found:
        if all(_overlap(k["box"], f["box"]) <= 0.45 for k in kept):
            kept.append(f)
    return kept


def find_birds(rgb: np.ndarray) -> list[dict]:
    """Birds in an RGB photo scaled to fit 640 x 640, surest first."""
    m = models()
    x, scale = letterbox(rgb)
    out = _run(m.detector, {"images": x})[0]
    return decode_birds(out, scale)
