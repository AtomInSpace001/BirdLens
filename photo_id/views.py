"""Photo ID's pages and calls.

One photo (the identify page; works on phones): the browser shows the photo,
sends a copy scaled to fit 640 pixels to find/ for the bird finder, frames the
bird it picks (or the box the person draws) as 224 x 224 pixels and sends that
to identify/ with the photo's day and its place rounded to about 10 km. Both
copies are raw pixels, three bytes (red, green, blue) for each, row by row, so
the models here see exactly what the sort page's models see in the browser, and
the server never decodes an image file from a stranger. Neither copy is kept:
each is read from the request into memory, used once and dropped.

Sorting a folder (the sort page): the browser runs the same models itself and
sends only each photo's 768-number summary to rank/, which answers with the
same ranking as identify/. The photos never leave the computer.
"""
import base64
import binascii
import json
import math
from datetime import date, timedelta

import numpy as np
from django.conf import settings
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import render
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csp import csp_override
from django.views.decorators.http import require_GET, require_POST

from birds.directory import all_birds
from core.content_policy import WITH_MODELS
from core.allowance import back_on, model_can_go
from core.limits import HOUR, count, visitor
from core.lookups import run_all
from sightings.services.inaturalist import get_taxon_profile

from users.recap import shoot_places

from .services import model, ranking

MAX_FIND_BYTES = model.DETECT_SIZE ** 2 * 3        # a photo scaled to fit 640 x 640 pixels
MAX_IDENTIFY_BYTES = model.MODEL_SIZE ** 2 * 3     # the 224 x 224 square
MAX_RANK_BYTES = 400_000
MAX_RANK_PHOTOS = 25
EMBED_SIZE = 768


def _error(message: str, status: int) -> JsonResponse:
    response = JsonResponse({"error": message}, status=status)
    response["Cache-Control"] = "no-store"
    return response


def _no_store(response):
    response["Cache-Control"] = "private, no-store"
    return response


def _allow(request, kind: str, cost: int, limit: int) -> bool:
    return count(f"photo_id:{kind}:{visitor(request)}", HOUR, cost) <= limit


def _too_big(request, limit: int) -> bool:
    """Whether the body is over limit bytes: by its stated length first, so a huge one is never read."""
    try:
        stated = int(request.META.get("CONTENT_LENGTH") or 0)
    except ValueError:
        return True
    return stated > limit or len(request.body) > limit


def _pixels(body: bytes, width: int, height: int) -> np.ndarray | None:
    """Raw RGB pixels from the browser, row by row, as a height x width x 3 array,
    or None when there aren't exactly that many."""
    if len(body) != width * height * 3:
        return None
    return np.frombuffer(body, dtype=np.uint8).reshape(height, width, 3).copy()


def _size(params, max_side: int) -> tuple[int, int] | None:
    """The finder copy's width and height (w and h), each 1 to max_side pixels."""
    try:
        width, height = int(params.get("w", "")), int(params.get("h", ""))
    except ValueError:
        return None
    return (width, height) if 1 <= width <= max_side and 1 <= height <= max_side else None


def _number(raw, low: float, high: float) -> float | None:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and low <= value <= high else None


def _place_and_day(params) -> tuple[float | None, float | None, date | None]:
    """The photo's place, rounded again to about 10 km in case a page didn't,
    and its day (not after tomorrow)."""
    lat, lon = _number(params.get("lat"), -90, 90), _number(params.get("lon"), -180, 180)
    if lat is None or lon is None:
        lat = lon = None
    else:
        lat, lon = round(lat, 1), round(lon, 1)
    try:
        day = date.fromisoformat(str(params.get("date") or ""))
    except ValueError:
        day = None
    if day and (day.year < 1900 or day > timezone.localdate() + timedelta(days=1)):
        day = None
    return lat, lon, day


def _add_photos(guesses: list[dict]) -> None:
    """Each guess's iNaturalist photo, to compare with the person's own; one
    that can't be fetched quickly is left out."""
    names = [g["sci"] for g in guesses]
    found = run_all({sci: (lambda sci=sci: get_taxon_profile(sci)) for sci in names}, timeout=6)
    for g in guesses:
        profile = found.get(g["sci"]) or {}
        g["photo"] = profile.get("photo_url") or ""
        g["photo_credit"] = profile.get("photo_credit") or ""


def _with_links(result: dict) -> dict:
    for g in result["guesses"]:
        g["url"] = reverse("birds:species_detail", args=[g["sci"]])
        g["ebird"] = reverse("birds:species_ebird", args=[g["sci"]])
    return result


@require_GET
def identify_page(request):
    return render(request, "photo_id/identify.html", {
        "available": model.available(), "today": timezone.localdate().isoformat(),
    })


@require_POST
def find_view(request):
    """Birds in a photo scaled to fit 640 pixels: boxes as shares of its width and height."""
    if not model.available():
        return _error("Photo ID isn't set up on this server.", 503)
    if _too_big(request, MAX_FIND_BYTES):
        return _error("Send a copy of the photo scaled to fit 640 pixels.", 413)
    if not _allow(request, "photos", 1, int(settings.PHOTO_ID_HOURLY_LIMIT)):
        return _error("That's a lot of photos for one hour. Try again later.", 429)
    size = _size(request.GET, model.DETECT_SIZE)
    rgb = _pixels(request.body, *size) if size else None
    if rgb is None:
        return _error("Send the photo's pixels scaled to fit 640 pixels, with its width and height.", 400)
    try:
        birds = model.find_birds(rgb)
    except model.Busy:
        return _error("LeBird is busy identifying other photos. Try again in a moment.", 503)
    height, width = rgb.shape[:2]
    return _no_store(JsonResponse({"birds": [
        {"score": round(b["score"], 3),
         "box": [round(min(max(b["box"][0] / width, 0), 1), 4), round(min(max(b["box"][1] / height, 0), 1), 4),
                 round(min(max(b["box"][2] / width, 0), 1), 4), round(min(max(b["box"][3] / height, 0), 1), 4)]}
        for b in birds[:5]
    ]}))


@require_POST
def identify_view(request):
    """The likeliest birds for the framed bird's 224 x 224 pixels."""
    if not model.available():
        return _error("Photo ID isn't set up on this server.", 503)
    if _too_big(request, MAX_IDENTIFY_BYTES):
        return _error("Send the framed bird's 224 by 224 pixels.", 413)
    if not _allow(request, "photos", 1, int(settings.PHOTO_ID_HOURLY_LIMIT)):
        return _error("That's a lot of photos for one hour. Try again later.", 429)
    rgb = _pixels(request.body, model.MODEL_SIZE, model.MODEL_SIZE)
    if rgb is None:
        return _error("Send the framed bird's 224 by 224 pixels.", 400)
    lat, lon, day = _place_and_day(request.GET)
    box = _number(request.GET.get("box"), 0, 1)
    try:
        models = model.models()
        embedding = model.embed(rgb)
    except model.Busy:
        return _error("LeBird is busy identifying other photos. Try again in a moment.", 503)
    except model.Unavailable:
        return _error("Photo ID isn't set up on this server.", 503)
    result = _with_links(ranking.identify(models, embedding, lat, lon, day, box))
    if request.GET.get("refs") != "0":   # the sort page shows the person's own photos instead
        _add_photos(result["guesses"])
    result["model"] = models.version
    return _no_store(JsonResponse(result))


@require_POST
def rank_view(request):
    """The likeliest birds for photo summaries the browser worked out itself:
    {"model": version, "photos": [{"id", "embedding" (base64, 768 little-endian
    float32), "box", "lat", "lon", "date"}]}, up to 25 at a time."""
    if not model.available():
        return _error("Photo ID isn't set up on this server.", 503)
    if _too_big(request, MAX_RANK_BYTES):
        return _error("Send at most 25 photos at a time.", 413)
    try:
        data = json.loads(request.body)
        photos = data["photos"]
        if not isinstance(photos, list) or not 1 <= len(photos) <= MAX_RANK_PHOTOS:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return _error("Send {\"model\": ..., \"photos\": [...]} with 1 to 25 photos.", 400)
    try:
        models = model.models()
    except model.Unavailable:
        return _error("Photo ID isn't set up on this server.", 503)
    if data.get("model") != models.version:
        return _no_store(JsonResponse({"error": "The photo ID model has changed: reload the page.",
                                       "model": models.version}, status=409))
    if not _allow(request, "summaries", len(photos), int(settings.PHOTO_ID_RANK_HOURLY_LIMIT)):
        return _error("That's a lot of photos for one hour. Try again later.", 429)

    results = []
    for photo in photos:
        if not isinstance(photo, dict):
            return _error("Each photo is an object.", 400)
        try:
            raw = base64.b64decode(str(photo.get("embedding", "")), validate=True)
        except (binascii.Error, ValueError):
            return _error("A photo's summary isn't base64.", 400)
        vector = np.frombuffer(raw, dtype="<f4") if len(raw) == EMBED_SIZE * 4 else None
        if vector is None or not np.all(np.isfinite(vector)) or abs(float(np.linalg.norm(vector)) - 1) > 0.05:
            return _error("A photo's summary isn't 768 numbers of length 1.", 400)
        lat, lon, day = _place_and_day(photo)
        box = _number(photo.get("box"), 0, 1)
        result = _with_links(ranking.identify(models, vector.astype(np.float32), lat, lon, day, box))
        result["id"] = str(photo.get("id", ""))[:40]
        results.append(result)
    return _no_store(JsonResponse({"model": models.version, "results": results}))


ORT_WEB = "vendor/onnxruntime-web-1.31.1/"


def _trip_of(request):
    """The trip whose recap the sort page saves to (?trip=), when it's this person's."""
    trip_id = request.GET.get("trip", "")
    if not trip_id.isdigit() or not request.user.is_authenticated:
        return None
    return request.user.trips.filter(pk=int(trip_id)).first()


@require_GET
@csp_override(WITH_MODELS)
def sort_page(request):
    """Sort a folder of photos by bird; with ?trip=, save them to that trip's
    recap too (users.views.trip_photos_view), the place step left out as each
    photo takes its shoot's."""
    files = model.browser_files()
    trip = _trip_of(request)
    context = {"available": bool(files), "trip": trip}
    if files:
        manifest = model.read_manifest()
        context.update({
            "download_mb": round((files["vision"]["bytes"] + files["detector"]["bytes"]) / 1e6),
            "finder_mb": round(files["detector"]["bytes"] / 1e6),
            "hourly_limit": int(settings.PHOTO_ID_HOURLY_LIMIT),
            "config": {
                "version": manifest["version"],
                "vision": {"url": reverse("photo_id:model_file", args=[files["vision"]["file"]]),
                           "bytes": files["vision"]["bytes"]},
                "detector": {"url": reverse("photo_id:model_file", args=[files["detector"]["file"]]),
                             "bytes": files["detector"]["bytes"]},
                "ort": {"script": static(ORT_WEB + "ort.webgpu.min.js"),
                        "mjs": static(ORT_WEB + "ort-wasm-simd-threaded.asyncify.mjs"),
                        "wasm": static(ORT_WEB + "ort-wasm-simd-threaded.asyncify.wasm")},
                "rankUrl": reverse("photo_id:rank"),
                "identifyUrl": reverse("photo_id:identify_photo"),
                "foundUrl": reverse("users:birds_found"),
                "birdUrl": reverse("birds:species_detail", args=["SCI"]),
                "ebirdUrl": reverse("birds:species_ebird", args=["SCI"]),
                "batch": MAX_RANK_PHOTOS,
                "signedIn": request.user.is_authenticated,
                "trip": trip and {
                    "name": trip.short_name, "first": trip.date.isoformat(), "last": trip.last_day.isoformat(),
                    "shoots": shoot_places(trip.shoots.all()),
                    "recapUrl": reverse("users:trip_photos", args=[trip.pk]),
                    "url": trip.url,
                },
            },
            "birds": [[b.common_name, b.scientific_name] for b in all_birds()],
        })
    response = render(request, "photo_id/sort.html", context)
    # The models run on several threads in the browser only when the page is
    # cross-origin isolated. Django already sends Cross-Origin-Opener-Policy:
    # same-origin; "credentialless" lets the page still load other sites'
    # public files (the page loads none today) without asking them to opt in.
    response["Cross-Origin-Embedder-Policy"] = "credentialless"
    return response


@require_GET
def model_file_view(request, name):
    """A model file the sort page runs in the browser. Named by its hash, so it
    can be kept for good."""
    files = model.browser_files()
    if not files or name not in {f["file"] for f in files.values()}:
        raise Http404("No such model file")
    if name == files["vision"]["file"] and not model_can_go():
        # The sort page says this. The bird finder still goes, which the server's way of sorting needs
        return _error("LeBird has sent it to as many browsers as it can this month. Choose “On the LeBird server” "
                      f"instead, or try again from {back_on()}", 429)
    response = FileResponse(open(model.folder() / name, "rb"), content_type="application/octet-stream")
    response["Cache-Control"] = "public, max-age=31536000, immutable"
    return response
