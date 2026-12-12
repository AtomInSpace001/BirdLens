"""scripts/build_photo_id.py's parts that don't need torch: the label list and
prompts from the US bird list, the not-a-bird prompts, hash-named files and
the manifest the server reads."""
import importlib.util
import json
import tempfile
from pathlib import Path

from django.test import SimpleTestCase

from birds.directory import all_birds

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "build_photo_id.py"
spec = importlib.util.spec_from_file_location("build_photo_id", SCRIPT)
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


class BuildScriptTests(SimpleTestCase):
    def test_one_label_and_prompt_per_bird_on_the_us_list(self):
        labels, prompts = build.bird_labels()
        self.assertEqual(len(labels), len(all_birds()))
        self.assertEqual(len(prompts), len(labels))
        self.assertEqual({label["sci"] for label in labels}, {b.scientific_name for b in all_birds()})
        robin = labels.index({"sci": "Turdus migratorius", "common": "American Robin"})
        self.assertEqual(prompts[robin], "a photo of Animalia Chordata Aves Passeriformes Turdidae Turdus migratorius "
                                         "with common name American Robin.")

    def test_the_prompt_is_bioclips_own_label_style(self):
        self.assertEqual(build.bird_prompt("Strigiformes", "Strigidae", "Strix varia", "Barred Owl"),
                         "a photo of Animalia Chordata Aves Strigiformes Strigidae Strix varia with common name Barred Owl.")

    def test_the_first_generic_prompts_describe_a_bird(self):
        self.assertEqual(build.GENERIC_BIRDS, 2)
        self.assertTrue(all("bird" in p or "Aves" in p for p in build.GENERIC[:build.GENERIC_BIRDS]))
        self.assertFalse(any("bird" in p or "Aves" in p for p in build.GENERIC[build.GENERIC_BIRDS:]))

    def test_files_are_named_by_their_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = build.named(Path(tmp), "labels.", ".json", b"[1]")
            again = build.named(Path(tmp), "labels.", ".json", b"[1]")
            other = build.named(Path(tmp), "labels.", ".json", b"[2]")
            self.assertEqual(first, again)
            self.assertNotEqual(first, other)
            self.assertRegex(first, r"^labels\.[0-9a-f]{10}\.json$")
            self.assertEqual((Path(tmp) / first).read_bytes(), b"[1]")

    def test_the_manifest_names_every_part_and_how_to_feed_the_models(self):
        parts = {"vision": "v.onnx", "detector": "d.onnx", "labels": "l.json", "text": "t.npy", "generic": "g.npy"}
        manifest = build.manifest_for(parts, "abc123", list(parts.values()))
        for key in ("version", "vision", "detector", "labels", "text", "generic"):
            self.assertIn(key, manifest)
        self.assertEqual(manifest["vision"]["file"], "v.onnx")
        self.assertEqual(manifest["vision"]["size"], 224)
        self.assertEqual(manifest["detector"]["bird_class"], 14)
        self.assertEqual(manifest["detector"]["sha256"], build.DETECTOR_SHA256)
        self.assertEqual(manifest["generic_birds"], 2)
        self.assertIn("abc123", manifest["vision"]["source"])
        # The version follows the files: a rebuilt model is a new version
        self.assertNotEqual(manifest["version"], build.manifest_for(parts, "abc123", ["other"])["version"])
        json.dumps(manifest)

    def test_the_readme_names_the_files_and_licences(self):
        parts = {"vision": "v.onnx", "detector": "d.onnx", "labels": "l.json", "text": "t.npy", "generic": "g.npy"}
        text = build.readme(build.manifest_for(parts, "abc", list(parts.values())), parts, 1428)
        for name in ("v.onnx", "d.onnx", "l.json", "t.npy", "g.npy", "1428 birds", "MIT", "Apache 2.0"):
            self.assertIn(name, text)
