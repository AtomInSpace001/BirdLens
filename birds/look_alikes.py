"""Birds easily taken for each other, from data/look_alikes.json
(manage.py build_look_alikes)."""
import json
from functools import lru_cache
from pathlib import Path

LOOK_ALIKES_PATH = Path(__file__).resolve().parent / "data" / "look_alikes.json"
# Where a pair added by hand goes in each bird's list, unless it's nearer already: third, the last
# the bird page shows. They're birds people confuse for more than looks, such as size and place
ADDED_AT = 2


@lru_cache(maxsize=1)
def _data() -> dict[str, tuple[str, ...]]:
    data = json.loads(LOOK_ALIKES_PATH.read_text(encoding="utf-8"))
    birds = {sci: list(others) for sci, others in data["birds"].items()}
    for pair in data["add"]:
        for bird, other in (pair, pair[::-1]):
            its = birds.setdefault(bird, [])
            if other not in its[:ADDED_AT + 1]:
                birds[bird] = [*its[:ADDED_AT], other, *(b for b in its[ADDED_AT:] if b != other)]
    for pair in data["remove"]:
        for bird, other in (pair, pair[::-1]):
            birds[bird] = [b for b in birds.get(bird, []) if b != other]
    return {sci: tuple(others) for sci, others in birds.items()}


def look_alikes(scientific_name: str) -> tuple[str, ...]:
    """The birds (eBird's scientific names) most like this one, nearest first; empty when
    LeBird has no photos to tell by."""
    return _data().get(scientific_name, ())
