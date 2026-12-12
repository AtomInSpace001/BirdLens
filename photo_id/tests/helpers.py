"""A stand-in for Photo ID's model folder: five real birds, text embeddings
that are one axis each, and fake onnxruntime sessions, so the tests never need
the real models (230 MB) and run in milliseconds.

With scale 1 and one axis per bird, a photo summary's first five numbers are
the birds' scores before the softmax: summary(probs) makes a summary whose
probabilities are exactly probs. Axes 10 to 12 are the generic prompts
("a photo of a bird", "... Aves", "a photo of a person"), for the not-a-bird
check.
"""
import json
import math
import tempfile
from pathlib import Path
from unittest import mock

import numpy as np
from django.test.utils import override_settings

from photo_id.services import model, ranking

BIRDS = [
    {"sci": "Dryobates pubescens", "common": "Downy Woodpecker"},
    {"sci": "Leuconotopicus villosus", "common": "Hairy Woodpecker"},
    {"sci": "Turdus migratorius", "common": "American Robin"},
    {"sci": "Strix nebulosa", "common": "Great Gray Owl"},      # eBird hides its reports
    {"sci": "Columba livia", "common": "Rock Pigeon"},          # the data leaves it out
]
DOWNY, HAIRY, ROBIN, OWL, PIGEON = range(5)
DIM = 768
GENERIC_AXES = (10, 11, 12)   # bird, bird, person
VERSION = "testmodel1"


def axis(i: int) -> np.ndarray:
    v = np.zeros(DIM, dtype=np.float32)
    v[i] = 1
    return v


def summary(probs, bird_photo=True) -> np.ndarray:
    """A photo summary whose bird probabilities (at scale 1) are probs, and
    which the generic prompts call a bird photo or a photo of a person."""
    v = np.zeros(DIM, dtype=np.float32)
    for i, p in enumerate(probs):
        v[i] = math.log(p) if p > 0 else -50
    v[GENERIC_AXES[0] if bird_photo else GENERIC_AXES[2]] = 60
    return v


def write_folder(path: Path, version: str = VERSION) -> dict:
    """The files scripts/build_photo_id.py writes, with stand-in models."""
    path.mkdir(parents=True, exist_ok=True)
    (path / "vision.onnx").write_bytes(b"vision model")
    (path / "detector.onnx").write_bytes(b"detector model!")
    (path / "labels.json").write_text(json.dumps(BIRDS), encoding="utf-8")
    np.save(path / "text.npy", np.stack([axis(i) for i in range(len(BIRDS))]).astype(np.float16))
    np.save(path / "generic.npy", np.stack([axis(i) for i in GENERIC_AXES]).astype(np.float16))
    manifest = {
        "version": version,
        "vision": {"file": "vision.onnx", "size": 224},
        "detector": {"file": "detector.onnx", "size": 640, "bird_class": 14},
        "labels": "labels.json", "text": "text.npy", "generic": "generic.npy",
        "generic_birds": 2, "logit_scale": 1.0,
    }
    (path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return manifest


class FakeSession:
    """onnxruntime.InferenceSession's run(), answering with a fixed output and
    remembering what it was fed."""

    def __init__(self, output):
        self.output = output
        self.fed = []

    def run(self, names, feeds):
        self.fed.append(feeds)
        return [self.output]


def no_birds_output() -> np.ndarray:
    return np.zeros((1, 8400, 85), dtype=np.float32)


class PhotoIdFolder:
    """A mixin for TestCases: a fresh model folder in PHOTO_ID_DIR for each
    test, fake sessions (self.vision, self.detector), and no cached state."""

    vision_output = None    # set per test: (1, 768) float32
    detector_output = None  # (1, 8400, 85) float32

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name) / "photo_id"
        self.manifest = write_folder(self.folder)
        self._settings = override_settings(PHOTO_ID_DIR=str(self.folder))
        self._settings.enable()
        model.forget()
        ranking.clear_caches()
        self.vision = FakeSession(np.asarray([summary([0.9, 0.05, 0.03, 0.01, 0.01])]))
        self.detector = FakeSession(no_birds_output())
        sessions = {"vision.onnx": self.vision, "detector.onnx": self.detector}
        self._session = mock.patch.object(model, "_session", side_effect=lambda path: sessions[Path(path).name])
        self.session_factory = self._session.start()

    def tearDown(self):
        self._session.stop()
        model.forget()
        ranking.clear_caches()
        self._settings.disable()
        self._tmp.cleanup()
        super().tearDown()
