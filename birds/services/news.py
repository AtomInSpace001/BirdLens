"""Bird news for the Learn page and home: recent headlines from a few bird,
birding and bird-photography sites' RSS feeds.

Only each story's headline, link, date and site are kept and shown; the
story itself stays on its site. Each feed is asked at most once every
FRESH_SECONDS, by one worker at a time (the cache is shared in production),
and its headlines are kept for KEEP_SECONDS, so a feed that's down or broken
keeps its last good headlines and never empties the others.

Feeds are outside data: a feed may be at most MAX_BYTES, may not declare a
DOCTYPE or entities (so nothing can expand), and only http(s) links are
kept. Titles lose any HTML and are cut to MAX_TITLE characters.
"""
import html
import logging
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import requests
from django.core.cache import cache

from core.lookups import run_all

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": "BirdLens/1.0 (+https://github.com/AtomInSpace001/BirdLens)",
    "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.8",
}
TIMEOUT = (4, 10)
FETCH_WAIT = 12            # seconds a page's request waits for all the feeds
FRESH_SECONDS = 3 * 3600   # ask a feed again after this
RETRY_SECONDS = 20 * 60    # after a failure, wait this long before asking again
KEEP_SECONDS = 14 * 24 * 3600
MAX_BYTES = 2 * 1024 * 1024
MAX_ITEMS = 30             # per feed
MAX_TITLE = 160
ATOM = "{http://www.w3.org/2005/Atom}"
DC_DATE = "{http://purl.org/dc/elements/1.1/}date"
# A feed with a DTD could declare entities that expand; feeds never need one
DTD = re.compile(rb"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)
TAG = re.compile(r"<[^>]*>")
# Shopping posts some sites put in their feeds: not news
DEAL = re.compile(r"\$\d[\d,.]*\s+off\b|\b\d+%\s+off\b|\b(black friday|cyber monday|prime day)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Feed:
    slug: str
    source: str            # the site's name, as shown
    url: str
    topic: str = "news"    # "news" or "photography"
    max_age_days: int = 60  # older stories are left out


# Checked 2026-12-12: each answers with well-formed RSS to LeBird's User-Agent.
# Photography first: its stories also appear in Birds & Blooms' birding feed.
FEEDS = (
    Feed("audubon", "Audubon", "https://www.audubon.org/rss.xml"),
    Feed("birdlife", "BirdLife International", "https://www.birdlife.org/feed/"),
    Feed("birdwatching", "BirdWatching", "https://www.birdwatchingdaily.com/feed/"),
    Feed("bnb-photography", "Birds & Blooms", "https://www.birdsandblooms.com/birding/bird-photography/feed/",
         topic="photography", max_age_days=365),
    Feed("bnb-birding", "Birds & Blooms", "https://www.birdsandblooms.com/birding/feed/"),
)


class FeedError(Exception):
    pass


def clean_title(raw: str | None) -> str:
    """Plain text: entities decoded, tags dropped, spaces collapsed, cut short."""
    text = " ".join(TAG.sub(" ", html.unescape(raw or "")).split())
    if len(text) > MAX_TITLE:
        text = text[:MAX_TITLE - 1].rsplit(" ", 1)[0] + "…"
    return text


def clean_link(raw: str | None) -> str | None:
    """The link if it's an http(s) address of reasonable length, else None."""
    link = (raw or "").strip()
    if not link or len(link) > 600 or any(c.isspace() for c in link):
        return None
    parts = urlsplit(link)
    return link if parts.scheme in ("http", "https") and parts.netloc else None


def _date(raw: str | None) -> datetime | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        when = parsedate_to_datetime(raw)                       # RSS: "Fri, 11 Dec 2026 17:59:31 EST"
    except (TypeError, ValueError, IndexError):
        try:
            when = datetime.fromisoformat(raw)                   # Atom and dc:date: ISO 8601
        except ValueError:
            return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def parse(body: bytes, feed: Feed, now: datetime | None = None) -> list[dict]:
    """The feed's stories, newest first: [{"title", "link", "date" (ISO),
    "source", "topic"}]. Stories without a title, an http(s) link or a date,
    dated more than a day ahead, or selling something ("$80 off") are left
    out. Raises FeedError when the body isn't a feed it can read."""
    now = now or datetime.now(UTC)
    body = body.lstrip()   # some feeds start with a blank line before <?xml
    if len(body) > MAX_BYTES:
        raise FeedError("feed too large")
    if DTD.search(body):
        raise FeedError("feed declares a DTD")
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise FeedError(f"not well-formed XML: {exc}") from exc
    if root.tag == "rss":
        entries = [(item.findtext("title"), item.findtext("link"),
                    item.findtext("pubDate") or item.findtext(DC_DATE))
                   for item in root.iterfind("./channel/item")]
    elif root.tag == f"{ATOM}feed":
        entries = []
        for entry in root.iterfind(f"{ATOM}entry"):
            links = entry.findall(f"{ATOM}link")
            link = next((el.get("href") for el in links if el.get("rel", "alternate") == "alternate"), None)
            entries.append((entry.findtext(f"{ATOM}title"), link,
                            entry.findtext(f"{ATOM}published") or entry.findtext(f"{ATOM}updated")))
    else:
        raise FeedError(f"not an RSS or Atom feed: {root.tag[:40]}")
    stories = []
    for title, link, raw_date in entries:
        title, link, when = clean_title(title), clean_link(link), _date(raw_date)
        if not title or not link or when is None or when > now + timedelta(days=1) or DEAL.search(title):
            continue
        stories.append({"title": title, "link": link, "date": when.astimezone(UTC).isoformat(),
                        "source": feed.source, "topic": feed.topic})
    stories.sort(key=lambda s: s["date"], reverse=True)
    return stories[:MAX_ITEMS]


def fetch(feed: Feed) -> list[dict]:
    """Ask the feed's site for it, reading at most MAX_BYTES."""
    with requests.get(feed.url, headers=HEADERS, timeout=TIMEOUT, stream=True) as response:
        response.raise_for_status()
        body = b""
        for chunk in response.iter_content(64 * 1024):
            body += chunk
            if len(body) > MAX_BYTES:
                raise FeedError("feed too large")
    return parse(body, feed)


def get_feed(feed: Feed) -> list[dict]:
    """The feed's stories, from the cache while they're fresh. A failed
    fetch keeps the last good stories and waits RETRY_SECONDS to ask again."""
    key = f"news:{feed.slug}"
    kept = cache.get(key)
    now = time.time()
    if kept is not None and now < kept["ask_after"]:
        return kept["stories"]
    # One worker asks; the others answer with what's kept meanwhile
    if not cache.add(f"{key}:asking", True, timeout=60):
        return kept["stories"] if kept else []
    try:
        stories = fetch(feed)
        ask_after = now + FRESH_SECONDS
    except Exception as exc:
        logger.warning("News feed %s failed: %s: %s", feed.slug, type(exc).__name__, exc)
        stories = kept["stories"] if kept else []
        ask_after = now + RETRY_SECONDS
    finally:
        cache.delete(f"{key}:asking")
    cache.set(key, {"stories": stories, "ask_after": ask_after}, KEEP_SECONDS)
    return stories


def get_headlines(now: datetime | None = None) -> list[dict]:
    """Every feed's recent stories, newest first, each link once (the first
    feed's), each within its feed's max_age_days."""
    now = now or datetime.now(UTC)
    found = run_all({feed.slug: (lambda feed=feed: get_feed(feed)) for feed in FEEDS}, timeout=FETCH_WAIT)
    seen, headlines = set(), []
    for feed in FEEDS:
        oldest = now - timedelta(days=feed.max_age_days)
        for story in found.get(feed.slug) or []:
            if datetime.fromisoformat(story["date"]) >= oldest and story["link"] not in seen:
                seen.add(story["link"])
                headlines.append(story)
    headlines.sort(key=lambda s: s["date"], reverse=True)
    return headlines
