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


# ── The quizzes, by sound and by sight ───────────────────────────────────────

# How many of the likeliest birds to look up recordings (or photos) for, and
# how many with some to quiz on; the same for other birds seen at the place,
# picked at random; and how many birds the person is still learning the page
# may ask for. Both are cached for a week per bird, so only a first visit to a
# place waits for them.
QUIZ_CANDIDATES = 16
QUIZ_BIRDS = 12
QUIZ_SEEN_CANDIDATES = 16
QUIZ_SEEN = 12
QUIZ_MISSED = 20
# Four answers to choose from, so a quiz needs at least four birds
QUIZ_CHOICES = 4
# A photo's wrong answers come from this many of the birds nearest it in looks, so
# they aren't always the same ones
QUIZ_LOOK_ALIKES = 5


def _learnable(card: dict) -> bool:
    """Rare visitors are left out (a trip shouldn't count on them), as are
    birds no one has reported here in past years or recently."""
    return not card.get("rarity_event") and bool(card.get("has_historical") or card.get("has_recent"))


def learnable(cards: list[dict]) -> list[dict]:
    """The cards of birds worth learning, in the order given."""
    return [c for c in cards if _learnable(c)]


def quiz_candidates(cards: list[dict]) -> list[dict]:
    """The likeliest birds worth learning, best first.

    cards: species cards, highest score first."""
    return learnable(cards)[:QUIZ_CANDIDATES]


def quiz_pools(cards: list[dict], missed=(), rng=random) -> dict[str, list[dict]]:
    """The quiz's birds to look up recordings or photos for, in three pools:
    "likely", the likeliest here (quiz_candidates); "seen", others reported
    here, picked at random, those seen in the last few weeks first; and
    "missed", birds the person is still learning (missed: scientific names,
    those most in need first) that are birds of this place too, and in neither
    of the others. The page picks each question's bird from all of them, by how
    well the person knows it (static/js/quiz-memory.js)."""
    birds = learnable(cards)
    likely, rest = birds[:QUIZ_CANDIDATES], birds[QUIZ_CANDIDATES:]
    recent = [c for c in rest if c.get("has_recent")]
    earlier = [c for c in rest if not c.get("has_recent")]
    seen = rng.sample(recent, min(len(recent), QUIZ_SEEN_CANDIDATES))
    seen += rng.sample(earlier, min(len(earlier), QUIZ_SEEN_CANDIDATES - len(seen)))
    taken = {c["scientific_name"] for c in likely + seen}
    here = {c["scientific_name"]: c for c in birds}
    asked = [name for name in dict.fromkeys(missed) if name in here and name not in taken]
    return {"likely": likely, "seen": seen, "missed": [here[name] for name in asked[:QUIZ_MISSED]]}


def take_turns(places: list[list[dict]]) -> list[dict]:
    """One list of cards from several places' (a trip's shoots), each best first:
    the first of each place, then the second of each, and so on. A bird of two
    places comes once, from where it ranks best."""
    birds = {}
    for i in range(max(map(len, places), default=0)):
        for cards in places:
            if i < len(cards):
                birds.setdefault(cards[i]["scientific_name"], cards[i])
    return list(birds.values())
