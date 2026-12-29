"""Rebuild birds/data/look_alikes.json: the birds each US bird is easily taken for.

They come from photos. For each bird: up to 8 of its photos on iNaturalist that
LeBird may show, the bird in each found and cropped as Photo ID does it, and
Photo ID's model's summary of how it looks. The nearest birds to a bird's
average summary are its look-alikes, if they're near enough: its own family's
more readily than others (nearest).

    PHOTO_ID_THREADS=8 python manage.py build_look_alikes

Needs Photo ID's models (scripts/build_photo_id.py) and Pillow (requirements-dev.txt).
It takes 2 to 3 hours, nearly all of it the model's. Stop it whenever you like: each
bird's summaries are kept in --work, and the next run carries on. Photos are never
saved. Run it again when birds/data/us_birds.json changes, then run the tests: they
fail if birds known to be mixed up are no longer each other's look-alikes.

Corrections go in the file's "add" and "remove", as pairs of birds. A rebuild keeps them.
"""
import io
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import numpy as np
import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from birds.look_alikes import LOOK_ALIKES_PATH
from birds.utils import inat_taxa, us_families
from core.lookups import ServiceBusy, ask
from photo_id.services import model
from photo_id.services.ranking import BOX_SCORE
from sightings.services import inaturalist

PHOTOS = 8          # photos of each bird
FEWEST = 3          # with fewer usable ones than this among its chosen photos, ask for people's sightings too
NEAREST = 10        # look-alikes kept for each bird
# How alike two birds' photos must be, from -1 to 1, and what being of one family adds when putting
# them in order. The model also sees where a photo was taken: at a feeder a Downy Woodpecker is
# like a Blue Jay, so birds of different families must be more alike to count. Set by 159 pairs
# field guides treat as confusing: 91% are kept, against 4% of 25 pairs nobody would confuse.
ALIKE, ALIKE_ELSEWHERE, SAME_FAMILY = .35, .65, .15
CONTEXT = 1.3       # the square around a found bird, as the browser frames it (photo_id_core.html)
API_GAP = 1.2       # seconds between questions: iNaturalist asks for about one a second
# iNaturalist may block for good past 5 GB of media an hour. Photos at this size are about 90 KB and
# at most one bird's are fetched ahead of the model, which takes 5 seconds or more a bird: 0.5 GB an hour.
FILES_AT_ONCE = 3
LEAST_PER_BIRD = 3  # seconds, however fast the computer: 1 GB an hour at the very most
RETRY_GAP = 20
MOST_BYTES = 3_000_000
OBSERVATIONS_URL = "https://api.inaturalist.org/v1/observations"


def crop_square(box, width: int, height: int) -> tuple[float, float, float]:
    """(x, y, side) of the square around a found bird, as the browser's cropSquare gives it."""
    side = min(max(box[2] - box[0], box[3] - box[1]) * CONTEXT, max(width, height))

    def along(centre, length):
        if side >= length:
            return (length - side) / 2
        return min(max(centre - side / 2, 0), length - side)

    return along((box[0] + box[2]) / 2, width), along((box[1] + box[3]) / 2, height), side


def summarise(data: bytes) -> np.ndarray | None:
    """How the bird in a photo looks, in 768 numbers; None when no bird is found in it
    (a nest, an egg, a feather) or it can't be read."""
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as opened:
            photo = opened.convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    copy = photo.copy()
    copy.thumbnail((model.DETECT_SIZE, model.DETECT_SIZE), Image.Resampling.BILINEAR)
    found = model.find_birds(np.asarray(copy))
    if not found or found[0]["score"] < BOX_SCORE:
        return None
    k = photo.width / copy.width
    x, y, side = crop_square([v * k for v in found[0]["box"]], photo.width, photo.height)
    # Any part of the square beyond the photo's edge stays black
    square = photo.crop((round(x), round(y), round(x + side), round(y + side)))
    square = square.resize((model.MODEL_SIZE, model.MODEL_SIZE), Image.Resampling.BICUBIC)
    return model.embed(np.asarray(square))


def unit(rows: np.ndarray) -> np.ndarray:
    return rows / np.linalg.norm(rows, axis=1, keepdims=True)


def nearest(summaries: dict[str, np.ndarray], families: dict[str, str], most: int = NEAREST) -> dict[str, list[str]]:
    """{bird: the birds near enough to it in looks, nearest first}, from each bird's
    photos' summaries and its family. A bird like no other has none."""
    names = sorted(summaries)
    means = np.stack([unit(summaries[name]).mean(axis=0) for name in names])
    # What every bird photo shares says nothing about which birds look alike
    means = unit(means - means.mean(axis=0))
    alike = means @ means.T
    family = np.array([families[name] for name in names])
    related = family[:, None] == family[None, :]
    enough = alike >= np.where(related, ALIKE, ALIKE_ELSEWHERE)
    np.fill_diagonal(enough, False)
    order = np.argsort(-(alike + SAME_FAMILY * related), axis=1)
    return {name: [names[j] for j in order[i] if enough[i, j]][:most] for i, name in enumerate(names)}


def write(path: Path, birds: dict[str, list[str]], add: list, remove: list) -> None:
    """The file, one bird or pair to a line, so a rebuild reads well in a diff."""
    def listed(rows: list[str], ends: str) -> str:
        return ends[0] + "\n    " + ",\n    ".join(rows) + "\n  " + ends[1] if rows else ends

    def pairs(entries: list) -> str:
        return listed([json.dumps(pair) for pair in entries], "[]")

    text = (f'{{\n  "built": "{date.today().isoformat()}",\n'
            '  "source": "How each bird looks in its iNaturalist photos, by Photo ID\'s model (BioCLIP 2)",\n'
            f'  "add": {pairs(add)},\n  "remove": {pairs(remove)},\n'
            f'  "birds": {listed([f"{json.dumps(k)}: {json.dumps(v)}" for k, v in sorted(birds.items())], "{}")}\n}}\n')
    json.loads(text)
    path.write_text(text, encoding="utf-8", newline="\n")


class Command(BaseCommand):
    help = "Rebuild birds/data/look_alikes.json (birds that look alike) from iNaturalist's photos and Photo ID's model."

    def add_arguments(self, parser):
        parser.add_argument("--work", type=Path, default=Path(settings.BIRDLENS_DATA_DIR) / "look_alikes",
                            help="where each bird's summaries are kept, so a stopped run can carry on")
        parser.add_argument("--first", nargs="*", default=[], metavar="NAME",
                            help="birds (scientific names) to do before the rest")
        parser.add_argument("--only-compare", action="store_true",
                            help="write the file from the summaries already kept, asking for no photos")

    def handle(self, *args, work, first, only_compare, **options):
        if not only_compare:
            self.summarise_all(work, first)
        families = {sci: name for name, family in us_families().items() for _, sci in family["species"]}
        summaries = {}
        for path in work.glob("*.npy"):
            rows = np.load(path)
            if path.stem in families and len(rows):
                summaries[path.stem] = rows
        if len(summaries) < 2:
            raise CommandError(f"No birds' summaries in {work}")
        old = json.loads(LOOK_ALIKES_PATH.read_text(encoding="utf-8")) if LOOK_ALIKES_PATH.exists() else {}
        birds = nearest(summaries, families)
        write(LOOK_ALIKES_PATH, birds, old.get("add", []), old.get("remove", []))
        self.stdout.write(f"Wrote {len(birds)} of {len(families)} birds to {LOOK_ALIKES_PATH}, "
                          f"{sum(not others for others in birds.values())} of them like no other")

    def summarise_all(self, work: Path, first: list[str]) -> None:
        try:
            import PIL  # noqa: F401
        except ImportError:
            raise CommandError("Install Pillow first: pip install -r requirements-dev.txt") from None
        if not model.available():
            raise CommandError(f"Photo ID's models aren't in {model.folder()}: run scripts/build_photo_id.py first")
        work.mkdir(parents=True, exist_ok=True)
        taxa = inat_taxa()
        names = [sci for family in us_families().values() for _, sci in family["species"] if sci in taxa]
        todo = [sci for sci in dict.fromkeys([*first, *names]) if sci in taxa and not (work / f"{sci}.npy").exists()]
        self.stdout.write(f"{len(todo)} of {len(names)} birds to do")
        photos = self.chosen_photos({sci: taxa[sci] for sci in todo})
        started = time.monotonic()
        with ThreadPoolExecutor(1) as pool:   # the next bird's photos come while the model works on this one's
            coming = [pool.submit(self.download, taxa[sci], photos.get(sci, [])) for sci in todo[:1]]
            for i, sci in enumerate(todo):
                try:
                    files = coming.pop().result()
                except requests.RequestException as e:
                    raise CommandError(f"Stopped at {sci}, as iNaturalist couldn't be asked ({type(e).__name__}). "
                                       "Run it again later to carry on.") from None
                if i + 1 < len(todo):
                    after = todo[i + 1]
                    coming.append(pool.submit(self.download, taxa[after], photos.get(after, [])))
                rows = [row for row in map(summarise, files) if row is not None]
                part = work / f"{sci}.part"
                with part.open("wb") as f:
                    np.save(f, np.array(rows, dtype=np.float32).reshape(-1, 768))
                part.replace(work / f"{sci}.npy")
                if i % 25 == 0 or i + 1 == len(todo):
                    left = (time.monotonic() - started) / (i + 1) * (len(todo) - i - 1) / 60
                    self.stdout.write(f"{i + 1}/{len(todo)} {sci}: {len(rows)} of {len(files)} photos, "
                                      f"about {left:.0f} minutes left")
                    self.stdout.flush()

    def chosen_photos(self, taxa: dict[str, int]) -> dict[str, list[str]]:
        """Each bird's photos that LeBird may show, in the order iNaturalist's curators put them."""
        names, found = list(taxa), {}
        for i in range(0, len(names), inaturalist.PHOTOS_PER_REQUEST):
            batch = names[i:i + inaturalist.PHOTOS_PER_REQUEST]
            answer = inaturalist.fetch_usable_photos([taxa[sci] for sci in batch], PHOTOS)
            found.update({sci: [p["photo_url"] for p in answer[taxa[sci]]] for sci in batch})
            time.sleep(API_GAP)
        return found

    def download(self, taxon_id: int, urls: list[str]) -> list[bytes]:
        if len(urls) < FEWEST:
            urls = list(dict.fromkeys([*urls, *self.sightings(taxon_id)]))[:PHOTOS]
        started = time.monotonic()
        with ThreadPoolExecutor(FILES_AT_ONCE) as pool:
            files = [data for data in pool.map(self.file, urls) if data]
        time.sleep(max(0, LEAST_PER_BIRD - (time.monotonic() - started)))
        return files

    def file(self, url: str) -> bytes | None:
        """A photo, or None when it's gone or too big. Raises requests.RequestException when
        iNaturalist can't be reached or won't answer: the run stops, and carries on another time."""
        for tries_left in (2, 1, 0):
            try:
                with ask(url, stream=True, timeout=(5, 30)) as response:
                    return response.content if int(response.headers.get("Content-Length") or 0) <= MOST_BYTES else None
            except ServiceBusy:
                raise
            except requests.RequestException as e:
                if e.response is not None and e.response.status_code in (404, 410):
                    return None
                if not tries_left:
                    raise
                time.sleep(RETRY_GAP)

    def sightings(self, taxon_id: int) -> list[str]:
        """The first photo of each of the bird's best-liked sightings, those LeBird may show."""
        time.sleep(API_GAP)
        answer = ask(OBSERVATIONS_URL, timeout=(5, 30), params={
            "taxon_id": taxon_id, "quality_grade": "research", "order_by": "votes", "per_page": PHOTOS,
            "photo_license": ",".join(sorted(inaturalist.USABLE_LICENCES - {"pd"}))}).json()
        photos = [(result.get("photos") or [None])[0] for result in answer.get("results") or []]
        return [p["photo_url"] for p in inaturalist.usable_photos(photos, PHOTOS)]
