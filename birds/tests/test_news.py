"""News and facts: headlines read from bird sites' feeds (never the network
here), kept through a feed's failures, and the "Did you know?" facts, each
with its source, on the Learn page and home."""
import json
from datetime import UTC, datetime, timedelta
from unittest import mock
from urllib.parse import urlsplit

import requests
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from birds import learn
from birds.services import news
from core import lookups

from .helpers import assert_inline_scripts_parse

NOW = datetime(2026, 12, 12, 18, 0, tzinfo=UTC)
FEED = news.Feed("test", "Test Birds", "https://example.org/feed/")
PHOTO = news.Feed("photo", "Test Photos", "https://example.org/photo/feed/", topic="photography", max_age_days=365)


def rss(*items, lead=""):
    """An RSS 2.0 feed of items: (title, link, pubDate) tuples, or raw XML strings."""
    body = "".join(
        item if isinstance(item, str) else
        f"<item><title>{item[0]}</title><link>{item[1]}</link><pubDate>{item[2]}</pubDate></item>"
        for item in items)
    return (f'{lead}<?xml version="1.0" encoding="UTF-8"?>'
            f'<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><title>T</title>'
            f"{body}</channel></rss>").encode()


def story(title, day, link=None, source="Test Birds", topic="news"):
    return {"title": title, "link": link or f"https://example.org/{title.replace(' ', '-')}",
            "date": (NOW - timedelta(days=day)).isoformat(), "source": source, "topic": topic}


class ParseTests(SimpleTestCase):
    def parse(self, body, feed=FEED):
        return news.parse(body, feed, now=NOW)

    def test_reads_headline_link_date_and_site(self):
        stories = self.parse(rss(("Snowy Owls move south", "https://example.org/owls",
                                  "Fri, 11 Dec 2026 17:59:31 EST")))
        self.assertEqual(stories, [{"title": "Snowy Owls move south", "link": "https://example.org/owls",
                                    "date": "2026-12-11T22:59:31+00:00", "source": "Test Birds", "topic": "news"}])

    def test_newest_first(self):
        stories = self.parse(rss(("Older", "https://example.org/1", "Mon, 07 Dec 2026 10:00:00 +0000"),
                                 ("Newer", "https://example.org/2", "Thu, 10 Dec 2026 10:00:00 +0000")))
        self.assertEqual([s["title"] for s in stories], ["Newer", "Older"])

    def test_headlines_are_plain_text(self):
        stories = self.parse(rss(
            ("&lt;b&gt;Grassland  birds&lt;/b&gt; &amp;amp; the farmers&amp;#8217; fields ",
             "https://example.org/1", "Thu, 10 Dec 2026 10:00:00 +0000"),
            "<item><title><![CDATA[Cranes <em>return</em> to Indiana]]></title><link>https://example.org/2</link>"
            "<pubDate>Wed, 09 Dec 2026 10:00:00 +0000</pubDate></item>"))
        self.assertEqual([s["title"] for s in stories],
                         ["Grassland birds & the farmers’ fields", "Cranes return to Indiana"])

    def test_long_headlines_are_cut_at_a_word(self):
        title = self.parse(rss(("word " * 80, "https://example.org/1", "Thu, 10 Dec 2026 10:00:00 +0000")))[0]["title"]
        self.assertLessEqual(len(title), news.MAX_TITLE)
        self.assertTrue(title.endswith("word…"), title)

    def test_only_web_links_are_kept(self):
        day = "Thu, 10 Dec 2026 10:00:00 +0000"
        stories = self.parse(rss(("Good", "https://example.org/good", day), ("Plain http", "http://example.org/ok", day),
                                 ("Script", "javascript:alert(1)", day), ("Data", "data:text/html,hi", day),
                                 ("Relative", "/news/1", day), ("Spaced", "https://example.org/a b", day),
                                 ("Empty", "", day)))
        self.assertEqual([s["title"] for s in stories], ["Good", "Plain http"])

    def test_stories_without_a_title_or_date_or_from_the_future_are_left_out(self):
        stories = self.parse(rss(
            ("", "https://example.org/1", "Thu, 10 Dec 2026 10:00:00 +0000"),
            "<item><title>No date</title><link>https://example.org/2</link></item>",
            ("Bad date", "https://example.org/3", "sometime soon"),
            ("Next week", "https://example.org/4", "Sat, 19 Dec 2026 10:00:00 +0000"),
            "<item><title>DC date</title><link>https://example.org/5</link>"
            "<dc:date>2026-12-08T12:00:00Z</dc:date></item>"))
        self.assertEqual([(s["title"], s["date"]) for s in stories], [("DC date", "2026-12-08T12:00:00+00:00")])

    def test_shopping_posts_are_left_out(self):
        day = "Thu, 10 Dec 2026 10:00:00 +0000"
        stories = self.parse(rss(("Kiwibit's Bird Feeder Camera Is $80 Off for Black Friday", "https://example.org/1", day),
                                 ("Binoculars 30% off today", "https://example.org/2", day),
                                 ("Cyber Monday picks for birders", "https://example.org/3", day),
                                 ("A deal to protect 300 acres of wetland", "https://example.org/4", day)))
        self.assertEqual([s["title"] for s in stories], ["A deal to protect 300 acres of wetland"])

    def test_a_blank_line_before_the_declaration_is_fine(self):
        self.assertEqual(len(self.parse(rss(("A", "https://example.org/1", "Thu, 10 Dec 2026 10:00:00 +0000"),
                                            lead="\n"))), 1)

    def test_reads_atom(self):
        body = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>T</title>
            <entry><title type="html">Owl &amp;amp; moon</title><link rel="self" href="https://example.org/api/1"/>
              <link rel="alternate" href="https://example.org/owl"/><updated>2026-12-10T08:00:00-05:00</updated></entry>
            <entry><title>Godwits</title><link href="https://example.org/godwits"/>
              <published>2026-12-11T08:00:00Z</published><updated>2026-12-11T09:00:00Z</updated></entry>
        </feed>"""
        self.assertEqual([(s["title"], s["link"], s["date"]) for s in self.parse(body)], [
            ("Godwits", "https://example.org/godwits", "2026-12-11T08:00:00+00:00"),
            ("Owl & moon", "https://example.org/owl", "2026-12-10T13:00:00+00:00"),
        ])

    def test_a_feed_keeps_its_topic(self):
        stories = self.parse(rss(("Light", "https://example.org/1", "Thu, 10 Dec 2026 10:00:00 +0000")), PHOTO)
        self.assertEqual((stories[0]["source"], stories[0]["topic"]), ("Test Photos", "photography"))

    def test_at_most_max_items(self):
        items = [(f"S{i}", f"https://example.org/{i}", "Thu, 10 Dec 2026 10:00:00 +0000") for i in range(50)]
        self.assertEqual(len(self.parse(rss(*items))), news.MAX_ITEMS)

    def test_what_isnt_a_safe_feed_is_refused(self):
        laughs = (b'<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;">]>'
                  b"<rss><channel><item><title>&b;</title></item></channel></rss>")
        for body in (laughs,
                     b'<!doctype html><html><body>Just a moment</body></html>',
                     b"<html><body><p>Not a feed</p></body></html>",
                     b"<rss><channel><item><title>Broken & raw</title></item></channel></rss>",
                     b"",
                     rss(("A", "https://example.org/1", "Thu, 10 Dec 2026 10:00:00 +0000")) + b" " * news.MAX_BYTES):
            with self.assertRaises(news.FeedError, msg=body[:40]):
                self.parse(body)


class FakeResponse:
    def __init__(self, chunks, status=200):
        self.chunks, self.status_code, self.headers, self.text = chunks, status, {}, ""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def iter_content(self, size):
        yield from self.chunks


class FetchTests(SimpleTestCase):
    def test_asks_as_lebird_and_reads_the_feed(self):
        body = rss(("Owls", "https://example.org/owls", "Thu, 10 Dec 2026 10:00:00 +0000"))
        with mock.patch.object(lookups.requests, "get", return_value=FakeResponse([body[:50], body[50:]])) as get:
            self.assertEqual([s["title"] for s in news.fetch(FEED)], ["Owls"])
        self.assertEqual(get.call_args.args, (FEED.url,))
        self.assertEqual(get.call_args.kwargs["headers"]["User-Agent"],
                         "BirdLens/1.0 (+https://github.com/AtomInSpace001/BirdLens)")
        self.assertTrue(get.call_args.kwargs["stream"])
        self.assertEqual(get.call_args.kwargs["timeout"], news.TIMEOUT)

    def test_stops_reading_a_feed_thats_too_big(self):
        chunks = (b"x" * (1024 * 1024) for _ in range(10))
        with mock.patch.object(lookups.requests, "get", return_value=FakeResponse(chunks)):
            with self.assertRaises(news.FeedError):
                news.fetch(FEED)

    def test_an_error_page_raises(self):
        with mock.patch.object(lookups.requests, "get", return_value=FakeResponse([b"gone"], status=404)):
            with self.assertRaises(requests.HTTPError):
                news.fetch(FEED)


class GetFeedTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.clock = 1_000_000.0
        patcher = mock.patch.object(news.time, "time", side_effect=lambda: self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_feed_is_asked_once_while_fresh_then_again(self):
        with mock.patch.object(news, "fetch", return_value=[story("A", 1)]) as fetch:
            self.assertEqual(news.get_feed(FEED), [story("A", 1)])
            self.clock += news.FRESH_SECONDS - 1
            news.get_feed(FEED)
            self.assertEqual(fetch.call_count, 1)
            self.clock += 2
            news.get_feed(FEED)
            self.assertEqual(fetch.call_count, 2)

    def test_a_failing_feed_keeps_its_last_stories_and_waits_to_ask_again(self):
        with mock.patch.object(news, "fetch", return_value=[story("A", 1)]):
            news.get_feed(FEED)
        self.clock += news.FRESH_SECONDS + 1
        with mock.patch.object(news, "fetch", side_effect=news.FeedError("broken")) as fetch, \
                self.assertLogs("birds.services.news", "WARNING"):
            self.assertEqual(news.get_feed(FEED), [story("A", 1)])
            self.clock += news.RETRY_SECONDS - 1
            self.assertEqual(news.get_feed(FEED), [story("A", 1)])
            self.assertEqual(fetch.call_count, 1)
            self.clock += 2
            news.get_feed(FEED)
            self.assertEqual(fetch.call_count, 2)

    def test_a_feed_that_never_worked_has_no_stories(self):
        with mock.patch.object(news, "fetch", side_effect=OSError("down")), self.assertLogs("birds.services.news"):
            self.assertEqual(news.get_feed(FEED), [])

    def test_while_one_worker_asks_the_others_use_whats_kept(self):
        cache.add("news:test:asking", True, timeout=60)
        with mock.patch.object(news, "fetch") as fetch:
            self.assertEqual(news.get_feed(FEED), [])
        fetch.assert_not_called()


class GetHeadlinesTests(SimpleTestCase):
    FEEDS = (news.Feed("a", "Site A", "https://a.example/feed"),
             news.Feed("photo", "Site B", "https://b.example/photo/feed", topic="photography", max_age_days=365),
             news.Feed("b", "Site B", "https://b.example/feed"))

    def headlines(self, answers):
        def get_feed(feed):
            answer = answers[feed.slug]
            if isinstance(answer, Exception):
                raise answer
            return answer
        with mock.patch.object(news, "FEEDS", self.FEEDS), mock.patch.object(news, "get_feed", side_effect=get_feed):
            return news.get_headlines(now=NOW)

    def test_every_site_newest_first_and_one_failing_site_leaves_the_rest(self):
        found = self.headlines({"a": [story("A1", 3, source="Site A"), story("A2", 1, source="Site A")],
                                "photo": RuntimeError("down"),
                                "b": [story("B1", 2, source="Site B")]})
        self.assertEqual([h["title"] for h in found], ["A2", "B1", "A1"])

    def test_a_story_in_two_feeds_appears_once_as_the_first_feed_has_it(self):
        link = "https://b.example/photo-tips"
        found = self.headlines({"a": [], "photo": [story("Tips", 5, link, "Site B", "photography")],
                                "b": [story("Tips", 5, link, "Site B")]})
        self.assertEqual([(h["title"], h["topic"]) for h in found], [("Tips", "photography")])

    def test_old_stories_are_left_out_by_each_feeds_own_limit(self):
        found = self.headlines({"a": [story("Fresh", 59), story("Stale", 61)],
                                "photo": [story("Old tips", 300, topic="photography")], "b": []})
        self.assertEqual([h["title"] for h in found], ["Fresh", "Old tips"])

    def test_the_real_feeds_are_web_feeds(self):
        for feed in news.FEEDS:
            self.assertEqual(urlsplit(feed.url).scheme, "https", feed.url)
            self.assertIn(feed.topic, ("news", "photography"))
        self.assertEqual(len({feed.slug for feed in news.FEEDS}), len(news.FEEDS))


class HeadlinesViewTests(TestCase):
    def test_answers_with_the_headlines_for_a_while(self):
        stories = [story(f"S{i}", i % 30) for i in range(80)]
        with mock.patch("birds.views.get_headlines", return_value=stories):
            response = self.client.get(reverse("birds:news_headlines"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"headlines": stories[:60]})
        self.assertIn("max-age=900", response["Cache-Control"])
        self.assertIn("public", response["Cache-Control"])


class FactsFileTests(SimpleTestCase):
    def test_every_fact_has_a_topic_text_and_a_web_source(self):
        facts = learn.facts()
        self.assertGreaterEqual(len(facts), 30)
        for fact in facts:
            self.assertEqual(set(fact), {"topic", "text", "source_title", "source_url"}, fact)
            self.assertIn(fact["topic"], learn.FACT_TOPICS)
            self.assertTrue(10 < len(fact["text"]) <= 280, fact["text"])
            self.assertTrue(fact["source_title"].strip())
            self.assertEqual(urlsplit(fact["source_url"]).scheme, "https", fact["source_url"])
        self.assertEqual(len({f["text"] for f in facts}), len(facts))
        for topic in learn.FACT_TOPICS:
            self.assertGreaterEqual(sum(f["topic"] == topic for f in facts), 8, topic)

    def test_the_file_is_plain_json(self):
        with open(learn.FACTS_PATH, encoding="utf-8") as f:
            self.assertIn("facts", json.load(f))


class NewsAndFactsPageTests(TestCase):
    FACT = {"topic": "birding", "text": "Martha, the last known Passenger Pigeon, died in 1914 </script><b>x</b>.",
            "source_title": "Martha", "source_url": "https://en.wikipedia.org/wiki/Martha_(passenger_pigeon)"}

    def page(self, name):
        with mock.patch.object(learn, "facts", return_value=(self.FACT,)):
            response = self.client.get(reverse(name))
        self.assertEqual(response.status_code, 200)
        return response

    def test_learn_and_home_show_a_fact_with_its_source_and_ask_for_headlines(self):
        for name in ("birds:learn", "birds:home"):
            response = self.page(name)
            html = response.content.decode()
            self.assertContains(response, ">Did you know?</h3>")
            self.assertContains(response, ">In the news</h3>")
            self.assertContains(response, "died in 1914 &lt;/script&gt;&lt;b&gt;x&lt;/b&gt;.")
            self.assertContains(response, '<span class="fact-topic" id="fact-topic">Birding</span>')
            self.assertContains(response, f'href="{self.FACT["source_url"]}" target="_blank" rel="noopener">Martha</a>')
            self.assertContains(response, 'id="facts-data"')
            self.assertNotIn("</script><b>", html)   # json_script escapes it
            self.assertIn(f'fetch("{reverse("birds:news_headlines")}")', html)
            assert_inline_scripts_parse(self, html)

    def test_home_shows_fewer_headlines_and_links_to_learn(self):
        home = self.page("birds:home").content.decode()
        learn_page = self.page("birds:learn").content.decode()
        self.assertIn("var shown = 3;", home)
        self.assertIn("var shown = 5;", learn_page)
        self.assertIn(f'href="{reverse("birds:learn")}#news">More news and facts in Learn</a>', home)

    def test_pages_never_ask_the_feeds_themselves(self):
        with mock.patch("birds.views.get_headlines") as get_headlines:
            self.page("birds:learn")
            self.page("birds:home")
        get_headlines.assert_not_called()
