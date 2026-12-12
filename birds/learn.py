"""The Learn section: short, practical articles on bird photography and
birding, and an ear-training quiz built from the birds likely at a search.

Each article's text is a template in templates/learn/<slug>.html; this
module only lists them, in reading order. It also gives the "Did you know?"
facts, from birds/data/bird_facts.json.
"""
import json
import random
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

FACTS_PATH = Path(__file__).resolve().parent / "data" / "bird_facts.json"
FACT_TOPICS = {"birds": "Birds", "birding": "Birding", "photography": "Photography"}


@dataclass(frozen=True)
class Article:
    slug: str
    title: str
    summary: str
    minutes: int  # reading time


ARTICLES = (
    Article(
        "camera-settings", "Camera settings for birds",
        "Shutter speeds that freeze a bird, the focus modes that keep up with one, "
        "and why a little noise beats a blurry frame.", 7,
    ),
    Article(
        "light", "Light and timing",
        "Golden hours, overcast days, keeping the sun behind you, and the weather, "
        "tides and seasons that put birds in front of you.", 6,
    ),
    Article(
        "fieldcraft", "Finding and approaching birds",
        "Where birds gather, how to get close without sending them off, and when "
        "to stay put and let them come to you.", 6,
    ),
    Article(
        "composition", "Composing a bird photo",
        "Eye level, a sharp eye, clean backgrounds, room to move, and the "
        "behavior that makes a picture more than a portrait.", 5,
    ),
    Article(
        "birding-basics", "Birding basics",
        "How birders tell birds apart, which tools help, and why every eBird "
        "checklist you submit makes trip planning better.", 6,
    ),
    Article(
        "ethics", "Bird first: ethics in the field",
        "Playback, nests, owls, flushing, drones and sharing locations: how to "
        "get the photo without costing the bird.", 6,
    ),
    Article(
        "reading-lebird", "Reading LeBird",
        "What a bird's score means, where the numbers come from, and what the "
        "data can't tell you.", 5,
    ),
)

BY_SLUG = {article.slug: article for article in ARTICLES}


@lru_cache(maxsize=1)
def facts() -> tuple[dict, ...]:
    """Every fact: {"topic", "text", "source_title", "source_url"}."""
    with open(FACTS_PATH, encoding="utf-8") as f:
        return tuple(json.load(f)["facts"])


def facts_context(shown: int) -> dict:
    """What templates/partials/news_and_facts.html needs: one fact at random
    to start with, every fact for "Another fact", and how many headlines to
    show at a time."""
    every = facts()
    first = random.choice(every)
    return {"fact": {**first, "topic_label": FACT_TOPICS[first["topic"]]}, "facts": every, "shown": shown}


def neighbours(slug: str) -> tuple[Article | None, Article | None]:
    """The articles before and after this one, in reading order."""
    i = [a.slug for a in ARTICLES].index(slug)
    return (ARTICLES[i - 1] if i > 0 else None,
            ARTICLES[i + 1] if i + 1 < len(ARTICLES) else None)


# ── Ear training ─────────────────────────────────────────────────────────────

# How many of the likeliest birds to look up recordings for, and how many
# with recordings to quiz on. Recordings are cached for a week per bird, so
# only a first visit to a place waits for them.
QUIZ_CANDIDATES = 16
QUIZ_BIRDS = 12
# Four answers to choose from, so a quiz needs at least four birds
QUIZ_CHOICES = 4


def quiz_candidates(cards: list[dict]) -> list[dict]:
    """The likeliest birds worth learning by ear, best first.

    cards: species cards, highest score first. Rare visitors are left out
    (a trip shouldn't count on them), as are birds no one has reported here
    in past years or recently.
    """
    likely = [
        c for c in cards
        if not c.get("rarity_event") and (c.get("has_historical") or c.get("has_recent"))
    ]
    return likely[:QUIZ_CANDIDATES]
