"""Short passages from a bird's Wikipedia article for its species page:
where it lives, how it behaves, what it eats and what it sounds like.

One request per bird (TextExtracts, plain text with "== Heading ==" lines),
by common name and then scientific name; each passage is the first
paragraph of the matching section, cut to a few sentences.
"""
import re

from core.lookups import LookupCache, get_json

WIKIPEDIA_API_URL = "https://en.wikipedia.org/w/api.php"
TIMEOUT = (4, 10)
MAX_CHARS = 600

# Which headings feed which passage (matched on lowercase words in the heading)
TOPICS = {
    "habitat": ("habitat", "distribution", "range"),
    "behavior": ("behavior", "behaviour", "ecology"),
    "diet": ("diet", "feeding", "food", "foraging"),
    "voice": ("vocalization", "vocalisation", "vocalizations", "vocalisations", "voice", "song", "songs", "calls"),
}
# Inside a behavior section, these subsections have passages of their own
NOT_BEHAVIOR = TOPICS["diet"] + TOPICS["voice"]

_HEADING = re.compile(r"^(={2,})\s*(.+?)\s*\1\s*$")
_SENTENCE_END = re.compile(r"(?<!\bSt\.)(?<!\bMt\.)(?<!\bsp\.)(?<=[.!?])\s+(?=[A-Z])")

# Articles change slowly; keep answers for a week per bird
_lookups = LookupCache(ttl=7 * 24 * 3600)


def get_wiki_sections(common_name: str, scientific_name: str) -> dict | None:
    """{"title", "url", "habitat", "behavior", "diet", "voice"}, each passage a
    string or None; None when there's no article or none of the sections."""
    return _lookups.lookup(("wiki", common_name, scientific_name), _sections, common_name, scientific_name)


def _fetch(title: str) -> dict | None:
    answer = get_json(WIKIPEDIA_API_URL, {
        "action": "query",
        "format": "json",
        "formatversion": "2",
        "prop": "extracts|info|pageprops",
        "explaintext": "1",
        "exsectionformat": "wiki",
        "inprop": "url",
        "ppprop": "disambiguation",
        "redirects": "1",
        "titles": title,
    }, TIMEOUT)
    pages = (answer.get("query") or {}).get("pages") or []
    if not pages:
        return None
    page = pages[0]
    if page.get("missing") or page.get("invalid") or "disambiguation" in (page.get("pageprops") or {}):
        return None
    return page if page.get("extract") else None


def _sections(common_name: str, scientific_name: str) -> dict | None:
    page = None
    for title in (common_name, scientific_name):
        if title and page is None:
            page = _fetch(title)
    if page is None:
        return None
    sections = split_sections(page["extract"])
    # A section like "Behavior and habitat" answers two topics: its words show once, under the first
    passages, used = {}, set()
    for topic in TOPICS:
        text = _passage(sections, topic, used)
        passages[topic] = text
        used.add(text)
    if not any(passages.values()):
        return None
    return {"title": page.get("title") or common_name, "url": page.get("fullurl") or "", **passages}


def split_sections(text: str) -> list[dict]:
    """[{"level", "words", "heading", "body"}] in article order. body is the
    text directly under the heading, before any subheading; the lead (before
    the first heading) is left out."""
    sections, current = [], None
    for line in text.splitlines():
        match = _HEADING.match(line.strip())
        if match:
            heading = match.group(2)
            current = {
                "level": len(match.group(1)),
                "heading": heading,
                "words": set(re.findall(r"[a-z]+", heading.lower())),
                "body": [],
            }
            sections.append(current)
        elif current is not None:
            current["body"].append(line)
    for section in sections:
        section["body"] = "\n".join(section["body"]).strip()
    return sections


def _subsections(sections: list[dict], index: int) -> list[dict]:
    level = sections[index]["level"]
    found = []
    for section in sections[index + 1:]:
        if section["level"] <= level:
            break
        found.append(section)
    return found


def _passage(sections: list[dict], topic: str, used: set) -> str | None:
    """The first passage about the topic that isn't already used for another."""
    words = TOPICS[topic]
    for i, section in enumerate(sections):
        if not section["words"] & set(words):
            continue
        if topic == "habitat" and "habitat" not in section["words"]:
            # Prefer a heading that names habitat; "Distribution" alone is a fallback
            if any("habitat" in s["words"] for s in sections):
                continue
        text = _trim(_first_paragraph(section["body"]))
        if not text or text in used:
            for sub in _subsections(sections, i):
                if topic == "behavior" and sub["words"] & set(NOT_BEHAVIOR):
                    continue
                text = _trim(_first_paragraph(sub["body"]))
                if text and text not in used:
                    break
        if text and text not in used:
            return text
    return None


def _first_paragraph(body: str) -> str:
    for paragraph in body.split("\n"):
        paragraph = " ".join(paragraph.split())
        if len(paragraph) >= 80:  # skip stray short lines and one-line notes
            return paragraph
    return ""


def _trim(text: str) -> str:
    """Whole sentences up to about MAX_CHARS (always at least one)."""
    kept = ""
    for sentence in _SENTENCE_END.split(text):
        if kept and len(kept) + 1 + len(sentence) > MAX_CHARS:
            break
        kept = f"{kept} {sentence}".strip()
    return kept
