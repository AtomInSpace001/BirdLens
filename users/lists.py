"""A person's bird lists, as other pages need them."""
from core.dates import long_date

from .models import UserBird


def bird_state(entry: UserBird | None) -> dict:
    """Whether a bird is found and photographed (and when), and saved, for one bird's page."""
    found_on = entry.found_on if entry else None
    photographed_on = entry.photographed_on if entry else None
    return {
        "found": found_on is not None,
        "found_on": found_on.isoformat() if found_on else None,
        "found_on_text": long_date(found_on) if found_on else "",
        "photographed": photographed_on is not None,
        "photographed_on": photographed_on.isoformat() if photographed_on else None,
        "photographed_on_text": long_date(photographed_on) if photographed_on else "",
        "saved": bool(entry and entry.saved),
    }


def state_for(user, scientific_name: str) -> dict | None:
    """One bird's state for this person; None when they aren't signed in."""
    if not user.is_authenticated:
        return None
    return bird_state(UserBird.objects.filter(user=user, scientific_name=scientific_name).first())


def my_lists(user) -> tuple[set[str], set[str], set[str]]:
    """Scientific names this person has found, saved but not yet found, and photographed."""
    found, saved, photographed = set(), set(), set()
    if not user.is_authenticated:
        return found, saved, photographed
    for sci, found_on, photographed_on, is_saved in UserBird.objects.filter(user=user).values_list(
            "scientific_name", "found_on", "photographed_on", "saved"):
        if found_on:
            found.add(sci)
        elif is_saved:
            saved.add(sci)
        if photographed_on:
            photographed.add(sci)
    return found, saved, photographed
