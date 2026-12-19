"""Build Photo ID's model folder: by default BIRDLENS_DATA_DIR/photo_id, or --out.

    python scripts/build_photo_id.py --out "C:/Users/me/BirdLensData/photo_id"

Run it from an environment of its own with scripts/requirements-photo-id.txt
(torch, open_clip_torch, onnx, onnxruntime, onnx_ir): BirdLens itself only
needs onnxruntime to run the files this writes, and none of these packages go
into requirements.txt or the Docker image. Takes about two minutes after the
first download of BioCLIP 2 (about 1.7 GB, kept in Hugging Face's cache).

It writes, each file named by its contents' hash so browsers can keep it:
  bioclip2-vision-q4.<hash>.onnx  BioCLIP 2's image half (Imageomics Institute,
                                  MIT licence), weights in 4 bits (about 194 MB):
                                  224 x 224 pixels -> a normalised 768-number summary
  yolox-s.<hash>.onnx             the bird finder, YOLOX-S (Megvii, Apache 2.0),
                                  downloaded from its release and checked
  labels.<hash>.json, text.<hash>.npy
                                  the US birds (birds/data/us_birds.json) and the
                                  summary of each one's description
  generic.<hash>.npy              "a photo of a bird" and everyday things that
                                  aren't birds, for the not-a-bird check
  manifest.json, README.md, LICENSE-bioclip2.txt, LICENSE-yolox.txt
Files from an earlier build are removed.

Measured before building (README, "Photo ID"): the 4-bit copy gave the
full-precision model's first answer on 182 of 186 test bird photos (97.8%),
and on 312 of 322 counting every bird photo tried (96.9%); none of the 10
differences was one either copy was sure of.
"""
import argparse
import hashlib
import json
import os
import sys
import tempfile
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
US_BIRDS = ROOT / "birds" / "data" / "us_birds.json"
MODEL = "hf-hub:imageomics/bioclip-2"
USER_AGENT = "BirdLens/1.0 (+https://github.com/AtomInSpace001/BirdLens)"
DETECTOR_URL = "https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_s.onnx"
DETECTOR_SHA256 = "c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063"
BIOCLIP_LICENSE_URL = "https://raw.githubusercontent.com/Imageomics/bioclip-2/main/LICENSE"
YOLOX_LICENSE_URL = "https://raw.githubusercontent.com/Megvii-BaseDetection/YOLOX/main/LICENSE"
LOGIT_SCALE = 100.0
MEAN = [0.48145466, 0.4578275, 0.40821073]
STD = [0.26862954, 0.26130258, 0.27577711]

# The not-a-bird check: a photo is a bird photo when it's closer to one of the
# first GENERIC_BIRDS prompts than to every other one
GENERIC = [
    "a photo of a bird.", "a photo of Animalia Chordata Aves.",
    "a photo of a person.", "a landscape photo.", "a photo of mountains.", "a photo of a car.",
    "a photo of a building.", "a screenshot.", "a photo of a dog.", "a photo of a flower.",
    "a photo of food.", "a photo of the sky.", "a photo of water.", "a photo of a cat.",
    "a photo of a room.", "a photo of a street.", "a photo of an insect.", "a photo of a mammal.",
    "a photo of a tree.",
]
GENERIC_BIRDS = 2
OUR_FILES = ("bioclip2-vision-", "yolox-s.", "labels.", "text.", "generic.")


def bird_prompt(order: str, family: str, scientific: str, common: str) -> str:
    """BioCLIP 2's own label style: the taxonomy, then the common name."""
    genus, epithet = (scientific.split() + [""])[:2]
    return f"a photo of Animalia Chordata Aves {order} {family} {genus} {epithet} with common name {common}."


def bird_labels(path: Path = US_BIRDS) -> tuple[list[dict], list[str]]:
    """Every bird on the US list, and its prompt, in the list's order."""
    families = json.loads(path.read_text(encoding="utf-8"))["families"]
    labels, prompts = [], []
    for family, info in families.items():
        for common, scientific in info["species"]:
            labels.append({"sci": scientific, "common": common})
            prompts.append(bird_prompt(info["order"], family, scientific, common))
    return labels, prompts


def short_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:10]


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def named(out: Path, stem: str, suffix: str, data: bytes) -> str:
    """Write data as <stem><hash><suffix> and return the name."""
    name = f"{stem}{short_hash(data)}{suffix}"
    (out / name).write_bytes(data)
    return name


def download(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


def manifest_for(parts: dict, revision: str, version_of: list[str]) -> dict:
    """The manifest: what's in the folder, and how to feed the models."""
    version = short_hash("".join(version_of).encode())
    return {
        "version": version,
        "built": date.today().isoformat(),
        "vision": {"file": parts["vision"], "size": 224, "mean": MEAN, "std": STD,
                   "framing": "a square around the bird the finder found, a little larger than its box, "
                              "or the middle square of the photo; resized to 224 x 224",
                   "source": f"{MODEL} (revision {revision}), image half, MatMul weights in 4 bits "
                             "(MatMulNBits, blocks of 32)"},
        "detector": {"file": parts["detector"], "size": 640, "bird_class": 14,
                     "source": DETECTOR_URL, "sha256": DETECTOR_SHA256},
        "labels": parts["labels"], "text": parts["text"], "generic": parts["generic"],
        "generic_birds": GENERIC_BIRDS, "generic_prompts": GENERIC,
        "logit_scale": LOGIT_SCALE,
    }


README = """# Photo ID models for BirdLens

Built by `scripts/build_photo_id.py` on {built}; version {version}.

- `{vision}`: BioCLIP 2's image half (https://huggingface.co/imageomics/bioclip-2,
  Imageomics Institute; MIT licence, LICENSE-bioclip2.txt), exported to ONNX with its
  MatMul weights in 4 bits. Input: 224 x 224 RGB, channels first, normalised with
  CLIP's mean and standard deviation. Output: a normalised 768-number summary.
- `{detector}`: YOLOX-S (https://github.com/Megvii-BaseDetection/YOLOX, Megvii;
  Apache 2.0, LICENSE-yolox.txt), unchanged from its release. COCO class 14 is "bird".
- `{labels}` and `{text}`: the {birds} birds on BirdLens's US list and each one's text
  embedding from BioCLIP 2 (float16).
- `{generic}`: text embeddings of `generic_prompts` in manifest.json, for the
  not-a-bird check.

BirdLens's server runs both models with onnxruntime; its folder-sorting page downloads
both and runs them in the browser with onnxruntime-web.
"""


def readme(manifest: dict, parts: dict, birds: int) -> str:
    return README.format(built=manifest["built"], version=manifest["version"], birds=birds,
                         **{k: parts[k] for k in ("vision", "detector", "labels", "text", "generic")})


def build(out: Path) -> dict:
    import numpy as np
    import onnx
    import open_clip
    import torch
    from onnxruntime.quantization.matmul_nbits_quantizer import MatMulNBitsQuantizer

    out.mkdir(parents=True, exist_ok=True)
    print("Loading BioCLIP 2...", flush=True)
    model, _, _ = open_clip.create_model_and_transforms(MODEL)
    tokenizer = open_clip.get_tokenizer(MODEL)
    model.eval()
    revision = "unknown"
    try:
        from huggingface_hub import HfApi
        revision = HfApi().model_info("imageomics/bioclip-2").sha or revision
    except Exception:
        pass

    class Vision(torch.nn.Module):
        def __init__(self, clip):
            super().__init__()
            self.visual = clip.visual

        def forward(self, pixels):
            f = self.visual(pixels)
            return f / f.norm(dim=-1, keepdim=True)

    parts = {}
    with tempfile.TemporaryDirectory() as tmp:
        fp32 = Path(tmp) / "vision-fp32.onnx"
        print("Exporting the image half...", flush=True)
        torch.onnx.export(Vision(model).eval(), torch.randn(1, 3, 224, 224), str(fp32),
                          input_names=["pixels"], output_names=["embedding"],
                          dynamic_axes={"pixels": {0: "batch"}, "embedding": {0: "batch"}},
                          opset_version=17, do_constant_folding=True, dynamo=False)
        print("Quantizing to 4 bits...", flush=True)
        quantizer = MatMulNBitsQuantizer(onnx.load(str(fp32)), bits=4, block_size=32, is_symmetric=True)
        quantizer.process()
        q4 = Path(tmp) / "vision-q4.onnx"
        onnx.save(quantizer.model.model, str(q4))
        parts["vision"] = named(out, "bioclip2-vision-q4.", ".onnx", q4.read_bytes())

    print("Embedding the labels...", flush=True)
    labels, prompts = bird_labels()
    device = "cuda" if torch.cuda.is_available() else "cpu"   # a graphics card makes this seconds, not minutes
    model = model.to(device)

    def encode(texts):
        with torch.no_grad():
            rows = torch.cat([model.encode_text(tokenizer(texts[i:i + 128]).to(device))
                              for i in range(0, len(texts), 128)]).float()
        return (rows / rows.norm(dim=-1, keepdim=True)).cpu().numpy().astype(np.float16)

    def npy(array) -> bytes:
        import io
        buffer = io.BytesIO()
        np.save(buffer, array)
        return buffer.getvalue()

    parts["labels"] = named(out, "labels.", ".json", json.dumps(labels, ensure_ascii=False).encode("utf-8"))
    parts["text"] = named(out, "text.", ".npy", npy(encode(prompts)))
    parts["generic"] = named(out, "generic.", ".npy", npy(encode(GENERIC)))

    print("Downloading the bird finder...", flush=True)
    detector = download(DETECTOR_URL)
    if hashlib.sha256(detector).hexdigest() != DETECTOR_SHA256:
        raise SystemExit("The bird finder's download doesn't match its known hash; not using it.")
    parts["detector"] = named(out, "yolox-s.", ".onnx", detector)

    manifest = manifest_for(parts, revision, [parts[k] for k in ("vision", "detector", "labels", "text", "generic")])
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    (out / "README.md").write_text(readme(manifest, parts, len(labels)), encoding="utf-8")
    (out / "LICENSE-bioclip2.txt").write_bytes(download(BIOCLIP_LICENSE_URL))
    (out / "LICENSE-yolox.txt").write_bytes(download(YOLOX_LICENSE_URL))

    keep = set(parts.values())
    for path in out.iterdir():
        if path.name.startswith(OUR_FILES) and path.name not in keep:
            path.unlink()
    return manifest


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    default = Path(os.environ.get("BIRDLENS_DATA_DIR") or Path.home() / "BirdLensData") / "photo_id"
    parser.add_argument("--out", type=Path, default=default, help=f"folder to write (default {default})")
    args = parser.parse_args(argv)
    manifest = build(args.out)
    sizes = {p.name: p.stat().st_size for p in args.out.iterdir()}
    for name, size in sorted(sizes.items()):
        print(f"  {name}: {size / 1e6:.1f} MB")
    print(f"Photo ID models, version {manifest['version']}, in {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
