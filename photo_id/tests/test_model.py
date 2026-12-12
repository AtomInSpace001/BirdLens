"""Photo ID's models on the server: the folder's manifest, loading the models
once and only when needed, feeding them pixels as the browser does, reading
the bird finder's answer, and taking turns."""
import json
import os
import time
from unittest import mock

import numpy as np
from django.test import SimpleTestCase

from photo_id.services import model

from .fixtures import FINDER_BIRDS, finder_output
from .helpers import VERSION, PhotoIdFolder


class ManifestTests(PhotoIdFolder, SimpleTestCase):
    def test_a_complete_folder_is_available(self):
        self.assertTrue(model.available())
        self.assertEqual(model.read_manifest()["version"], VERSION)
        self.assertEqual(model.browser_files(), {"vision": {"file": "vision.onnx", "bytes": 12},
                                                 "detector": {"file": "detector.onnx", "bytes": 15}})

    def test_no_folder_or_a_missing_file_is_not_available(self):
        (self.folder / "text.npy").unlink()
        self.assertFalse(model.available())
        self.assertIsNone(model.browser_files())
        with self.settings(PHOTO_ID_DIR=str(self.folder / "nowhere")):
            self.assertIsNone(model.read_manifest())
            self.assertFalse(model.available())

    def test_a_broken_or_incomplete_manifest_is_ignored(self):
        path = self.folder / "manifest.json"
        path.write_text("{not json", encoding="utf-8")
        self.assertIsNone(model.read_manifest())
        manifest = dict(self.manifest)
        del manifest["generic"]
        path.write_text(json.dumps(manifest), encoding="utf-8")
        os.utime(path, ns=(time.time_ns(), time.time_ns() + 1_000_000))
        self.assertIsNone(model.read_manifest())

    def test_the_manifest_is_read_again_when_it_changes(self):
        self.assertEqual(model.read_manifest()["version"], VERSION)
        path = self.folder / "manifest.json"
        path.write_text(json.dumps({**self.manifest, "version": "newer"}), encoding="utf-8")
        later = time.time_ns() + 5_000_000_000
        os.utime(path, ns=(later, later))
        self.assertEqual(model.read_manifest()["version"], "newer")


class LoadingTests(PhotoIdFolder, SimpleTestCase):
    def test_models_load_on_first_use_and_only_once(self):
        self.session_factory.assert_not_called()
        first = model.models()
        self.assertEqual(self.session_factory.call_count, 2)   # the bird-ID model and the finder
        self.assertIs(model.models(), first)
        self.assertEqual(self.session_factory.call_count, 2)
        self.assertEqual(first.version, VERSION)
        self.assertEqual(len(first.labels), 5)
        self.assertEqual(first.text.dtype, np.float32)
        np.testing.assert_allclose(np.linalg.norm(first.text, axis=1), 1, rtol=1e-6)

    def test_missing_files_mean_unavailable(self):
        (self.folder / "vision.onnx").unlink()
        with self.assertRaises(model.Unavailable):
            model.models()

    def test_labels_that_dont_match_the_text_mean_unavailable(self):
        (self.folder / "labels.json").write_text(json.dumps([{"sci": "Turdus migratorius", "common": "American Robin"}]),
                                                 encoding="utf-8")
        with self.assertRaises(model.Unavailable):
            model.models()


class PixelTests(PhotoIdFolder, SimpleTestCase):
    def test_the_photo_is_normalised_as_the_browser_does_it(self):
        rgb = np.full((224, 224, 3), 128, dtype=np.uint8)
        rgb[0, 0] = (255, 0, 10)
        x = model.model_pixels(rgb)
        self.assertEqual(x.shape, (3, 224, 224))
        self.assertAlmostEqual(float(x[0, 5, 5]), (128 / 255 - 0.48145466) / 0.26862954, places=5)
        self.assertAlmostEqual(float(x[0, 0, 0]), (1 - 0.48145466) / 0.26862954, places=5)
        self.assertAlmostEqual(float(x[2, 0, 0]), (10 / 255 - 0.40821073) / 0.27577711, places=5)

    def test_embed_feeds_one_photo_and_returns_its_summary(self):
        out = model.embed(np.zeros((224, 224, 3), dtype=np.uint8))
        self.assertEqual(out.shape, (768,))
        self.assertEqual(out.dtype, np.float32)
        fed = self.vision.fed[0]["pixels"]
        self.assertEqual(fed.shape, (1, 3, 224, 224))
        self.assertEqual(fed.dtype, np.float32)

    def test_the_finder_sees_the_copy_at_the_top_left_of_grey_in_blue_green_red(self):
        rgb = np.zeros((2, 3, 3), dtype=np.uint8)
        rgb[..., 0], rgb[..., 1], rgb[..., 2] = 200, 100, 50
        x, scale = model.letterbox(rgb)
        self.assertEqual(x.shape, (1, 3, 640, 640))
        self.assertEqual(scale, 1.0)
        self.assertTrue(np.all(x[0, :, :2, :3] == np.array([50, 100, 200])[:, None, None]))
        self.assertTrue(np.all(x[0, :, 2:, :] == 114))
        self.assertTrue(np.all(x[0, :, :, 3:] == 114))
        with self.assertRaises(ValueError):
            model.letterbox(np.zeros((10, 641, 3), dtype=np.uint8))


class FinderTests(PhotoIdFolder, SimpleTestCase):
    def test_birds_are_read_from_the_finders_answer_surest_first(self):
        birds = model.decode_birds(finder_output())
        self.assertEqual(len(birds), len(FINDER_BIRDS))
        for got, want in zip(birds, FINDER_BIRDS):
            self.assertAlmostEqual(got["score"], want["score"], places=5)
            np.testing.assert_allclose(got["box"], want["box"], atol=1e-3)

    def test_boxes_are_given_in_the_photos_pixels(self):
        birds = model.decode_birds(finder_output(), scale=0.5)
        np.testing.assert_allclose(birds[0]["box"], [136, 308, 200, 340], atol=1e-3)

    def test_nothing_sure_enough_is_no_bird(self):
        self.assertEqual(model.decode_birds(finder_output(), min_score=0.8), [])
        self.assertEqual(model.decode_birds(np.zeros((1, 8400, 85), dtype=np.float32)), [])

    def test_find_birds_runs_the_finder_on_the_copy(self):
        self.detector.output = finder_output()
        birds = model.find_birds(np.zeros((300, 400, 3), dtype=np.uint8))
        self.assertEqual(len(birds), 2)
        self.assertEqual(self.detector.fed[0]["images"].shape, (1, 3, 640, 640))


class TurnTests(PhotoIdFolder, SimpleTestCase):
    def test_a_photo_waits_its_turn_and_then_hears_the_server_is_busy(self):
        model.models()
        self.assertTrue(model._slots.acquire(timeout=1))   # another photo is being identified
        try:
            with mock.patch.object(model, "WAIT_SECONDS", 0.01):
                with self.assertRaises(model.Busy):
                    model.embed(np.zeros((224, 224, 3), dtype=np.uint8))
        finally:
            model._slots.release()
        self.assertEqual(model.embed(np.zeros((224, 224, 3), dtype=np.uint8)).shape, (768,))
