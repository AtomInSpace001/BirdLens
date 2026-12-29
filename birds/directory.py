"""Every bird on the US list, searchable by name, for the Birds and
Migration pages.

The list is birds/data/us_birds.json (built from eBird's taxonomy by
`manage.py build_us_birds`). Each bird gets its family, its BirdLens group,
and how commonly birders report it across the lower 48: the share of all
checklists in the local eBird data that report it.
"""
import difflib
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

from birds.utils import get_species_category, us_families
from sightings.services.local_rates import NOT_COVERED, RENAMED
from sightings.services.migration import MIN_MAP_SHARE

# Same order and names as the filters on a search's results
GROUPS = (
    ("raptor", "Raptors"), ("waterbird", "Waterbirds"), ("warbler", "Warblers"),
    ("songbird", "Songbirds"), ("shorebird", "Shorebirds"), ("hummingbird", "Hummingbirds"),
    ("other", "Other"),
)
GROUP_NAMES = dict(GROUPS)
# How a sentence counts birds in each group: "1 raptor", "12 raptors"
GROUP_NOUNS = {
    "": ("bird", "birds"), "raptor": ("raptor", "raptors"), "waterbird": ("waterbird", "waterbirds"),
    "warbler": ("warbler", "warblers"), "songbird": ("songbird", "songbirds"),
    "shorebird": ("shorebird", "shorebirds"), "hummingbird": ("hummingbird", "hummingbirds"),
    "other": ("other bird", "other birds"),
}


def count_of(n: int, group: str = "") -> str:
    """ "1 raptor", "1,428 birds"."""
    singular, plural = GROUP_NOUNS[group]
    return f"{n:,} {singular if n == 1 else plural}"

# Words in family names that say nothing about the birds ("Thrushes and Allies")
FAMILY_FILLER = frozenset({"and", "allies", "the", "of"})

# Birds eBird treats as sensitive everywhere, hiding their reports to protect
# them from disturbance or capture, so the data has none ("Sensitive species
# in eBird", support.ebird.org, checked December 2026). The last line's it
# hides across the US only: the data has under 30 reports of each in 16 years,
# against 10,000 of a Yellow Rail and 290,000 of a Short-eared Owl.
SENSITIVE = frozenset({
    "Great Gray Owl", "Northern Hawk Owl", "Spotted Owl", "Gyrfalcon",
    "Gunnison Sage-Grouse", "Lesser Prairie-Chicken",
    "Long-eared Owl", "Black Rail", "Ferruginous Pygmy-Owl",
})


@dataclass(frozen=True)
class Missing:
    """Weeks the data has no reports of a bird in, though it stays all year."""
    weeks: range   # of the data, each pooling four: those with half or more missing
    months: str
    why: str


# eBird can hide a bird for a season too. The only one missing like this, of 235
# grouse, owls, raptors and others whose years were checked in December 2026
MISSING = {"Greater Sage-Grouse": Missing(range(5, 23), "February to May", "when it gathers on leks")}


def missing_weeks(names) -> Missing | None:
    return next((MISSING[name] for name in names if name in MISSING), None)


# Birds eBird has since split in two. The data counts both halves under the
# old name, which RENAMED gives to the other half.
SPLIT_FROM = {"Western Marsh Wren": "Marsh Wren", "Prairie Willet": "Willet"}


@dataclass(frozen=True)
class Bird:
    common_name: str
    scientific_name: str
    family: str                 # English family name, e.g. "Hawks, Eagles, and Kites"
    group: str                  # a key of GROUP_NAMES
    old_names: tuple[str, ...]  # earlier eBird names the local data still uses (RENAMED)

    @property
    def dataset_names(self) -> tuple[str, ...]:
        """The names the bird goes by in the local eBird data."""
        return (self.common_name, *self.old_names)


@dataclass(frozen=True)
class _Keys:
    """A bird's names, normalised for matching (see normalise)."""
    name: str
    words: tuple[str, ...]
    compact: str
    scientific: str
    scientific_words: tuple[str, ...]
    old: tuple[str, ...]
    family_words: tuple[str, ...]


def normalise(text: str) -> str:
    """Lowercase words without accents, apostrophes or hyphens:
    "Cooper's Hawk" -> "coopers hawk", "Red-tailed" -> "red tailed"."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"['`]", "", text.lower())
    return " ".join(re.findall(r"[a-z0-9]+", text))


@lru_cache(maxsize=1)
def _directory() -> tuple[tuple[Bird, ...], tuple[_Keys, ...], tuple[str, ...]]:
    """(birds, their match keys, every word in their names) for the US list."""
    old_by_scientific: dict[str, list[str]] = {}
    for old, scientific in RENAMED.items():
        old_by_scientific.setdefault(scientific, []).append(old)

    birds, keys, vocabulary = [], [], set()
    for info in us_families().values():
        family_words = tuple(w for w in normalise(info["name"]).split() if w not in FAMILY_FILLER)
        for common, scientific in info["species"]:
            old = tuple(sorted(n for n in old_by_scientific.get(scientific, []) if n != common))
            bird = Bird(common, scientific, info["name"], get_species_category(common, scientific), old)
            name = normalise(common)
            birds.append(bird)
            keys.append(_Keys(
                name=name,
                words=tuple(name.split()),
                compact=name.replace(" ", ""),
                scientific=normalise(scientific),
                scientific_words=tuple(normalise(scientific).split()),
                old=tuple(normalise(n) for n in old),
                family_words=family_words,
            ))
            vocabulary.update(name.split())
            vocabulary.update(w for n in old for w in normalise(n).split())
            vocabulary.update(family_words)
    return tuple(birds), tuple(keys), tuple(sorted(vocabulary))


def all_birds() -> tuple[Bird, ...]:
    return _directory()[0]


def by_scientific_name() -> dict[str, Bird]:
    return {bird.scientific_name: bird for bird in all_birds()}


def national_share(bird: Bird, shares: dict[str, float]) -> float | None:
    """The share of lower-48 checklists reporting the bird, from
    local_rates.get_national_shares(); None when the data doesn't have it."""
    found = [shares[name] for name in bird.dataset_names if name in shares]
    return min(sum(found), 1.0) if found else None


def has_map(share: float | None) -> bool:
    """Whether a bird with this national share has a migration map worth
    opening (migration.has_migration_data, from the share already in hand)."""
    return share is not None and share >= MIN_MAP_SHARE


def is_regular(bird: Bird, share: float | None) -> bool:
    """Whether birders in the lower 48 report it regularly, or would if eBird didn't hide
    it or count it with another."""
    return has_map(share) or bird.common_name in SENSITIVE or bird.common_name in SPLIT_FROM


def share_text(bird: Bird, share: float | None) -> str:
    """How commonly the bird is reported, in words for a list row."""
    if bird.common_name in SENSITIVE:
        return "Hidden by eBird to protect it"
    if share is None:
        if bird.common_name in NOT_COVERED:
            return "Not measured: most reports are of domestic birds"
        if bird.common_name in SPLIT_FROM:
            return f"Counted as {SPLIT_FROM[bird.common_name]} in the data"
        return "Not in the lower-48 data"
    percent = round(share * 100, 1)
    if percent >= 1:
        return f"On {percent:.0f}% of checklists"
    if percent >= 0.1:
        return f"On {percent:.1f}% of checklists"
    return "On under 0.1% of checklists"


# ── Search ───────────────────────────────────────────────────────────────────
# Tiers, best first. Within a tier the most commonly reported bird comes
# first, so "crane" gives Sandhill Crane before the rare Crane Hawk.
# Substring matches are kept only when nothing better matched: "owl" is
# inside Yellowlegs and Meadowlark.
EXACT, WORDS, SCIENTIFIC, OLD_NAME, FAMILY, INSIDE = range(6)
CLOSE_ENOUGH = 0.75  # difflib ratio for "did you mean" spelling fixes


def _word_matches(query_word: str, word: str) -> bool:
    """A query word matches a name word it begins, or the plural of it
    ("hawks" finds Hawk, "finches" finds Finch)."""
    if word.startswith(query_word):
        return True
    if len(query_word) > 3 and query_word.endswith("es") and word == query_word[:-2]:
        return True
    return len(query_word) > 3 and query_word.endswith("s") and word == query_word[:-1]


def _all_words_match(query_words, words) -> bool:
    return all(any(_word_matches(q, w) for w in words) for q in query_words)


def _tier(keys: _Keys, query: str, query_words: list[str], compact: str) -> int | None:
    if query in (keys.name, keys.scientific) or query in keys.old:
        return EXACT
    if keys.compact.startswith(compact) or _all_words_match(query_words, keys.words):
        return WORDS
    if keys.scientific.startswith(query) or _all_words_match(query_words, keys.scientific_words):
        return SCIENTIFIC
    if any(old.startswith(query) or _all_words_match(query_words, old.split()) for old in keys.old):
        return OLD_NAME
    if _all_words_match(query_words, keys.family_words):
        return FAMILY
    if compact in keys.compact:
        return INSIDE
    return None


def _matches(query: str) -> list[tuple[int, int]]:
    """(tier, index into all_birds()) for every bird the normalised query finds."""
    query_words = query.split()
    compact = query.replace(" ", "")
    found = []
    for i, keys in enumerate(_directory()[1]):
        tier = _tier(keys, query, query_words, compact)
        if tier is not None:
            found.append((tier, i))
    if any(tier < INSIDE for tier, _ in found):
        found = [(tier, i) for tier, i in found if tier < INSIDE]
    return found


def _spelling_fix(query: str) -> str | None:
    """The query with misspelt words swapped for the closest name words
    ("cardnal" -> "cardinal"), or None when there's nothing close."""
    vocabulary = _directory()[2]
    fixed, changed = [], False
    for word in query.split():
        if any(v.startswith(word) for v in vocabulary):
            fixed.append(word)
            continue
        close = difflib.get_close_matches(word, vocabulary, n=1, cutoff=CLOSE_ENOUGH)
        if not close:
            return None
        fixed.append(close[0])
        changed = True
    return " ".join(fixed) if changed else None


@dataclass
class SearchResult:
    birds: list[Bird]       # best match first
    query: str              # the search as typed (trimmed)
    corrected: str = ""     # the spelling searched instead, when the query found nothing


def search(text: str, shares: dict[str, float] | None = None, keep=None) -> SearchResult:
    """Birds matching a search, best match first.

    Matches whole names, the start of a name or of its words ("red tail"
    finds Red-tailed Hawk), scientific names ("buteo"), older names the data
    still uses ("willet"), and family names ("ducks" finds teal and
    mergansers too). Birds equally good matches come most commonly reported
    first (shares, from get_national_shares), then alphabetically. When
    nothing matches, a close spelling is searched instead.

    keep: an optional test a bird must pass (e.g. has migration data).
    """
    text = text.strip()[:100]
    query = normalise(text)
    if not query:
        return SearchResult([], text)
    shares = shares or {}
    birds = all_birds()

    def ranked(q: str) -> list[Bird]:
        found = [(tier, birds[i]) for tier, i in _matches(q) if keep is None or keep(birds[i])]
        found.sort(key=lambda pair: (pair[0], -(national_share(pair[1], shares) or -1), pair[1].common_name))
        return [bird for _, bird in found]

    results = ranked(query)
    if results:
        return SearchResult(results, text)
    fixed = _spelling_fix(query)
    if fixed:
        results = ranked(fixed)
        if results:
            return SearchResult(results, text, corrected=fixed)
    return SearchResult([], text)


def most_reported(shares: dict[str, float]) -> list[Bird]:
    """Every bird, most commonly reported first; birds the data doesn't
    have come last, alphabetically."""
    return sorted(all_birds(), key=lambda bird: (-(national_share(bird, shares) or -1), bird.common_name))
