"""Photo ID's answer: which birds a photo most likely shows, how sure that is,
and whether each one is expected where and when the photo was taken.

Measured through the finished page (README, "Photo ID"): on 256 iNaturalist
photos from every month, with their places and dates, the first answer was
right on 92.6% and the right bird was in the top five on 95.7%; 192 answers
were sure, and 191 of those were right. The same photos centre-cropped,
without the bird finder or the place, gave 87.5%.

- The model scores each of the 1,428 US birds from the photo's summary.
- The place and date nudge those scores, gently: each bird's score is
  multiplied by (the share of local checklists reporting it then) ** ALPHA,
  with a floor, so a bird nobody reported there is unlikely but possible.
  A confident answer (KEEP) is never overturned: a rare visitor is exactly
  the photo a photographer wants named.
- Two checks say whether there's a bird at all: the bird finder found one,
  and the photo is closer to "a photo of a bird" than to everyday things.
  An answer is "sure" only when both agree and its score reaches SURE.
  Neither check: "none". Anything else: "unsure".
"""
import threading
from collections import OrderedDict
from datetime import date

import numpy as np

from birds.directory import SENSITIVE, by_scientific_name
from sightings.services.local_rates import NOT_COVERED, get_local_rates

ALPHA = 0.5
FLOOR = 5e-4          # a bird nobody reported there and then
NEUTRAL = 0.01        # a bird eBird hides or leaves out: neither expected nor unexpected
KEEP = 0.8            # the model's own first answer stays first at this score
RADIUS_KM = 16        # about 10 miles around the place
MIN_CHECKLISTS = 50   # fewer checklists than this around the place: no nudge
SURE = 0.7
BOX_SCORE = 0.3       # the bird finder's score that counts as finding a bird
CLOSE_CALL = 0.4      # a second answer this close to the first is worth comparing
TOP = 5
RADIUS_WORDS = "10 miles"


def softmax(z: np.ndarray) -> np.ndarray:
    z = z - z.max()
    e = np.exp(z)
    return e / e.sum()


def percent(share: float) -> str:
    """12%, 4.5%, 0.3%, "under 0.1%"."""
    value = share * 100
    if value >= 10:
        return f"{value:.0f}%"
    if value >= 0.1:
        return f"{value:.1f}%".replace(".0%", "%")
    return "under 0.1%"


# ---------------------------------------------------------------------------
# The bird list as the local eBird data knows it
# ---------------------------------------------------------------------------

_label_info: dict = {}


def label_info(labels: list[dict]) -> list[tuple[tuple[str, ...], str]]:
    """For each label: the names the local data uses for the bird, and why it
    might have no data ("sensitive", "not covered" or "")."""
    key = id(labels)
    if key not in _label_info:
        birds = by_scientific_name()
        out = []
        for label in labels:
            bird = birds.get(label["sci"])
            names = bird.dataset_names if bird else (label["common"],)
            if label["common"] in SENSITIVE:
                why = "sensitive"
            elif any(name in NOT_COVERED for name in names):
                why = "not covered"
            else:
                why = ""
            out.append((names, why))
        _label_info.clear()
        _label_info[key] = out
    return _label_info[key]


_prior_cache: OrderedDict = OrderedDict()
_prior_lock = threading.Lock()


def local_data(labels: list[dict], lat: float, lon: float, day: date) -> dict | None:
    """Each bird's share of eBird checklists within about 10 miles in the four
    weeks around the day (2010 to 2025): {"rates": array, "checklists": n}.
    None when the data has nothing there; "checklists" alone when too few."""
    key = (round(lat, 2), round(lon, 2), day.isoformat(), len(labels))
    with _prior_lock:
        if key in _prior_cache:
            _prior_cache.move_to_end(key)
            return _prior_cache[key]
    rates = get_local_rates(lat, lon, RADIUS_KM, day)
    if not rates:
        found = None
    else:
        checklists = next(iter(rates.values()))["checklists"]
        by_label = np.array([max((rates[n]["rate"] for n in names if n in rates), default=0.0)
                             for names, _ in label_info(labels)])
        found = {"rates": by_label, "checklists": checklists}
    with _prior_lock:
        _prior_cache[key] = found
        while len(_prior_cache) > 256:
            _prior_cache.popitem(last=False)
    return found


def clear_caches() -> None:
    """Forget the bird list's names and the local shares worked out so far (tests)."""
    _label_info.clear()
    with _prior_lock:
        _prior_cache.clear()


def prior(labels: list[dict], local: dict) -> np.ndarray:
    """The nudge for each bird from the local shares."""
    info = label_info(labels)
    out = np.maximum(local["rates"], FLOOR)
    hidden = np.array([why != "" for _, why in info])
    out[hidden] = NEUTRAL
    return out


def nudge(p: np.ndarray, weights: np.ndarray | None) -> np.ndarray:
    """The model's probabilities nudged by the place and date; a confident
    first answer stays first."""
    if weights is None:
        return p
    s = p * weights ** ALPHA
    s = s / s.sum()
    first = int(p.argmax())
    if p[first] >= KEEP and int(s.argmax()) != first:
        s[first] = s.max() * 1.0001
        s = s / s.sum()
    return s


def local_note(rate: float, checklists: int, why: str) -> dict:
    """Whether a bird is expected around the place at this time of year, in words."""
    if why == "sensitive":
        return {"kind": "hidden", "text": "eBird hides reports of this bird to protect it, so BirdLens "
                                          "can't say how often it's seen here."}
    if why == "not covered":
        return {"kind": "unknown", "text": "eBird's data leaves this bird out, so BirdLens can't say how "
                                           "often it's seen here."}
    where = f"within {RADIUS_WORDS} at this time of year"
    if rate >= 0.05:
        return {"kind": "common", "text": f"On {percent(rate)} of eBird checklists {where}."}
    if rate >= 0.005:
        return {"kind": "uncommon", "text": f"Uncommon here: on {percent(rate)} of eBird checklists {where}."}
    if rate > 0:
        return {"kind": "rare", "text": f"Rare here: on {percent(rate)} of eBird checklists {where}."}
    return {"kind": "unreported", "text": f"Not reported {where}, in {checklists:,} eBird checklists from 2010 "
                                          f"to 2025. If it's right, it's a sighting worth reporting to eBird."}


def confidence_words(score: float) -> str:
    if score >= 0.9:
        return "Very likely"
    if score >= SURE:
        return "Likely"
    if score >= 0.3:
        return "Possible"
    return "Less likely"


def identify(models, embedding: np.ndarray, lat: float | None = None, lon: float | None = None,
             day: date | None = None, box_score: float | None = None) -> dict:
    """The answer for one photo's summary. box_score is the bird finder's best
    score for the framed bird (1 for a box the person drew), or None."""
    p = softmax(models.scale * (models.text @ embedding))
    says_bird = int(np.argmax(models.generic @ embedding)) < models.generic_birds
    found_bird = box_score is not None and box_score >= BOX_SCORE

    local = None
    if lat is not None and lon is not None and day is not None:
        local = local_data(models.labels, lat, lon, day)
    usable = local is not None and local["checklists"] >= MIN_CHECKLISTS
    s = nudge(p, prior(models.labels, local) if usable else None)

    order = np.argsort(-s)[:TOP]
    info = label_info(models.labels)
    guesses = []
    for i in order:
        label = models.labels[int(i)]
        guess = {"sci": label["sci"], "common": label["common"], "score": round(float(s[i]), 4),
                 "words": confidence_words(float(s[i]))}
        if usable:
            guess["local"] = local_note(float(local["rates"][i]), local["checklists"], info[int(i)][1])
        guesses.append(guess)

    top = guesses[0]["score"]
    if not says_bird and not found_bird:
        verdict = "none"
    elif says_bird and found_bird and top >= SURE:
        verdict = "sure"
    else:
        verdict = "unsure"
    close = None
    if len(guesses) > 1 and guesses[1]["score"] >= CLOSE_CALL * top:
        close = [guesses[0]["common"], guesses[1]["common"]]
    if local is None:
        place = "none" if lat is None or day is None else "no data"
    else:
        place = "used" if usable else "thin"
    return {"verdict": verdict, "says_bird": says_bird, "found_bird": found_bird, "guesses": guesses,
            "close_call": close, "place": place,
            "checklists": local["checklists"] if local else None}
