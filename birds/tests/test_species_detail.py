"""Species detail: one bird's scores, links and recent sightings near the search."""
from datetime import date, timedelta
from urllib.parse import parse_qs, urlsplit

from django.test import TestCase
from django.urls import reverse

from .helpers import StubbedSourcesMixin, assert_inline_scripts_parse, ebird_record, inat_result

SEARCH = {
    "lat": "38.935",
    "lon": "-74.906",
    "display_name": "Cape May, New Jersey",
    "radius": "10",
    "target_date": date.today().isoformat(),
}
HAWK = ("Accipiter cooperii", "Cooper's Hawk")
SWAN = ("Cygnus olor", "Mute Swan")
BUNTING = ("Passerina ciris", "Painted Bunting")
CROW = "Corvus brachyrhynchos"


def species_url(sci):
    return reverse("birds:species_detail", args=[sci])


class SpeciesDetailTests(StubbedSourcesMixin, TestCase):
    ebird_records = [
        ebird_record(*HAWK, days_ago=1, loc="Higbee Beach WMA", how_many=2),
        ebird_record(*HAWK, days_ago=4, loc="Cape May Point State Park", how_many=None),
        ebird_record(*SWAN, days_ago=0, loc="Lily Lake"),
        ebird_record(*BUNTING, days_ago=2, loc="The Beanery"),
    ]
    inat_all = [
        inat_result(*HAWK, count=90, taxon_id=5108),
        inat_result(*SWAN, count=200, taxon_id=6921),
        inat_result("Corvus brachyrhynchos", "American Crow", count=20, taxon_id=8021),
    ]
    inat_season = [inat_result(*HAWK, count=30, taxon_id=5108)]

    def get(self, sci=HAWK[0], **params):
        response = self.client.get(species_url(sci), {**SEARCH, **params})
        self.assertEqual(response.status_code, 200)
        return response

    def test_shows_names_and_photo(self):
        response = self.get()
        self.assertTemplateUsed(response, "species_detail.html")
        self.assertContains(response, '<h1 class="display">Cooper&#x27;s Hawk</h1>', html=False)
        self.assertContains(response, '<p class="sci">Accipiter cooperii</p>')
        self.assertContains(response, "https://static.inaturalist.org/photos/5108/medium.jpg")

    def test_links_to_inaturalist_and_wikipedia(self):
        response = self.get()
        self.assertContains(response, 'href="https://www.inaturalist.org/taxa/5108"')
        self.assertContains(response, 'href="https://en.wikipedia.org/wiki/Accipiter_cooperii"')

    def test_lists_only_this_species_recent_sightings(self):
        sightings = self.get().context["ebird_sightings"]
        self.assertEqual([s["locName"] for s in sightings], ["Higbee Beach WMA", "Cape May Point State Park"])

    def test_sightings_table_shows_a_dash_for_uncounted_birds(self):
        html = self.get().content.decode()
        self.assertIn("Higbee Beach WMA", html)
        self.assertIn('<td class="n">2</td>', html)
        self.assertIn('<td class="n">–</td>', html)

    def test_presence_sentence_reflects_the_data(self):
        self.assertContains(self.get(), "Seen near here recently and in past years.")
        self.assertContains(self.get("Corvus brachyrhynchos"), "Recorded here in past years, but not seen recently.")
        self.assertContains(self.get("Genus unknownus"), "Few records near here.")

    def test_unusual_visitor_gets_a_note(self):
        self.assertContains(self.get(BUNTING[0]), "Unusual here.")
        self.assertNotContains(self.get(), "Unusual here.")

    def test_scores_are_shown(self):
        response = self.get()
        self.assertGreater(response.context["expected_score"], 0)
        self.assertEqual(response.context["confidence"], "High")
        self.assertContains(response, "<dt>Score</dt>")

    def test_back_link_returns_to_the_same_search(self):
        html = self.get().content.decode()
        start = html.index('class="back-link"')
        href = html[html.index('href="', start) + 6:html.index('"', html.index('href="', start) + 6)]
        parts = urlsplit(href.replace("&amp;", "&"))
        self.assertEqual(parts.path, reverse("birds:results"))
        params = parse_qs(parts.query)
        for key, value in SEARCH.items():
            self.assertEqual(params[key], [value])

    def test_search_radius_is_used_for_lookups(self):
        self.get()
        self.assertEqual(self.mocks["fetch_recent_sightings"].call_args.args, (38.935, -74.906, 16))

    def test_without_a_place_it_shows_the_name_and_skips_lookups(self):
        response = self.client.get(species_url(HAWK[0]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Accipiter cooperii")
        self.mocks["fetch_recent_sightings"].assert_not_called()
        self.mocks["fetch_species_counts"].assert_not_called()

    def test_upstream_failures_still_render(self):
        self.mocks["fetch_recent_sightings"].side_effect = OSError("eBird down")
        self.mocks["fetch_species_counts"].side_effect = OSError("iNaturalist down")
        response = self.get()
        self.assertContains(response, "Few records near here.")
        self.assertNotContains(response, "Recent eBird sightings")

    def test_page_scripts_parse_with_quotes_in_the_name(self):
        # "Cooper's Hawk" puts an apostrophe into the inline script
        assert_inline_scripts_parse(self, self.get().content.decode())

    def test_far_off_trip_does_not_claim_recent_or_missing_sightings(self):
        far = (date.today() + timedelta(days=90)).isoformat()
        response = self.get(target_date=far)
        self.assertContains(response, "Recorded near here in past years.")
        self.assertNotContains(response, "not seen recently")
        self.assertNotContains(response, "Unusual here.")
        self.assertFalse(response.context["has_recent"])


class SpeciesPageMatchesListTests(StubbedSourcesMixin, TestCase):
    """A bird's page must show the same score as its tile in the species list."""

    ebird_records = SpeciesDetailTests.ebird_records
    inat_all = SpeciesDetailTests.inat_all
    inat_season = SpeciesDetailTests.inat_season
    has_water = False  # so the waterbird penalty is part of the comparison
    local_rates = {
        "Cooper's Hawk": {"rate": 0.12, "checklists": 340},
        "Snowy Owl": {"rate": 0.004, "checklists": 340},
        "American Crow": {"rate": 0.0, "checklists": 340},
    }
    taxonomy = {"Cooper's Hawk": HAWK[0], "Snowy Owl": "Bubo scandiacus", "American Crow": CROW}

    def page(self, sci):
        response = self.client.get(species_url(sci), SEARCH)
        self.assertEqual(response.status_code, 200)
        return response

    def test_every_species_matches_its_tile(self):
        cards = self.client.get(reverse("birds:birds_data"), SEARCH).json()["cards"]
        self.assertEqual(len(cards), 5)
        for card in cards:
            context = self.page(card["scientific_name"]).context
            for key in ("expected_score", "confidence", "common_name", "habitat_filtered",
                        "has_recent", "has_historical", "rarity_event", "category", "photo_appeal"):
                self.assertEqual(context[key], card[key], f"{key} differs for {card['scientific_name']}")

    def test_local_checklist_share_is_shown(self):
        response = self.page(HAWK[0])
        self.assertContains(response, "<dt>eBird checklists this week</dt><dd>12% of 340 reported it</dd>", html=True)

    def test_tiny_shares_read_as_under_one_percent(self):
        self.assertContains(self.page("Bubo scandiacus"), "under 1% of 340 reported it")

    def test_no_local_reports_reads_as_none(self):
        response = self.page(CROW)
        self.assertEqual(response.context["expected_score"], 0.0)
        self.assertContains(response, "<dt>eBird checklists this week</dt><dd>None of 340 reported it</dd>", html=True)

    def test_bird_known_only_from_local_data_uses_its_common_name(self):
        context = self.page("Bubo scandiacus").context
        self.assertEqual(context["common_name"], "Snowy Owl")
        self.assertTrue(context["has_historical"])

    def test_waterbird_page_explains_the_no_water_penalty(self):
        response = self.page(SWAN[0])
        self.assertTrue(response.context["habitat_filtered"])
        self.assertContains(response, "No water within 10 miles, so this waterbird's score is lowered.")
        self.assertNotContains(self.page(HAWK[0]), "No water within")

    def test_opening_a_bird_from_the_list_reuses_its_lookups(self):
        self.client.get(reverse("birds:birds_data"), SEARCH)
        self.page(HAWK[0])
        self.page(SWAN[0])
        for name in ("fetch_recent_sightings", "fetch_species_counts", "check_water_habitat"):
            self.assertEqual(self.mocks[name].call_count, 1, name)

    def test_a_failed_lookup_is_not_reused(self):
        self.mocks["fetch_species_counts"].side_effect = OSError("iNaturalist down")
        self.page(HAWK[0])
        self.mocks["fetch_species_counts"].side_effect = None
        self.assertEqual(self.page(HAWK[0]).context["taxon_id"], 5108)
        self.assertEqual(self.mocks["fetch_species_counts"].call_count, 2)
