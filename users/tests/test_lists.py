"""Birds a person has found and wants to see, and how pages mark them."""
import json
from datetime import date, timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from birds.tests.helpers import StubbedSourcesMixin, assert_inline_scripts_parse
from users.models import UserBird
from users.tests.test_accounts import make_user

OWL = "Strix varia"   # Barred Owl, on the US bird list
UPDATE = reverse("users:bird_update", args=[OWL])


def post(client, action, sci=OWL, json_answer=False, **fields):
    headers = {"HTTP_ACCEPT": "application/json"} if json_answer else {}
    return client.post(reverse("users:bird_update", args=[sci]), {"action": action, **fields}, **headers)


class MarkingBirdsTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.client.force_login(self.user)

    def test_found_on_the_visitors_own_day(self):
        post(self.client, "found", found_on="2026-05-01")
        bird = UserBird.objects.get(user=self.user)
        self.assertEqual((bird.scientific_name, bird.common_name), (OWL, "Barred Owl"))
        self.assertEqual(bird.found_on, date(2026, 5, 1))

    def test_photo_id_keeps_an_earlier_find(self):
        post(self.client, "found", found_on="2024-03-02")
        post(self.client, "found", found_on="2026-05-01", keep_earliest="1")   # a later photo of it
        self.assertEqual(UserBird.objects.get().found_on, date(2024, 3, 2))
        post(self.client, "found", found_on="2023-01-05", keep_earliest="1")   # an older one
        self.assertEqual(UserBird.objects.get().found_on, date(2023, 1, 5))
        post(self.client, "found", found_on="2026-05-01")                      # the bird page's own button
        self.assertEqual(UserBird.objects.get().found_on, date(2026, 5, 1))

    def test_many_birds_found_at_once_keep_their_earliest_days(self):
        post(self.client, "found", found_on="2024-03-02")        # Barred Owl, found before
        post(self.client, "found", sci="Dryobates pubescens", found_on="2026-06-10")  # Downy, found later
        post(self.client, "save", sci="Haliaeetus leucocephalus")  # Bald Eagle, saved to see
        birds = [
            {"sci": OWL, "common": "Barred Owl", "found_on": "2026-05-01"},
            {"sci": "Dryobates pubescens", "common": "Downy Woodpecker", "found_on": "2026-05-02"},
            {"sci": "Haliaeetus leucocephalus", "common": "Bald Eagle", "found_on": "2026-05-03"},
            {"sci": "Turdus migratorius", "common": "American Robin", "found_on": "2026-05-04"},
            {"sci": "Turdus migratorius", "common": "American Robin", "found_on": "2026-04-30"},
            {"sci": "<script>", "common": "Not a bird", "found_on": "2026-05-04"},
        ]
        response = self.client.post(reverse("users:birds_found"), data=json.dumps({"birds": birds}),
                                    content_type="application/json")
        self.assertEqual(response.status_code, 200)
        # The robin is new and the eagle, saved to see, is now found: both added
        self.assertEqual(response.json(), {"added": 2, "earlier": 1, "kept": 1, "photographed": 0, "found_on": {
            OWL: "2024-03-02", "Dryobates pubescens": "2026-05-02", "Haliaeetus leucocephalus": "2026-05-03",
            "Turdus migratorius": "2026-04-30"}})
        found = dict(UserBird.objects.filter(user=self.user).values_list("scientific_name", "found_on"))
        self.assertEqual(found, {OWL: date(2024, 3, 2), "Dryobates pubescens": date(2026, 5, 2),
                                 "Haliaeetus leucocephalus": date(2026, 5, 3),
                                 "Turdus migratorius": date(2026, 4, 30)})
        self.assertTrue(UserBird.objects.get(scientific_name="Haliaeetus leucocephalus").saved)

    def test_many_birds_at_once_can_be_photographed_too(self):
        post(self.client, "found", found_on="2024-03-02")                       # Barred Owl, found before
        post(self.client, "photographed", sci="Dryobates pubescens", found_on="2025-01-09")   # Downy, photographed before
        birds = [
            {"sci": OWL, "common": "Barred Owl", "found_on": "2026-05-01", "photographed": True},
            {"sci": "Dryobates pubescens", "common": "Downy Woodpecker", "found_on": "2026-05-02", "photographed": True},
            {"sci": "Turdus migratorius", "common": "American Robin", "found_on": "2026-05-04", "photographed": True},
            {"sci": "Turdus migratorius", "common": "American Robin", "found_on": "2026-05-03"},
            {"sci": "Sialia sialis", "common": "Eastern Bluebird", "found_on": "2026-05-04", "photographed": "yes"},
        ]
        answer = self.client.post(reverse("users:birds_found"), data=json.dumps({"birds": birds}),
                                  content_type="application/json").json()
        self.assertEqual(answer["photographed"], 2)   # the owl and the robin; the Downy already was
        days = {sci: (found_on, photographed_on) for sci, found_on, photographed_on in
                UserBird.objects.values_list("scientific_name", "found_on", "photographed_on")}
        self.assertEqual(days, {
            OWL: (date(2024, 3, 2), date(2026, 5, 1)),
            "Dryobates pubescens": (date(2025, 1, 9), date(2025, 1, 9)),   # its earlier photo stays
            # Found on its earliest photo, photographed on the earliest it's happy with
            "Turdus migratorius": (date(2026, 5, 3), date(2026, 5, 4)),
            "Sialia sialis": (date(2026, 5, 4), None),   # only true counts
        })

    def test_many_birds_at_once_needs_a_list_and_an_account(self):
        url = reverse("users:birds_found")
        self.assertEqual(self.client.post(url, data="{}", content_type="application/json").status_code, 400)
        self.assertEqual(self.client.post(url, data=json.dumps({"birds": []}), content_type="application/json").status_code, 400)
        self.client.logout()
        response = self.client.post(url, data=json.dumps({"birds": [{"sci": OWL}]}), content_type="application/json")
        self.assertEqual(response.status_code, 401)

    def test_a_day_in_the_future_or_no_day_means_today(self):
        post(self.client, "found", found_on=(timezone.localdate() + timedelta(days=30)).isoformat())
        self.assertEqual(UserBird.objects.get().found_on, timezone.localdate())
        post(self.client, "found", found_on="soon")
        self.assertEqual(UserBird.objects.get().found_on, timezone.localdate())

    def test_the_bird_list_names_the_bird_whatever_the_page_sent(self):
        post(self.client, "save", common_name="<b>Hoot</b>")
        self.assertEqual(UserBird.objects.get().common_name, "Barred Owl")

    def test_a_bird_off_the_list_keeps_the_name_its_page_showed(self):
        post(self.client, "found", sci="Anas platyrhynchos x rubripes", common_name="Mallard x  Black Duck")
        self.assertEqual(UserBird.objects.get().common_name, "Mallard x Black Duck")

    def test_a_name_that_isnt_a_bird_is_refused(self):
        self.assertEqual(post(self.client, "found", sci="<script>").status_code, 404)
        self.assertFalse(UserBird.objects.exists())

    def test_saved_and_found_are_separate_and_a_bird_on_neither_is_dropped(self):
        post(self.client, "save")
        post(self.client, "found")
        bird = UserBird.objects.get()
        self.assertTrue(bird.saved and bird.found)
        post(self.client, "not-found")
        self.assertTrue(UserBird.objects.get().saved)
        post(self.client, "unsave")
        self.assertFalse(UserBird.objects.exists())

    def test_forms_come_back_to_their_page(self):
        response = post(self.client, "found", next="/species/Strix%20varia/?lat=1&lon=2")
        self.assertRedirects(response, "/species/Strix%20varia/?lat=1&lon=2", fetch_redirect_response=False)

    def test_never_back_to_another_site(self):
        response = post(self.client, "found", next="https://example.org/")
        self.assertRedirects(response, reverse("birds:species_detail", args=[OWL]), fetch_redirect_response=False)

    def test_fetch_gets_the_new_state_and_the_buttons_redrawn(self):
        response = post(self.client, "found", json_answer=True, found_on="2026-05-01")
        answer = response.json()
        self.assertEqual(answer["found"], True)
        self.assertEqual(answer["found_on_text"], "May 1, 2026")
        self.assertIn('id="bird-lists"', answer["html"])
        self.assertIn("Found on May 1, 2026", answer["html"])
        self.assertIn("csrfmiddlewaretoken", answer["html"])
        self.assertIn("no-store", response["Cache-Control"])

    def test_taking_a_bird_off_gives_back_its_day_so_it_can_go_back_on(self):
        post(self.client, "found", found_on="2024-03-02")
        answer = post(self.client, "not-found", json_answer=True).json()
        self.assertEqual((answer["found"], answer["was_found_on"]), (False, "2024-03-02"))
        post(self.client, "found", found_on=answer["was_found_on"])
        self.assertEqual(UserBird.objects.get().found_on, date(2024, 3, 2))
        self.assertNotIn("was_found_on", post(self.client, "save", json_answer=True).json())

    def test_photographed_means_found_by_then_too(self):
        post(self.client, "photographed", photographed_on="2026-05-01")
        bird = UserBird.objects.get()
        self.assertEqual((bird.found_on, bird.photographed_on), (date(2026, 5, 1), date(2026, 5, 1)))
        # Found earlier: that day stays. Found later than the photo: it moves back to it.
        post(self.client, "not-found")
        post(self.client, "found", found_on="2024-03-02")
        post(self.client, "photographed", photographed_on="2026-05-01")
        self.assertEqual(UserBird.objects.get().found_on, date(2024, 3, 2))
        post(self.client, "not-found")
        post(self.client, "found", found_on="2026-06-01")
        post(self.client, "photographed", photographed_on="2026-05-01")
        self.assertEqual(UserBird.objects.get().found_on, date(2026, 5, 1))

    def test_photo_id_keeps_an_earlier_photo(self):
        post(self.client, "photographed", photographed_on="2024-03-02")
        post(self.client, "photographed", photographed_on="2026-05-01", keep_earliest="1")
        self.assertEqual(UserBird.objects.get().photographed_on, date(2024, 3, 2))
        post(self.client, "photographed", photographed_on="2026-05-01")   # the bird page's own button
        self.assertEqual(UserBird.objects.get().photographed_on, date(2026, 5, 1))

    def test_a_day_for_photographed_can_come_as_found_on(self):
        # Photo ID's buttons send one day for both
        post(self.client, "photographed", found_on="2026-05-01")
        self.assertEqual(UserBird.objects.get().photographed_on, date(2026, 5, 1))

    def test_off_the_found_list_is_off_the_photographed_one_but_not_the_other_way(self):
        post(self.client, "photographed", photographed_on="2026-05-01")
        answer = post(self.client, "not-photographed", json_answer=True).json()
        self.assertEqual((answer["found"], answer["photographed"], answer["was_photographed_on"]), (True, False, "2026-05-01"))
        self.assertNotIn("was_found_on", answer)
        post(self.client, "photographed", photographed_on="2026-05-02")
        answer = post(self.client, "not-found", json_answer=True).json()
        self.assertEqual((answer["found"], answer["photographed"]), (False, False))
        self.assertEqual((answer["was_found_on"], answer["was_photographed_on"]), ("2026-05-01", "2026-05-02"))
        self.assertFalse(UserBird.objects.exists())

    def test_a_photographed_bird_says_when_on_its_buttons(self):
        answer = post(self.client, "photographed", json_answer=True, photographed_on="2026-05-01").json()
        self.assertEqual((answer["photographed"], answer["photographed_on_text"]), (True, "May 1, 2026"))
        self.assertIn("Photographed on May 1, 2026", answer["html"])
        self.assertIn("Found on May 1, 2026", answer["html"])
        self.assertIn('value="not-photographed" class="list-btn is-photographed" aria-pressed="true"', answer["html"])

    def test_unknown_actions_and_gets_are_refused(self):
        self.assertEqual(post(self.client, "eat").status_code, 400)
        self.assertEqual(self.client.get(UPDATE).status_code, 405)

    def test_another_persons_lists_are_their_own(self):
        post(self.client, "found")
        other = make_user("bo@example.com")
        self.client.force_login(other)
        self.assertEqual(self.client.get(reverse("users:my_birds")).json()["found"], [])


class SignedOutMarkingTests(TestCase):
    def test_a_form_goes_to_sign_in_and_back(self):
        response = post(self.client, "found", next="/species/Strix%20varia/")
        self.assertRedirects(response, "/accounts/login/?next=%2Fspecies%2FStrix%2520varia%2F",
                             fetch_redirect_response=False)
        self.assertFalse(UserBird.objects.exists())

    def test_fetch_is_told_to_sign_in(self):
        self.assertEqual(post(self.client, "found", json_answer=True).status_code, 401)

    def test_my_birds_is_empty_and_never_cached_for_others(self):
        response = self.client.get(reverse("users:my_birds"))
        self.assertEqual(response.json(), {"signed_in": False, "found": [], "saved": [], "photographed": []})
        self.assertIn("private", response["Cache-Control"])


class MyBirdsTests(TestCase):
    def test_found_still_to_see_and_photographed_by_scientific_name(self):
        user = make_user()
        UserBird.objects.create(user=user, scientific_name="Strix varia", common_name="Barred Owl",
                                found_on="2026-05-01", saved=True)
        UserBird.objects.create(user=user, scientific_name="Bubo scandiacus", common_name="Snowy Owl", saved=True)
        UserBird.objects.create(user=user, scientific_name="Bubo virginianus", common_name="Great Horned Owl",
                                found_on="2026-05-01", photographed_on="2026-05-02")
        self.client.force_login(user)
        answer = self.client.get(reverse("users:my_birds")).json()
        # A bird found is no longer one to see
        self.assertEqual(answer, {"signed_in": True, "found": ["Bubo virginianus", "Strix varia"],
                                  "saved": ["Bubo scandiacus"], "photographed": ["Bubo virginianus"]})


class BirdPageTests(StubbedSourcesMixin, TestCase):
    taxon_profile = {"common_name": "Barred Owl", "photo_url": "", "taxon_id": 1, "wikipedia_url": ""}
    url = reverse("birds:species_detail", args=[OWL])

    def test_signed_out_the_buttons_lead_to_sign_in_and_back(self):
        response = self.client.get(self.url)
        self.assertEqual(self.url, "/species/Strix%20varia/")
        self.assertContains(response, 'class="list-btn" href="/accounts/login/?next=/species/Strix%2520varia/"',
                            count=3)
        self.assertContains(response, "Sign in to keep lists")
        self.assertNotContains(response, UPDATE)

    def test_signed_in_the_buttons_are_a_form(self):
        self.client.force_login(make_user())
        response = self.client.get(self.url)
        self.assertContains(response, f'action="{UPDATE}"')
        self.assertContains(response, 'value="found"')
        self.assertContains(response, 'aria-pressed="false"')
        assert_inline_scripts_parse(self, response.content.decode())

    def test_the_script_reads_the_forms_address_from_its_attribute(self):
        # The buttons are named "action", so form.action is the buttons, not the address
        self.client.force_login(make_user())
        html = self.client.get(self.url).content.decode()
        self.assertIn('name="action"', html)
        self.assertNotIn("form.action", html)

    def test_a_found_bird_says_when(self):
        user = make_user()
        UserBird.objects.create(user=user, scientific_name=OWL, common_name="Barred Owl", found_on="2026-05-01")
        self.client.force_login(user)
        response = self.client.get(self.url)
        self.assertContains(response, "Found on May 1, 2026")
        # The same button takes it off again
        self.assertContains(response, 'value="not-found" class="list-btn is-found" aria-pressed="true"')
        self.assertNotContains(response, "Undo")
        self.assertNotContains(response, "Want to see</button>")
        self.assertContains(response, 'value="photographed" class="list-btn" aria-pressed="false"')


class BirdsPageMarksTests(StubbedSourcesMixin, TestCase):
    national_shares = {"Barred Owl": 0.012, "Snowy Owl": 0.001, "Great Horned Owl": 0.013}

    def test_found_birds_carry_a_check_and_birds_to_see_say_so(self):
        user = make_user()
        UserBird.objects.create(user=user, scientific_name="Strix varia", common_name="Barred Owl", found_on="2026-05-01")
        UserBird.objects.create(user=user, scientific_name="Bubo scandiacus", common_name="Snowy Owl", saved=True)
        self.client.force_login(user)
        html = self.client.get(reverse("birds:bird_index") + "?q=owl").content.decode()
        barred = html[html.index(">Barred Owl<"):][:600]
        self.assertIn("tag-found", barred)
        snowy = html[html.index(">Snowy Owl<"):][:600]
        self.assertIn("Want to see", snowy)
        self.assertEqual(html.count('class="bird-row is-found"'), 1)

    def test_photographed_birds_say_so_instead(self):
        user = make_user()
        UserBird.objects.create(user=user, scientific_name="Strix varia", common_name="Barred Owl",
                                found_on="2026-05-01", photographed_on="2026-05-01")
        self.client.force_login(user)
        html = self.client.get(reverse("birds:bird_index") + "?q=owl").content.decode()
        barred = html[html.index(">Barred Owl<"):][:600]
        self.assertIn("tag-photographed", barred)
        self.assertNotIn("tag-found", barred)

    def test_signed_out_rows_are_unmarked(self):
        html = self.client.get(reverse("birds:bird_index") + "?q=owl").content.decode()
        self.assertNotIn("tag-found", html)


class ResultsPageTests(StubbedSourcesMixin, TestCase):
    url = reverse("birds:results") + "?lat=38.93&lon=-74.92&display_name=Cape+May&radius=5&target_date=2026-12-10"

    def test_signed_in_the_cards_ask_for_the_persons_lists(self):
        self.client.force_login(make_user())
        response = self.client.get(self.url)
        self.assertContains(response, "var SIGNED_IN = true;")
        self.assertContains(response, f'fetch("{reverse("users:my_birds")}"')
        self.assertContains(response, 'id="hide-found"')
        self.assertContains(response, 'id="hide-photographed"')
        assert_inline_scripts_parse(self, response.content.decode())

    def test_signed_out_nothing_is_asked_and_the_cards_lead_to_sign_in(self):
        html = self.client.get(self.url).content.decode()
        self.assertIn("var SIGNED_IN = false;", html)
        self.assertIn(f'var SIGN_IN_URL = "{reverse("account_login")}?next=/results/%3Flat%3D38.93%26', html)
        assert_inline_scripts_parse(self, html)

    def test_a_cards_buttons_save_what_its_script_sends(self):
        # What a card posts for Mark as found and Want to see, pressed on and off, and the state it reads back
        self.client.force_login(make_user())
        html = self.client.get(self.url).content.decode()
        self.assertIn(f'fetch("{reverse("users:bird_update", args=["SCI"])}".replace("SCI", encodeURIComponent(sci))', html)
        self.assertIn('<meta name="csrf-token"', html)
        for action, found, saved, photographed in (
                ("save", False, True, False), ("found", True, True, False), ("photographed", True, True, True),
                ("not-photographed", True, True, False), ("photographed", True, True, True),
                ("not-found", False, True, False), ("unsave", False, False, False)):
            with self.subTest(action):
                state = self.client.post(
                    reverse("users:bird_update", args=["Pandion haliaetus"]),
                    {"action": action, "common_name": "Osprey", "found_on": "2026-12-10",
                     "photographed_on": "2026-12-10", "keep_earliest": "1"},
                    headers={"accept": "application/json"}).json()
                self.assertEqual((state["found"], state["saved"], state["photographed"]), (found, saved, photographed))

    def test_the_bird_list_itself_holds_nothing_personal(self):
        # It's the same for everyone at a place, so it may be cached for everyone
        self.client.force_login(make_user())
        answer = self.client.get(reverse("birds:birds_data") + "?lat=38.93&lon=-74.92&radius=5").content
        self.assertNotIn(b'"found"', answer)
        self.assertNotIn(b'"saved"', answer)
        json.loads(answer)
