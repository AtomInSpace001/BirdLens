"""Habitat, behavior, diet and voice passages from a bird's Wikipedia article."""
from unittest import mock

import requests
from django.test import SimpleTestCase

from birds.services import wiki_sections
from birds.services.wiki_sections import MAX_CHARS, get_wiki_sections, split_sections

LONG = "It is found in open woodland and along brushy edges across much of the continent."

ARTICLE = f"""The test bird is a small songbird.

== Taxonomy ==
Named in 1758.

== Distribution and habitat ==
{LONG} In winter it moves to fields and gardens.

== Behaviour and ecology ==

=== Breeding ===
Short note.
It nests on the ground under a tuft of grass, laying three to five eggs in a cup of fine stems.

=== Diet ===
It feeds mostly on seeds in winter and on insects in summer, scratching through leaf litter.

=== Vocalisations ===
The song is a dry, even trill, often given from the top of a small tree in spring.
"""


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


def page(extract=ARTICLE, title="Test bird", **extra):
    return FakeResponse({"query": {"pages": [{
        "title": title, "fullurl": f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}",
        "extract": extract, **extra,
    }]}})


class WikiSectionsTests(SimpleTestCase):
    def setUp(self):
        wiki_sections._lookups.clear()
        self.addCleanup(wiki_sections._lookups.clear)

    def sections(self, *responses, common="Test bird", sci="Testus birdus"):
        with mock.patch.object(wiki_sections.requests, "get", side_effect=list(responses)) as get:
            result = get_wiki_sections(common, sci)
        self.titles = [call.kwargs["params"]["titles"] for call in get.call_args_list]
        return result

    def test_each_topic_gets_the_first_paragraph_of_its_section(self):
        result = self.sections(page())
        self.assertEqual(result["title"], "Test bird")
        self.assertEqual(result["url"], "https://en.wikipedia.org/wiki/Test_bird")
        self.assertEqual(result["habitat"], f"{LONG} In winter it moves to fields and gardens.")
        self.assertTrue(result["diet"].startswith("It feeds mostly on seeds"))
        self.assertTrue(result["voice"].startswith("The song is a dry, even trill"))

    def test_behavior_skips_short_lines_and_the_diet_and_voice_subsections(self):
        result = self.sections(page())
        self.assertTrue(result["behavior"].startswith("It nests on the ground"), result["behavior"])

    def test_a_heading_naming_habitat_beats_distribution_alone(self):
        text = f"== Distribution ==\nFound from Alaska to Mexico in a broad band of breeding range, wintering further south.\n\n== Habitat ==\n{LONG}\n"
        self.assertEqual(self.sections(page(text))["habitat"], LONG)

    def test_long_passages_end_at_a_whole_sentence(self):
        sentence = "This bird hops along the ground near St. Louis and rarely flies far from cover. "
        result = self.sections(page(f"== Behavior ==\n{sentence * 20}\n"))
        self.assertLessEqual(len(result["behavior"]), MAX_CHARS)
        self.assertTrue(result["behavior"].endswith("cover."))
        self.assertTrue(result["behavior"].startswith(sentence.strip()))

    def test_one_long_sentence_is_kept_whole(self):
        sentence = "It " + "walks and " * 80 + "stops."
        self.assertEqual(self.sections(page(f"== Behavior ==\n{sentence}\n"))["behavior"], sentence)

    def test_falls_back_to_the_scientific_name(self):
        missing = FakeResponse({"query": {"pages": [{"title": "Test bird", "missing": True}]}})
        result = self.sections(missing, page(title="Testus birdus"))
        self.assertEqual(result["title"], "Testus birdus")
        self.assertEqual(self.titles, ["Test bird", "Testus birdus"])

    def test_disambiguation_pages_are_skipped(self):
        ambiguous = page(pageprops={"disambiguation": ""})
        self.assertEqual(self.sections(ambiguous, page(title="Testus birdus"))["title"], "Testus birdus")

    def test_an_article_without_these_sections_gives_nothing(self):
        self.assertIsNone(self.sections(page("== Taxonomy ==\n" + LONG), page("")))

    def test_no_article_gives_nothing(self):
        empty = FakeResponse({"query": {"pages": []}})
        self.assertIsNone(self.sections(empty, empty))

    def test_failures_give_nothing(self):
        with self.assertLogs("core.lookups", "WARNING"):
            self.assertIsNone(self.sections(requests.ConnectionError("down")))


class SplitSectionsTests(SimpleTestCase):
    def test_headings_levels_and_bodies(self):
        sections = split_sections(ARTICLE)
        self.assertEqual([(s["level"], s["heading"]) for s in sections], [
            (2, "Taxonomy"), (2, "Distribution and habitat"), (2, "Behaviour and ecology"),
            (3, "Breeding"), (3, "Diet"), (3, "Vocalisations"),
        ])
        self.assertEqual(sections[2]["body"], "")
        self.assertEqual(sections[1]["words"], {"distribution", "and", "habitat"})
