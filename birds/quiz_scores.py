"""How hard each quiz question is, from everyone's answers, and what the quizzes
do about it:

- a photo or recording that most people get wrong is left out: it's more likely
  unclear, or the wrong bird, than hard;
- the page asks about a bird someone is learning with its easier ones, and about
  one they know with its harder ones (static/js/quiz-memory.js);
- the birds people really take it for are among the wrong answers.

Only totals are kept (birds.models), never who answered. Each browser sends its
first answer to each photo or recording: after that it's memory of the picture.
"""
from collections import defaultdict

from django.core import signing
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils.crypto import constant_time_compare

from birds.models import QuizClue, QuizMixUp

# Answers before a clue's share of right ones says anything about it, and before
# a low one counts against it. With four choices, guessing gets a quarter right
RATED, JUDGED, UNCLEAR = 5, 30, .25
# A mix-up counts once the other bird has been offered this often, and picked this share of the time
OFFERED, PICKED = 10, .15

_signer = signing.Signer(salt="quiz-clue")


def key(kind: str, scientific_name: str, page: str) -> str:
    """Proof that LeBird asked this question, sent back with its answer: without it
    anyone could fill the table with made-up ones."""
    return _signer.signature(f"{kind}|{scientific_name}|{page}")


def is_ours(kind: str, scientific_name: str, page: str, its_key: str) -> bool:
    return constant_time_compare(key(kind, scientific_name, page), its_key)


def _add(model, which: dict, **more: int) -> None:
    """Adds to a row's totals, starting the row when it's the first."""
    adding = {field: F(field) + n for field, n in more.items()}
    if model.objects.filter(**which).update(**adding):
        return
    try:
        with transaction.atomic():
            model.objects.create(**which, **more)
    except IntegrityError:   # someone else's first answer came between the two
        model.objects.filter(**which).update(**adding)


def record(kind: str, scientific_name: str, page: str, picked: str, others) -> None:
    """One answer: the bird picked, and the wrong birds it was offered among."""
    with transaction.atomic():
        _add(QuizClue, {"kind": kind, "scientific_name": scientific_name, "page": page},
             asked=1, right=int(picked == scientific_name))
        for other in others:
            _add(QuizMixUp, {"kind": kind, "scientific_name": scientific_name, "other": other},
                 offered=1, picked=int(picked == other))


def rate(kind: str, clues: dict[str, list[dict]]) -> dict[str, list[dict]]:
    """Each bird's photos or recordings (dicts with their "page"), with "key" and
    "ease", the share of answers that were right (None before there are enough).
    Those most people get wrong are left out, unless they're all a bird has."""
    totals = {(c.scientific_name, c.page): c
              for c in QuizClue.objects.filter(kind=kind, scientific_name__in=list(clues))}
    rated = {}
    for sci, its_clues in clues.items():
        kept, unclear = [], []
        for clue in its_clues:
            total = totals.get((sci, clue.get("page")))
            ease = total.right / total.asked if total and total.asked >= RATED else None
            bad = ease is not None and total.asked >= JUDGED and ease <= UNCLEAR
            (unclear if bad else kept).append({**clue, "ease": ease, "key": key(kind, sci, clue.get("page") or "")})
        rated[sci] = kept or unclear
    return rated


def taken_for(kind: str, names) -> dict[str, list[str]]:
    """The birds each of these is really taken for, most often first."""
    found = defaultdict(list)
    for mix_up in QuizMixUp.objects.filter(kind=kind, scientific_name__in=list(names), offered__gte=OFFERED):
        share = mix_up.picked / mix_up.offered
        if share >= PICKED:
            found[mix_up.scientific_name].append((share, mix_up.other))
    return {sci: [other for _, other in sorted(others, reverse=True)] for sci, others in found.items()}
