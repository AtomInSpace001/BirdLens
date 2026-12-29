"""Account pages and the small endpoints the rest of BirdLens calls when
someone is signed in: their birds, trips and place history."""
import json
import math
import re
import secrets
from datetime import date, timedelta
from pathlib import Path

from allauth.account.decorators import reauthentication_required
from allauth.socialaccount.models import SocialAccount
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.contrib.staticfiles import finders
from django.db import IntegrityError, connection, transaction
from django.http import Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.utils.text import slugify
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST, require_safe

from birds.directory import SENSITIVE, by_scientific_name
from birds.trip_plan import MAX_PLACES, build_plan
from core.dates import long_date
from core.geo import on_map
from core.lookups import run_all
from core.limits import limited
from photo_id.services.model import available as photo_id_available

from . import calendar, places
from .lists import bird_state
from .models import Shoot, Trip, TripPhoto, UserBird, results_url
from .recap import recap, shoot_places

# eBird's scientific names: a genus and species, sometimes a subspecies,
# a hybrid ("x"), a slash, or "sp." for a bird known only to genus
SCIENTIFIC_NAME = re.compile(r"[A-Z][a-z]+(?:[ ./()-]+[A-Za-z]+\.?){0,5}")
RADIUS_MILES = range(1, 101)
FOUND_SHOWN = 12


def _wants_json(request) -> bool:
    return "application/json" in request.headers.get("Accept", "")


def _next_url(request, default: str) -> str:
    url = request.POST.get("next") or request.GET.get("next") or ""
    if url and url_has_allowed_host_and_scheme(url, {request.get_host()}, request.is_secure()):
        return url
    return default


def _sign_in_first(request, back_to: str):
    """Signed out: JSON callers are told so; forms go to sign in and come back."""
    if _wants_json(request):
        return JsonResponse({"error": "Sign in to keep lists."}, status=401)
    return redirect(f"{reverse('account_login')}?{urlencode({'next': back_to})}")


def _no_store(response):
    response["Cache-Control"] = "private, no-store"
    return response


# ---------------------------------------------------------------------------
# The account page
# ---------------------------------------------------------------------------

@login_required
@never_cache
def account_view(request):
    user = request.user
    birds = list(user.birds.all())
    found = sorted((b for b in birds if b.found), key=lambda b: (b.found_on, b.updated_at), reverse=True)
    saved = [b for b in birds if b.saved and not b.found]
    # Found, and still waiting for a photo they're happy with
    to_photograph = [b for b in found if not b.photographed]
    today = timezone.localdate()
    trips = list(user.trips.prefetch_related("shoots"))
    return render(request, "users/account.html", {
        "found": found,
        # A long list shows its latest dozen; the rest open below them
        "found_first": found[:FOUND_SHOWN],
        "found_rest": found[FOUND_SHOWN:],
        "photographed_count": sum(b.photographed for b in found),
        "to_photograph": to_photograph,
        "to_photograph_first": to_photograph[:FOUND_SHOWN],
        "to_photograph_rest": to_photograph[FOUND_SHOWN:],
        "saved": saved,
        "upcoming_trips": [t for t in trips if t.last_day >= today],
        "past_trips": sorted((t for t in trips if t.last_day < today), key=lambda t: t.date, reverse=True),
        # The trips this browser may keep a copy of: a week after one ends, it can go
        "trip_ids": [t.pk for t in trips if t.last_day >= today - timedelta(days=7)],
        "places": user.place_searches.order_by("-last_used")[:10],
        "place_count": user.place_searches.count(),
        "has_password": user.has_usable_password(),
        "google_connected": SocialAccount.objects.filter(user=user, provider="google").exists(),
    })


# ---------------------------------------------------------------------------
# Birds: found and saved
# ---------------------------------------------------------------------------

def _bird_names(scientific_name: str, posted_common_name: str) -> tuple[str, str]:
    """The bird's scientific and common names, from the bird list when it's
    there. Birds outside the list (a vagrant, a hybrid) keep the name the
    page showed."""
    bird = by_scientific_name().get(scientific_name)
    if bird:
        return bird.scientific_name, bird.common_name
    if len(scientific_name) > 120 or not SCIENTIFIC_NAME.fullmatch(scientific_name):
        raise Http404("Not a bird name")
    common = " ".join(posted_common_name.split())[:120]
    return scientific_name, common or scientific_name


def _found_date(raw: str) -> date:
    """The day the bird was found: the visitor's own today, from their
    browser, or the server's. Never later than tomorrow, never before 1900."""
    today = timezone.localdate()
    try:
        day = date.fromisoformat(raw)
    except (TypeError, ValueError):
        return today
    if day > today + timedelta(days=1) or day.year < 1900:
        return today
    return day


BIRD_ACTIONS = {"found", "not-found", "photographed", "not-photographed", "save", "unsave"}


def _marked_day(request, field: str, had: date | None) -> date:
    """The day a bird is marked found or photographed: the one posted, or the
    earlier one it had when Photo ID asks to keep that (keep_earliest)."""
    day = _found_date(request.POST.get(field) or request.POST.get("found_on", ""))
    if request.POST.get("keep_earliest") and had and had < day:
        return had
    return day


@require_POST
def bird_update_view(request, scientific_name):
    """Mark a bird found or not, photographed or not, saved or not. Forms come
    back to the page they were on; fetch callers (Accept: application/json)
    get the new state, and the bird page's buttons redrawn from the same
    template the page uses. Taking a bird off a list also answers with the day
    it had ("was_found_on", "was_photographed_on"), so pressing the button
    again can put that day back.

    Photographed means a photo of it they're happy with, so it means found by
    then too: marking it photographed marks it found that day unless it was
    found earlier, and taking it off the found list takes it off the
    photographed one."""
    back = _next_url(request, reverse("birds:species_detail", args=[scientific_name]))
    if not request.user.is_authenticated:
        return _sign_in_first(request, back)
    action = request.POST.get("action", "")
    if action not in BIRD_ACTIONS:
        return HttpResponseBadRequest("Unknown action")
    sci, common = _bird_names(scientific_name, request.POST.get("common_name", ""))

    entry = UserBird.objects.filter(user=request.user, scientific_name=sci).first()
    if entry is None:
        entry = UserBird(user=request.user, scientific_name=sci, common_name=common)
    was_found_on, was_photographed_on = entry.found_on, entry.photographed_on
    if action == "found":
        # Photo ID marks a bird found on the photo's day: an earlier find stays
        entry.found_on = _marked_day(request, "found_on", entry.found_on)
    elif action == "photographed":
        entry.photographed_on = _marked_day(request, "photographed_on", entry.photographed_on)
    elif action == "not-found":
        entry.found_on = entry.photographed_on = None
    elif action == "not-photographed":
        entry.photographed_on = None
    else:
        entry.saved = action == "save"
    if entry.photographed_on and (entry.found_on is None or entry.found_on > entry.photographed_on):
        entry.found_on = entry.photographed_on

    if entry.found_on is None and not entry.saved:
        if entry.pk:
            entry.delete()
        entry = None
    else:
        entry.save()

    if _wants_json(request):
        state = bird_state(entry)
        html = render_to_string("users/_bird_lists.html", {
            "scientific_name": sci, "common_name": common, "my_bird": state, "back": back,
        }, request=request)
        if action == "not-found" and was_found_on:
            state["was_found_on"] = was_found_on.isoformat()
        if action in {"not-found", "not-photographed"} and was_photographed_on:
            state["was_photographed_on"] = was_photographed_on.isoformat()
        return _no_store(JsonResponse({**state, "html": html}))
    return redirect(back)


MAX_BIRDS_AT_ONCE = 1500   # more than the US list holds


@require_POST
def birds_found_view(request):
    """Mark many birds found at once, each on its own day: Photo ID's folder
    sort sends {"birds": [{"sci", "common", "found_on", "photographed"}]} for
    the birds in the photos it sorted, "photographed" true for those the
    person is happy with a photo of. A bird already found keeps the earlier of
    its two days, as does one already photographed, and a name that isn't a
    bird is skipped. Answers with how many were new, got an earlier day or kept
    the one they had, how many are newly photographed, and each bird's found
    day now."""
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Sign in to keep lists."}, status=401)
    try:
        birds = json.loads(request.body)["birds"]
        if not isinstance(birds, list) or not 1 <= len(birds) <= MAX_BIRDS_AT_ONCE:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return JsonResponse({"error": 'Send {"birds": [...]} with 1 to 1,500 birds.'}, status=400)

    days: dict[str, tuple[str, date]] = {}
    photographed: dict[str, date] = {}   # the earliest day of a photo they're happy with
    for bird in birds:
        if not isinstance(bird, dict):
            return JsonResponse({"error": "Each bird is an object."}, status=400)
        try:
            sci, common = _bird_names(str(bird.get("sci", "")), str(bird.get("common", "")))
        except Http404:
            continue
        day = _found_date(str(bird.get("found_on", "")))
        if sci not in days or day < days[sci][1]:
            days[sci] = (common, day)
        if bird.get("photographed") is True and (sci not in photographed or day < photographed[sci]):
            photographed[sci] = day

    return _no_store(JsonResponse(_mark_found(request.user, days, photographed)))


def _mark_found(user, days: dict[str, tuple[str, date]], photographed: dict[str, date]) -> dict:
    """Mark birds found, each on its day ({sci: (common, day)}), and some of
    them photographed ({sci: day}). A bird already found or photographed keeps
    the earlier day. Returns how many were new, got an earlier day or kept the
    one they had, how many are newly photographed, and each one's found day."""
    added = earlier = kept = newly_photographed = 0
    found_on = {}
    existing = {b.scientific_name: b for b in UserBird.objects.filter(user=user, scientific_name__in=days)}
    for sci, (common, day) in days.items():
        entry = existing.get(sci) or UserBird(user=user, scientific_name=sci, common_name=common)
        had = (entry.found_on, entry.photographed_on)
        if entry.found_on is None:   # new, or saved to see and now found
            entry.found_on = day
            added += 1
        elif day < entry.found_on:
            entry.found_on = day
            earlier += 1
        else:
            kept += 1
        if sci in photographed:
            newly_photographed += entry.photographed_on is None
            if entry.photographed_on is None or photographed[sci] < entry.photographed_on:
                entry.photographed_on = photographed[sci]
        if entry.photographed_on and entry.found_on > entry.photographed_on:
            entry.found_on = entry.photographed_on
        if entry.pk is None or (entry.found_on, entry.photographed_on) != had:
            entry.save()
        found_on[sci] = entry.found_on.isoformat()
    return {"added": added, "earlier": earlier, "kept": kept, "photographed": newly_photographed, "found_on": found_on}


@require_GET
def my_birds_view(request):
    """The scientific names of the birds this person has found, saved and
    photographed, for marking cards on pages that are built in the browser."""
    if not request.user.is_authenticated:
        return _no_store(JsonResponse({"signed_in": False, "found": [], "saved": [], "photographed": []}))
    rows = request.user.birds.values_list("scientific_name", "found_on", "saved", "photographed_on")
    return _no_store(JsonResponse({
        "signed_in": True,
        "found": sorted(sci for sci, found_on, _, _ in rows if found_on),
        "saved": sorted(sci for sci, found_on, saved, _ in rows if saved and not found_on),
        "photographed": sorted(sci for sci, _, _, photographed_on in rows if photographed_on),
    }))


# ---------------------------------------------------------------------------
# Trips
# ---------------------------------------------------------------------------

class _NoSearch(ValueError):
    """The form didn't name a place, a radius and a day."""


def _search(request) -> tuple[str, float, float, int, date]:
    """(place name, lat, lon, radius, day) from a results page's trip form."""
    try:
        lat, lon = float(request.POST["lat"]), float(request.POST["lon"])
        radius = int(request.POST["radius"])
        day = date.fromisoformat(request.POST["date"])
    except (KeyError, ValueError) as exc:
        raise _NoSearch from exc
    place_name = " ".join(request.POST.get("place_name", "").split())[:300]
    if not on_map(lat, lon) or radius not in RADIUS_MILES or not place_name:
        raise _NoSearch
    return place_name, lat, lon, radius, day


def _shoot_of(user, lat, lon, radius, day):
    """The shoot on one of this person's trips that this search already is, or None."""
    return Shoot.objects.filter(trip__user=user, lat=lat, lon=lon, radius=radius, date=day).select_related("trip").first()


def _span_words(days: int) -> str:
    return (f"A trip can be up to {Trip.MAX_DAYS} days, as its birds are for one time of year, "
            f"and that would make it {days}. Make another trip for it.")


@require_POST
def trip_save_view(request):
    """Create trip: a new trip, with this search as its first shoot."""
    try:
        place_name, lat, lon, radius, day = _search(request)
    except _NoSearch:
        return HttpResponseBadRequest("A trip needs a place, a radius and a day")
    back = _next_url(request, results_url(place_name, lat, lon, radius, day))
    if not request.user.is_authenticated:
        return _sign_in_first(request, back)

    shoot = _shoot_of(request.user, lat, lon, radius, day)
    created = shoot is None
    if created:
        trip = Trip.objects.plan(request.user, place_name, lat, lon, radius, day)
    else:
        trip = shoot.trip
    said = f"Trip created: {place_name.split(',')[0]}, {long_date(day)}."
    if _wants_json(request):
        # undo_url takes it away again, while the page offers Undo
        undo = reverse("users:trip_delete", args=[trip.pk]) if created else ""
        return _no_store(JsonResponse({"saved": True, "id": trip.pk, "url": trip.url, "undo_url": undo, "said": said}))
    if created:
        messages.success(request, said)
    return redirect(back)


@require_POST
def shoot_add_view(request, trip_id):
    """Add to trip: this search becomes another shoot on one of their trips."""
    try:
        place_name, lat, lon, radius, day = _search(request)
    except _NoSearch:
        return HttpResponseBadRequest("A shoot needs a place, a radius and a day")
    back = _next_url(request, results_url(place_name, lat, lon, radius, day))
    if not request.user.is_authenticated:
        return _sign_in_first(request, back)
    trip = get_object_or_404(request.user.trips, pk=trip_id)

    problem, shoot = "", None
    if not trip.shoots.filter(lat=lat, lon=lon, radius=radius, date=day).exists():
        days = trip.span_with(day, day)
        if days > Trip.MAX_DAYS:
            problem = _span_words(days)
        else:
            shoot = Shoot.objects.create(trip=trip, place_name=place_name, lat=lat, lon=lon, radius=radius, date=day)
            trip.refresh_span()
    said = f"Added to your trip to {trip.short_name}: {place_name.split(',')[0]}, {long_date(day)}."
    if _wants_json(request):
        if problem:
            return _no_store(JsonResponse({"added": False, "error": problem}, status=400))
        undo = reverse("users:shoot_delete", args=[trip.pk, shoot.pk]) if shoot else ""
        return _no_store(JsonResponse({"added": True, "id": trip.pk, "url": trip.url, "undo_url": undo, "said": said}))
    if problem:
        messages.error(request, problem)
    else:
        messages.success(request, said)
    return redirect(back)


@require_POST
@login_required
def trip_delete_view(request, trip_id):
    deleted, _ = request.user.trips.filter(pk=trip_id).delete()
    if _wants_json(request):
        return _no_store(JsonResponse({"deleted": bool(deleted)}))
    return redirect(_next_url(request, reverse("users:account") + "#trips"))


def _after_trip(trip) -> date:
    """The day a shoot added to this trip most likely takes: the day after it
    ends, unless that would make it too long."""
    after = trip.last_day + timedelta(days=1)
    return after if (after - trip.date).days < Trip.MAX_DAYS else trip.last_day


@login_required
@never_cache
def trip_view(request, trip_id):
    """One trip: the plan (loaded after the page, as it takes a few seconds),
    and what was found on it. The browser keeps a copy to open without a signal."""
    trip = get_object_or_404(request.user.trips, pk=trip_id)
    shoots = list(trip.shoots.all())
    photo_id = photo_id_available()
    config = {
        "user": request.user.pk,
        "first": trip.date.isoformat(),
        "last": trip.last_day.isoformat(),
        "shoots": shoot_places(shoots),
        "staticUrl": settings.STATIC_URL,
        "planUrl": reverse("users:trip_plan", args=[trip.pk]),
        "workerUrl": reverse("users:trip_worker"),
        "birdUrl": reverse("birds:species_detail", args=["SCI"]),
        "markUrl": reverse("users:bird_update", args=["SCI"]),
        "signInUrl": f"{reverse('account_login')}?{urlencode({'next': trip.url})}",
        # Every bird they've found: the plan keeps those still to photograph, marked,
        # and "Found on this trip" lists those found on its days
        "found": {b.scientific_name: {"common": b.common_name, "day": b.found_on.isoformat()}
                  for b in request.user.birds.filter(found_on__isnull=False)},
        "photographed": sorted(request.user.birds.filter(photographed_on__isnull=False)
                               .values_list("scientific_name", flat=True)),
        "recapUrl": reverse("users:trip_photos", args=[trip.pk]),
    }
    if photo_id:
        config |= {"findUrl": reverse("photo_id:find"), "identifyUrl": reverse("photo_id:identify_photo")}
    last = shoots[-1] if shoots else None
    calendar_url = trip.calendar_token and request.build_absolute_uri(
        reverse("trip_calendar_feed", args=[trip.calendar_token]))
    return render(request, "users/trip.html", {
        "calendar_url": calendar_url,
        "webcal_url": calendar_url and "webcal:" + calendar_url.partition(":")[2],
        "trip": trip,
        "shoots": shoots,
        "over": trip.last_day < timezone.localdate(),
        "begun": trip.date <= timezone.localdate(),
        "max_days": Trip.MAX_DAYS,
        "photo_id": photo_id,
        "config": config,
        "recap": recap(trip),
        # The folder sort, saving to this trip's recap (computers with Chrome or Edge)
        "sort_url": photo_id and reverse("photo_id:sort") + "?" + urlencode({"trip": trip.pk}),
        # Add a shoot: the hotspot map, around the trip's last place, ready to plan the next
        "add_shoot_url": last and reverse("birds:map") + "?" + urlencode({
            "lat": last.lat, "lon": last.lon, "place": last.place_name, "trip": trip.pk,
            "date": _after_trip(trip).isoformat()}),
    })


# ---------------------------------------------------------------------------
# A trip in a calendar app: a file, and a private link to the same
# ---------------------------------------------------------------------------

FEED_SECONDS = 15 * 60


def _calendar(request, trip) -> HttpResponse:
    now = timezone.now()
    body = calendar.ics(f"Trip to {trip.short_name}",
                        calendar.trip_events(trip, request.build_absolute_uri(trip.url)),
                        made=now, version=max(0, int((now - trip.created_at).total_seconds() // 60)))
    response = HttpResponse(body, content_type="text/calendar; charset=utf-8")
    # Not an attachment: an iPhone then offers to add the events instead of saving a file
    name = f"lebird-{slugify(trip.place_name.split(',')[0]) or 'trip'}-{trip.date}.ics"
    response["Content-Disposition"] = f'inline; filename="{name}"'
    return response


@login_required
@never_cache
@require_safe
def trip_calendar_view(request, trip_id):
    return _calendar(request, get_object_or_404(request.user.trips, pk=trip_id))


@require_POST
@login_required
def trip_calendar_link_view(request, trip_id):
    """Make the trip's calendar link, or a new one in its place, or stop it."""
    trip = get_object_or_404(request.user.trips, pk=trip_id)
    had, make = trip.calendar_token, request.POST.get("do") == "make"
    trip.calendar_token = secrets.token_urlsafe(24) if make else None
    trip.save(update_fields=["calendar_token"])
    if make:
        messages.success(request, "Made a new calendar link. The old one no longer works." if had else
                                  "Made a calendar link for this trip.")
    elif had:
        messages.success(request, "Stopped the calendar link. Calendars that follow it will no longer be updated.")
    return redirect(trip.url + "#trip-calendar")


@require_safe
@limited
def calendar_feed_view(request, token):
    """The trip for whoever has its link: calendar apps can't sign in. Kept out of
    search engines by a header, and not in robots.txt, which Google Calendar obeys."""
    response = _calendar(request, get_object_or_404(Trip, calendar_token=token))
    response["Cache-Control"] = f"private, max-age={FEED_SECONDS}"
    response["X-Robots-Tag"] = "noindex, nofollow"
    return response


# ---------------------------------------------------------------------------
# A trip's recap: the photos taken on it
# ---------------------------------------------------------------------------

RECAP_AT_ONCE = 500
PHOTO_CODE = re.compile(r"[0-9a-f]{64}")


class _BadPhotos(ValueError):
    """The photos sent aren't what a recap takes; the message says why."""


def _coordinate(raw, limit: float) -> float | None:
    """A latitude or longitude to 3 places (about 100 m), or None."""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return round(value, 3) if math.isfinite(value) and -limit <= value <= limit else None


def _recap_photos(trip, sent) -> tuple[list[dict], int]:
    """The photos sent, checked, one for each code: (photos, how many named
    a bird that isn't on the US list, which are left out). Each day is within
    the trip or a day either side (a camera on another time zone), and each
    shoot is this trip's. A spot is kept only when sent, and never for a bird
    eBird hides."""
    if not isinstance(sent, list) or not 1 <= len(sent) <= RECAP_AT_ONCE:
        raise _BadPhotos(f"Send 1 to {RECAP_AT_ONCE} photos at a time.")
    shoots = set(trip.shoots.values_list("pk", flat=True))
    earliest, latest = trip.date - timedelta(days=1), trip.last_day + timedelta(days=1)
    birds = by_scientific_name()
    photos, skipped = {}, 0
    for photo in sent:
        if not isinstance(photo, dict):
            raise _BadPhotos("Each photo is an object.")
        code = str(photo.get("code", ""))
        if not PHOTO_CODE.fullmatch(code):
            raise _BadPhotos("Each photo needs its code: 64 hexadecimal digits.")
        bird = birds.get(str(photo.get("sci", "")))
        if bird is None:
            skipped += 1
            continue
        day = None
        if photo.get("day"):
            try:
                day = date.fromisoformat(str(photo["day"]))
            except ValueError as exc:
                raise _BadPhotos("A photo's day isn't a date.") from exc
            if not earliest <= day <= latest:
                raise _BadPhotos("A photo's day is outside the trip. If its days have changed, reload the page.")
        shoot = photo.get("shoot")
        if shoot is not None and (isinstance(shoot, bool) or shoot not in shoots):
            raise _BadPhotos("A photo's shoot isn't on this trip. If its shoots have changed, reload the page.")
        lat, lon = _coordinate(photo.get("lat"), 90), _coordinate(photo.get("lon"), 180)
        if lat is None or lon is None or bird.common_name in SENSITIVE:
            lat = lon = None
        photos[code] = {"code": code, "scientific_name": bird.scientific_name, "common_name": bird.common_name,
                        "day": day, "shoot_id": shoot, "lat": lat, "lon": lon}
    return list(photos.values()), skipped


def _recap_html(request, trip) -> str:
    return render_to_string("users/_recap_photos.html", {"trip": trip, "recap": recap(trip)}, request=request)


@require_POST
def trip_photos_view(request, trip_id):
    """Add photos to a trip's recap: {"photos": [{"code", "sci", "day",
    "shoot", "lat", "lon"}], "photographed": [sci, ...]}, up to 500 at a time.

    A code already in the recap counts once, and takes the bird it's sent with
    (the person may have picked another). The recap holds up to 5,000 photos.
    Each bird is marked found on the day of its first photo here, kept within
    the trip, and those in "photographed" (a photo of it they're happy with)
    photographed that day too; an earlier day on their lists stays. Answers
    with what changed, each bird's found day and the recap's new HTML."""
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Sign in to keep a trip recap."}, status=401)
    trip = get_object_or_404(request.user.trips, pk=trip_id)
    try:
        body = json.loads(request.body)
        if not isinstance(body, dict):
            raise _BadPhotos("Send {\"photos\": [...]}.")
        photos, skipped = _recap_photos(trip, body.get("photos"))
        happy = body.get("photographed", [])
        if not isinstance(happy, list):
            raise _BadPhotos("\"photographed\" is a list of scientific names.")
    except ValueError as exc:   # _BadPhotos, or not JSON
        return JsonResponse({"error": str(exc) if isinstance(exc, _BadPhotos) else "Send {\"photos\": [...]}."}, status=400)

    added = changed = same = over = 0
    with transaction.atomic():
        existing = {p.code: p for p in trip.photos.filter(code__in=[p["code"] for p in photos])}
        room = TripPhoto.MAX_PER_TRIP - trip.photos.count()
        new = []
        for p in photos:
            had = existing.get(p["code"])
            if had is None:
                if len(new) < room:
                    new.append(TripPhoto(trip=trip, **p))
                else:
                    over += 1
                continue
            moved = had.scientific_name != p["scientific_name"]
            changed += moved
            same += not moved
            fields = ["scientific_name", "common_name", "day", "shoot_id"] + (["lat", "lon"] if p["lat"] is not None else [])
            if any(getattr(had, f) != p[f] for f in fields):
                for f in fields:
                    setattr(had, f, p[f])
                had.save(update_fields=fields)
        TripPhoto.objects.bulk_create(new, ignore_conflicts=True)   # a code added by another tab meanwhile
        added = len(new)

    # Found on the day of each bird's first photo, kept within the trip; a photo
    # that doesn't say when counts as today's, or the last day's once it's over
    fallback = min(max(timezone.localdate(), trip.date), trip.last_day)
    days: dict[str, tuple[str, date]] = {}
    for p in photos:
        day = min(max(p["day"], trip.date), trip.last_day) if p["day"] else fallback
        if p["scientific_name"] not in days or day < days[p["scientific_name"]][1]:
            days[p["scientific_name"]] = (p["common_name"], day)
    photographed = {sci: days[sci][1] for sci in happy if isinstance(sci, str) and sci in days}
    marked = _mark_found(request.user, days, photographed)
    return _no_store(JsonResponse({
        "added": added, "changed": changed, "same": same, "over": over, "skipped": skipped,
        "newly_found": marked["added"], "newly_photographed": marked["photographed"], "found_on": marked["found_on"],
        "photographed": sorted(request.user.birds.filter(scientific_name__in=days, photographed_on__isnull=False)
                               .values_list("scientific_name", flat=True)),
        "html": _recap_html(request, trip),
    }))


@require_POST
def trip_photos_remove_view(request, trip_id):
    """Take photos off a trip's recap: one bird's on one day at one shoot
    (sci, and group as "day|shoot", either part empty for none), all of one
    bird's (sci alone), or all of them (all=1). The birds stay on the person's
    found and photographed lists."""
    if not request.user.is_authenticated:
        return _sign_in_first(request, reverse("users:trip", args=[trip_id]))
    trip = get_object_or_404(request.user.trips, pk=trip_id)
    photos = trip.photos.all()
    if request.POST.get("all") != "1":
        sci = request.POST.get("sci", "")
        if not sci:
            return HttpResponseBadRequest("Say which bird's photos to remove")
        photos = photos.filter(scientific_name=sci)
        if "group" in request.POST:
            day, _, shoot = request.POST["group"].partition("|")
            try:
                photos = photos.filter(day=date.fromisoformat(day) if day else None,
                                       shoot_id=int(shoot) if shoot else None)
            except ValueError:
                return HttpResponseBadRequest("The group is a day and a shoot")
    removed, _ = photos.delete()
    if _wants_json(request):
        return _no_store(JsonResponse({"removed": removed, "html": _recap_html(request, trip)}))
    if removed:
        messages.success(request, f"Removed {removed} photo{'s' if removed != 1 else ''} from the recap.")
    return redirect(trip.url + "#trip-recap")


PLAN_SECONDS = 15   # under the 20 s a trip's worker (js/trip-worker.js) waits for its plan


def _plan_for(shoot, wanted, done, trip_places):
    return build_plan(shoot.lat, shoot.lon, shoot.radius, shoot.days, wanted, done, shoot.place_name, trip_places,
                      shoot.parts)


def _shoot_plan(shoot, wanted, done, trip_places):
    """_plan_for in a thread of its own."""
    try:
        return _plan_for(shoot, wanted, done, trip_places)
    finally:
        connection.close()   # this thread's own, opened by the caches


def _planner_url(place, shoot) -> str:
    """Plan a shoot, filled in with a suggested place on the shoot's first day,
    its results then offering to add it to the trip."""
    return reverse("birds:home") + "?" + urlencode({
        "place": place["name"], "lat": place["lat"], "lon": place["lon"], "radius": 2,
        "target_date": shoot.date.isoformat(), "trip": shoot.trip_id})


@login_required
@limited
@never_cache
def trip_plan_view(request, trip_id):
    """The trip's birds, places and days, shoot by shoot, as a piece of HTML for its page."""
    trip = get_object_or_404(request.user.trips, pk=trip_id)
    wanted, done = {}, set()

    def elsewhen(day):
        return day and not trip.date <= day <= trip.last_day

    for bird in request.user.birds.all():
        # Birds photographed before are left out. Those found but not photographed
        # stay in, marked, as do those photographed on this trip.
        if elsewhen(bird.photographed_on):
            done.add(bird.scientific_name)
        elif bird.saved and not elsewhen(bird.found_on):
            wanted[bird.scientific_name] = bird.common_name
    shoots = list(trip.shoots.all())
    # The places the trip goes to already, so none is suggested again
    trip_places = [(s.place_name, s.lat, s.lon) for s in shoots]
    if len(shoots) == 1:
        plans = {0: _plan_for(shoots[0], wanted, done, trip_places)}
    else:
        plans = run_all({i: (lambda s=s: _shoot_plan(s, wanted, done, trip_places)) for i, s in enumerate(shoots)},
                        timeout=PLAN_SECONDS)
    over = trip.last_day < timezone.localdate()
    parts = []
    for i, shoot in enumerate(shoots):
        plan = plans.get(i)
        suggested = [{**p, "add_url": "" if over else _planner_url(p, shoot), "near": shoot.short_name}
                     for p in (plan or {}).get("places", [])]
        parts.append({"shoot": shoot, "plan": plan, "suggested": suggested, "n": i + 1})
    context = {"trip": trip, "parts": parts, "several": len(shoots) > 1}
    if context["several"]:
        context["suggested"] = _trip_suggestions(parts)
        context["looked_miles"] = max((part["plan"] or {}).get("looked_miles") or 0 for part in parts) or None
    return render(request, "users/_trip_plan.html", context)


def _trip_suggestions(parts) -> list[dict]:
    """A trip of several shoots suggests one list of places for them all: each
    shoot's first choice, then each one's second, and so on, a hotspot only
    once, and as many as one shoot's, or one for each shoot if there are more.
    None is a place the trip goes to already: each shoot's plan leaves them all out."""
    lists = [part["suggested"] for part in parts]
    taken, together = set(), []
    for rank in range(max(map(len, lists), default=0)):
        for chosen in lists:
            if rank < len(chosen) and chosen[rank]["loc_id"] not in taken:
                taken.add(chosen[rank]["loc_id"])
                together.append(chosen[rank])
    return together[:max(MAX_PLACES, len(parts))]


@require_POST
@login_required
def shoot_days_view(request, trip_id, shoot_id):
    """Change a shoot's first and last day, and whether it's for mornings, evenings or both."""
    trip = get_object_or_404(request.user.trips, pk=trip_id)
    shoot = get_object_or_404(trip.shoots, pk=shoot_id)
    try:
        first = date.fromisoformat(request.POST.get("first", ""))
        last = date.fromisoformat(request.POST.get("last") or first.isoformat())
    except ValueError:
        messages.error(request, "Pick the first and last day.")
        return redirect(trip.url)
    days = trip.span_with(first, last, leaving_out=shoot)
    if last < first:
        messages.error(request, "The last day comes before the first. Nothing was changed.")
    elif days > Trip.MAX_DAYS:
        messages.error(request, f"A trip can be up to {Trip.MAX_DAYS} days, as its birds are for one time of year, "
                                f"and that would make it {days}. Nothing was changed.")
    else:
        shoot.date, shoot.end_date = first, last if last > first else None
        if request.POST.get("outings") in Shoot.OUTINGS:
            shoot.outings = request.POST["outings"]
        try:
            with transaction.atomic():
                shoot.save(update_fields=["date", "end_date", "outings"])
                trip.refresh_span()
        except IntegrityError:
            messages.error(request, "This trip already has a shoot here starting that day. Nothing was changed.")
    return redirect(trip.url)


@require_POST
@login_required
def shoot_delete_view(request, trip_id, shoot_id):
    """Take a shoot off a trip. A trip's only shoot stays: delete the trip instead."""
    trip = get_object_or_404(request.user.trips, pk=trip_id)
    shoot = get_object_or_404(trip.shoots, pk=shoot_id)
    if trip.shoots.count() == 1:
        problem = "This is the trip's only shoot. To remove it, delete the trip from your account."
        if _wants_json(request):
            return _no_store(JsonResponse({"deleted": False, "error": problem}, status=400))
        messages.error(request, problem)
    else:
        with transaction.atomic():
            shoot.delete()
            trip.refresh_span()
        if _wants_json(request):   # Undo, on the results page that added it
            return _no_store(JsonResponse({"deleted": True}))
        messages.success(request, f"Removed {shoot.short_name} from this trip.")
    return redirect(trip.url)


@require_GET
def trip_worker_view(request):
    """The script that shows a trip's kept copy when there's no signal (static/js/trip-worker.js)."""
    response = HttpResponse(Path(finders.find("js/trip-worker.js")).read_bytes(), content_type="text/javascript")
    response["Cache-Control"] = "no-cache"   # browsers check it for changes
    return response


# ---------------------------------------------------------------------------
# Place history
# ---------------------------------------------------------------------------

def places_view(request):
    """GET: the account's places. POST {"places": [...]}: add this browser's
    places and get the account's list back. Signed out: an empty answer."""
    if request.method not in {"GET", "POST"}:
        return JsonResponse({"error": "GET or POST"}, status=405)
    if not request.user.is_authenticated:
        return _no_store(JsonResponse({"signed_in": False, "places": []}))
    if request.method == "GET":
        return _no_store(JsonResponse({"signed_in": True, "places": places.as_browser_list(request.user)}))
    try:
        body = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Send JSON"}, status=400)
    incoming = body.get("places") if isinstance(body, dict) else None
    return _no_store(JsonResponse({"signed_in": True, "places": places.merge(request.user, incoming)}))


@require_POST
@login_required
def places_clear_view(request):
    request.user.place_searches.all().delete()
    request.user.places_cleared_at = timezone.now()
    request.user.save(update_fields=["places_cleared_at"])
    messages.success(request, "Place history cleared.")
    return redirect(reverse("users:account") + "#places")


# ---------------------------------------------------------------------------
# Deleting the account
# ---------------------------------------------------------------------------

@login_required
@reauthentication_required(allow_get=True)
def delete_account_view(request):
    """GET asks to confirm. POST first has the person confirm it's them
    (their password, or Google), then allauth replays the POST, which deletes
    the account and everything it kept."""
    if request.method == "POST":
        user = request.user
        logout(request)
        user.delete()
        messages.success(request, "Your account and everything it kept have been deleted.")
        return redirect("birds:home")
    return render(request, "users/delete_account.html")
