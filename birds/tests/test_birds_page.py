"""The Birds page: search every bird on the US list as you type, or browse
it by group, the most commonly reported first."""
import re
from html import unescape
from urllib.parse import parse_qs, urlsplit

from django.test import TestCase
from django.urls import reverse

from birds.directory import all_birds
from birds.views import BIRDS_SHOWN

from .helpers import StubbedSourcesMixin, assert_inline_scripts_parse

URL = reverse("birds:bird_index")
EVERY_BIRD = f"{len(all_birds()):,}"
# How commonly each bird is reported, by its name in the data
SHARES = {
    "Northern Cardinal": 0.35, "Red-tailed Hawk": 0.12, "Great Horned Owl": 0.013, "Barred Owl": 0.012,
    "Snowy Owl": 0.001, "Sandhill Crane": 0.02, "Crane Hawk": 0.000001, "Willet": 0.018,
}


def rows(response):
    """(name, page link, map link or "") for each row, top to bottom."""
    html = response.content.decode()
    found = []
    for row in re.findall(r'<li class="bird-row">(.*?)</li>', html, re.S):
        name = re.search(r'class="bird-row-name" href="([^"]+)">([^<]+)</a>', row)
        bird_map = re.search(r'<a href="([^"]+)">Migration map</a>', row)
        found.append((unescape(name.group(2)), unescape(name.group(1)), unescape(bird_map.group(1)) if bird_map else ""))
    return found


def status(response):
    return re.search(r'<p class="bird-status" id="bird-status">(.*?)</p>', response.content.decode(), re.S).group(1)


def chips(response):
    return re.findall(r'<a class="chip" href="[^"]*" data-group="([a-z]*)"', response.content.decode())


class BirdsPageTests(StubbedSourcesMixin, TestCase):
    national_shares = SHARES

    def test_lists_the_most_reported_birds_first(self):
        response = self.client.get(URL)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'<a href="{URL}" aria-current="page">Birds</a>', html=True)
        found = rows(response)
        self.assertEqual(len(found), BIRDS_SHOWN)
        self.assertEqual([name for name, _, _ in found[:3]], ["Northern Cardinal", "Red-tailed Hawk", "Sandhill Crane"])
        self.assertEqual(status(response), f"{EVERY_BIRD} birds, the most reported first.")
        self.assertContains(response, f"Show all {EVERY_BIRD}")
        assert_inline_scripts_parse(self, response.content.decode())

    def test_each_row_links_the_birds_page_and_its_migration_map(self):
        name, page, bird_map = rows(self.client.get(URL))[1]
        self.assertEqual(name, "Red-tailed Hawk")
        self.assertEqual(page, reverse("birds:species_detail", args=["Buteo jamaicensis"]))
        self.assertEqual(bird_map, reverse("birds:species_migration", args=["Buteo jamaicensis"]))
        self.assertContains(self.client.get(URL), "On 12% of checklists")

    def test_rows_with_a_map_link_when_to_see_the_bird(self):
        page = reverse("birds:species_detail", args=["Buteo jamaicensis"])
        self.assertContains(self.client.get(URL), f'<a href="{page}#best">When to see it</a>')

    def test_every_row_links_to_ebird(self):
        html = self.client.get(URL, {"q": "crane hawk"}).content.decode()
        link = reverse("birds:species_ebird", args=["Geranospiza caerulescens"])
        self.assertIn(f'<a href="{link}" target="_blank" rel="noopener">eBird', html)

    def test_a_stray_has_no_migration_map(self):
        response = self.client.get(URL, {"q": "crane hawk"})
        found = {name: bird_map for name, _, bird_map in rows(response)}
        self.assertEqual(found["Crane Hawk"], "")
        self.assertNotContains(response, "When to see it")

    def test_a_search_lists_its_matches_and_only_the_groups_they_are_in(self):
        response = self.client.get(URL, {"q": "owl"})
        found = [name for name, _, _ in rows(response)]
        self.assertEqual(found[:3], ["Great Horned Owl", "Barred Owl", "Snowy Owl"])
        self.assertEqual(status(response), f"{len(found)} birds match “owl”.")
        self.assertEqual(chips(response), ["", "raptor"])
        self.assertContains(response, 'value="owl"')

    def test_one_match_reads_in_the_singular(self):
        self.assertEqual(status(self.client.get(URL, {"q": "bald eagle"})), "1 bird matches “bald eagle”.")

    def test_a_group_shows_only_its_birds(self):
        response = self.client.get(URL, {"group": "raptor"})
        found = [name for name, _, _ in rows(response)]
        self.assertEqual(found[:2], ["Red-tailed Hawk", "Great Horned Owl"])
        self.assertTrue(status(response).endswith(" raptors, the most reported first."), status(response))
        self.assertContains(response, 'data-group="raptor" aria-current="true"')

    def test_show_all_then_fewer(self):
        response = self.client.get(URL, {"group": "raptor", "all": "1"})
        total = int(status(response).split()[0])
        self.assertGreater(total, BIRDS_SHOWN)
        self.assertEqual(len(rows(response)), total)
        fewer = re.search(r'<a class="btn btn-quiet bird-more" href="([^"]+)" data-more="fewer">Show fewer</a>',
                          response.content.decode())
        self.assertEqual(parse_qs(urlsplit(fewer.group(1).replace("&amp;", "&")).query), {"group": ["raptor"]})

    def test_a_search_in_a_group_without_matches_offers_the_rest(self):
        response = self.client.get(URL, {"q": "northern cardinal", "group": "raptor"})
        self.assertEqual(rows(response), [])
        self.assertIn("None of the raptors match “northern cardinal”.", status(response))
        self.assertIn(f'<a href="{URL}?q=northern+cardinal">See all 1 bird that do</a>', status(response))

    def test_a_misspelling_shows_the_closest_spelling(self):
        response = self.client.get(URL, {"q": "cardnal"})
        self.assertIn("No birds match “cardnal”. Showing", status(response))
        self.assertIn("that match “cardinal”.", status(response))
        self.assertEqual(rows(response)[0][0], "Northern Cardinal")

    def test_nothing_found_says_what_to_try(self):
        response = self.client.get(URL, {"q": "zzzz"})
        self.assertEqual(rows(response), [])
        self.assertIn("Try part of a name", status(response))
        self.assertNotContains(response, "Show all")

    def test_older_names_are_shown(self):
        response = self.client.get(URL, {"q": "willet"})
        self.assertEqual(rows(response)[0][0], "Saltmarsh Willet")
        self.assertContains(response, "Sandpipers and Allies. Formerly Willet")

    def test_the_search_is_escaped(self):
        response = self.client.get(URL, {"q": "<b>owl"})
        self.assertNotContains(response, "<b>owl")
        self.assertContains(response, "&lt;b&gt;owl")

    def test_odd_input_is_ignored(self):
        response = self.client.get(URL, {"group": "dragons", "all": "yes", "q": "a" * 500})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get(URL, {"group": "dragons"}).context["group"], "")

    def test_typing_gets_just_the_results(self):
        response = self.client.get(URL, {"q": "owl", "partial": "1"})
        html = response.content.decode()
        self.assertNotIn("<html", html)
        self.assertIn('id="bird-status"', html)
        self.assertEqual(rows(response)[0][0], "Great Horned Owl")


class BirdsPageWithoutDataTests(StubbedSourcesMixin, TestCase):
    """Without the local eBird data there are no shares: the list runs A to Z."""

    def test_birds_run_a_to_z_without_shares_or_maps(self):
        response = self.client.get(URL)
        found = rows(response)
        self.assertEqual([name for name, _, _ in found], sorted(b.common_name for b in all_birds())[:BIRDS_SHOWN])
        self.assertEqual(status(response), f"{EVERY_BIRD} birds, A to Z.")
        self.assertNotContains(response, "of checklists")
        self.assertNotContains(response, "Not in the lower-48 data")
        self.assertTrue(all(bird_map == "" for _, _, bird_map in found))


class PhotogenicFilterTests(StubbedSourcesMixin, TestCase):
    """"Photogenic birds only": the birds on the list a search's Photogenic tag uses."""
    national_shares = SHARES

    def get(self, **params):
        return self.client.get(URL, {**params, "photogenic": "1"})

    def test_keeps_only_photogenic_birds_most_reported_first(self):
        response = self.get()
        names = [name for name, _, _ in rows(response)]
        self.assertEqual(names[:4], ["Sandhill Crane", "Great Horned Owl", "Barred Owl", "Snowy Owl"])
        self.assertNotIn("Northern Cardinal", names)
        self.assertRegex(status(response), r"^[0-9]+ photogenic birds, the most reported first\.$")
        self.assertContains(response, 'id="bird-photogenic" name="photogenic" value="1" checked')
        assert_inline_scripts_parse(self, response.content.decode())

    def test_off_by_default(self):
        response = self.client.get(URL)
        self.assertContains(response, 'id="bird-photogenic" name="photogenic" value="1">')
        self.assertIn("Northern Cardinal", [name for name, _, _ in rows(response)])

    def test_works_with_a_search_and_a_group(self):
        response = self.get(q="owl", group="raptor")
        self.assertEqual([name for name, _, _ in rows(response)][:3], ["Great Horned Owl", "Barred Owl", "Snowy Owl"])
        self.assertRegex(status(response), r"^[0-9]+ photogenic raptors match “owl”\.$")
        # The group links keep the filter, and only groups with photogenic birds are offered
        link = re.search(r'<a class="chip" href="([^"]+)" data-group="raptor"', response.content.decode())
        self.assertEqual(parse_qs(urlsplit(unescape(link.group(1))).query),
                         {"q": ["owl"], "group": ["raptor"], "photogenic": ["1"]})
        self.assertNotIn("shorebird", chips(response))

    def test_a_search_with_no_photogenic_birds_links_to_every_match(self):
        response = self.get(q="gull")
        self.assertEqual(rows(response), [])
        self.assertIn("No photogenic birds match “gull”.", status(response))
        link = re.search(r'<a href="([^"]+)">See the ([0-9]+ birds?) that do</a>', status(response))
        self.assertEqual(parse_qs(urlsplit(unescape(link.group(1))).query), {"q": ["gull"]})

    def test_a_group_with_no_photogenic_birds_says_so(self):
        response = self.get(group="shorebird")
        self.assertEqual(rows(response), [])
        self.assertIn("None of the", status(response))
        self.assertIn("See every photogenic bird", status(response))

    def test_show_all_keeps_the_filter(self):
        response = self.get()
        more = re.search(r'class="btn btn-quiet bird-more" href="([^"]+)"', response.content.decode())
        if more:
            self.assertIn("photogenic=1", unescape(more.group(1)))
