"""Short passages from a bird's Wikipedia article for its species page:
where it lives, how it behaves, what it eats and what it sounds like.

One request per bird (TextExtracts, plain text with "== Heading ==" lines),
by common name and then scientific name; each passage is the first
paragraph of the matching section, cut to a few sentences.
"""
import re

import requests

from core.lookups import LookupCache

WIKIPEDIA_API_URL = "https://en.wikipedia.org/w/api.php"
HEADERS = {"User-Agent": "BirdLens/1.0 (+https://github.com/AtomInSpace001/BirdLens)"}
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
    response = requests.get(WIKIPEDIA_API_URL, params={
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
    }, headers=HEADERS, timeout=TIMEOUT)
    response.raise_for_status()
    pages = (response.json().get("query") or {}).get("pages") or []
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
    passages = {topic: _passage(sections, topic) for topic in TOPICS}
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


def _passage(sections: list[dict], topic: str) -> str | None:
    words = TOPICS[topic]
    for i, section in enumerate(sections):
        if not section["words"] & set(words):
            continue
        if topic == "habitat" and "habitat" not in section["words"]:
            # Prefer a heading that names habitat; "Distribution" alone is a fallback
            if any("habitat" in s["words"] for s in sections):
                continue
        text = _first_paragraph(section["body"])
        if not text:
            for sub in _subsections(sections, i):
                if topic == "behavior" and sub["words"] & set(NOT_BEHAVIOR):
                    continue
                text = _first_paragraph(sub["body"])
                if text:
                    break
        if text:
            return _trim(text)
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
