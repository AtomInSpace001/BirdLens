"""Account pages and the small endpoints the rest of BirdLens calls when
someone is signed in: their birds, trips and place history."""
import json
import re
from datetime import date, timedelta

from allauth.account.decorators import reauthentication_required
from allauth.socialaccount.models import SocialAccount
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponseBadRequest, JsonResponse
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from birds.directory import by_scientific_name
from core.dates import long_date
from core.geo import on_map

from . import places
from .lists import bird_state
from .models import Trip, UserBird, results_url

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
    today = timezone.localdate()
    trips = list(user.trips.all())
    return render(request, "users/account.html", {
        "found": found,
        # A long list shows its latest dozen; the rest open below them
        "found_first": found[:FOUND_SHOWN],
        "found_rest": found[FOUND_SHOWN:],
        "saved": saved,
        "upcoming_trips": [t for t in trips if t.date >= today],
        "past_trips": sorted((t for t in trips if t.date < today), key=lambda t: t.date, reverse=True),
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


@require_POST
def bird_update_view(request, scientific_name):
    """Mark a bird found or not, saved or not. Forms come back to the page
    they were on; fetch callers (Accept: application/json) get the new state,
    and the bird page's buttons redrawn from the same template the page uses.
    Taking a bird off the found list also answers with "was_found_on", the day
    it had, so pressing the button again can put that day back."""
    back = _next_url(request, reverse("birds:species_detail", args=[scientific_name]))
    if not request.user.is_authenticated:
        return _sign_in_first(request, back)
    action = request.POST.get("action", "")
    if action not in {"found", "not-found", "save", "unsave"}:
        return HttpResponseBadRequest("Unknown action")
    sci, common = _bird_names(scientific_name, request.POST.get("common_name", ""))

    entry = UserBird.objects.filter(user=request.user, scientific_name=sci).first()
    if entry is None:
        entry = UserBird(user=request.user, scientific_name=sci, common_name=common)
    was_found_on = entry.found_on
    if action == "found":
        day = _found_date(request.POST.get("found_on", ""))
        # Photo ID marks a bird found on the photo's day: an earlier find stays
        if request.POST.get("keep_earliest") and entry.found_on and entry.found_on < day:
            day = entry.found_on
        entry.found_on = day
    elif action == "not-found":
        entry.found_on = None
    else:
        entry.saved = action == "save"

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
        return _no_store(JsonResponse({**state, "html": html}))
    return redirect(back)


MAX_BIRDS_AT_ONCE = 1500   # more than the US list holds


@require_POST
def birds_found_view(request):
    """Mark many birds found at once, each on its own day: Photo ID's folder
    sort sends {"birds": [{"sci", "common", "found_on"}]} for the birds in the
    photos it sorted. A bird already found keeps the earlier of its two days,
    and a name that isn't a bird is skipped."""
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Sign in to keep lists."}, status=401)
    try:
        birds = json.loads(request.body)["birds"]
        if not isinstance(birds, list) or not 1 <= len(birds) <= MAX_BIRDS_AT_ONCE:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return JsonResponse({"error": 'Send {"birds": [...]} with 1 to 1,500 birds.'}, status=400)

    days: dict[str, tuple[str, date]] = {}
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

    added = earlier = kept = 0
    existing = {b.scientific_name: b for b in UserBird.objects.filter(user=request.user, scientific_name__in=days)}
    for sci, (common, day) in days.items():
        entry = existing.get(sci)
        if entry is None:
            UserBird.objects.create(user=request.user, scientific_name=sci, common_name=common, found_on=day)
            added += 1
        elif entry.found_on is None:   # saved to see, and now found
            entry.found_on = day
            entry.save(update_fields=["found_on", "updated_at"])
            added += 1
        elif day < entry.found_on:
            entry.found_on = day
            entry.save(update_fields=["found_on", "updated_at"])
            earlier += 1
        else:
            kept += 1
    return _no_store(JsonResponse({"added": added, "earlier": earlier, "kept": kept}))


@require_GET
def my_birds_view(request):
    """The scientific names of the birds this person has found and saved,
    for marking cards on pages that are built in the browser."""
    if not request.user.is_authenticated:
        return _no_store(JsonResponse({"signed_in": False, "found": [], "saved": []}))
    rows = request.user.birds.values_list("scientific_name", "found_on", "saved")
    return _no_store(JsonResponse({
        "signed_in": True,
        "found": sorted(sci for sci, found_on, _ in rows if found_on),
        "saved": sorted(sci for sci, found_on, saved in rows if saved and not found_on),
    }))


# ---------------------------------------------------------------------------
# Trips
# ---------------------------------------------------------------------------

@require_POST
def trip_save_view(request):
    try:
        lat, lon = float(request.POST["lat"]), float(request.POST["lon"])
        radius = int(request.POST["radius"])
        day = date.fromisoformat(request.POST["date"])
    except (KeyError, ValueError):
        return HttpResponseBadRequest("A trip needs a place, a radius and a day")
    place_name = " ".join(request.POST.get("place_name", "").split())[:300]
    if not on_map(lat, lon) or radius not in RADIUS_MILES or not place_name:
        return HttpResponseBadRequest("A trip needs a place, a radius and a day")
    back = _next_url(request, results_url(place_name, lat, lon, radius, day))
    if not request.user.is_authenticated:
        return _sign_in_first(request, back)

    trip, created = Trip.objects.get_or_create(
        user=request.user, lat=lat, lon=lon, radius=radius, date=day,
        defaults={"place_name": place_name},
    )
    if _wants_json(request):
        return _no_store(JsonResponse({"saved": True, "id": trip.pk}))
    if created:
        messages.success(request, f"Trip saved: {place_name.split(',')[0]}, {long_date(day)}.")
    return redirect(back)


@require_POST
@login_required
def trip_delete_view(request, trip_id):
    deleted, _ = request.user.trips.filter(pk=trip_id).delete()
    if _wants_json(request):
        return _no_store(JsonResponse({"deleted": bool(deleted)}))
    return redirect(_next_url(request, reverse("users:account") + "#trips"))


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
