"""A person's bird lists, as other pages need them."""
from .models import UserBird


def long_date(d) -> str:
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def bird_state(entry: UserBird | None) -> dict:
    """Whether a bird is found (and when) and saved, for one bird's page."""
    found_on = entry.found_on if entry else None
    return {
        "found": found_on is not None,
        "found_on": found_on.isoformat() if found_on else None,
        "found_on_text": long_date(found_on) if found_on else "",
        "saved": bool(entry and entry.saved),
    }


def state_for(user, scientific_name: str) -> dict | None:
    """One bird's state for this person; None when they aren't signed in."""
    if not user.is_authenticated:
        return None
    return bird_state(UserBird.objects.filter(user=user, scientific_name=scientific_name).first())


def found_and_saved(user) -> tuple[set[str], set[str]]:
    """Scientific names this person has found, and saved but not yet found."""
    if not user.is_authenticated:
        return set(), set()
    found, saved = set(), set()
    for sci, found_on, is_saved in UserBird.objects.filter(user=user).values_list(
            "scientific_name", "found_on", "saved"):
        if found_on:
            found.add(sci)
        elif is_saved:
            saved.add(sci)
    return found, saved
