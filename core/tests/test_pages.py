"""The pages about LeBird, its error pages, robots.txt, and who can reach the admin."""
import re
from unittest import mock

from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import Client, RequestFactory, TestCase
from django.urls import resolve, reverse
from django.views.csrf import csrf_failure
from django.views.defaults import server_error

from core.pages import ROBOTS


class AboutPagesTests(TestCase):
    def test_every_page_links_to_them(self):
        page = self.client.get(reverse("birds:home"))
        for name in ("privacy", "terms", "credits"):
            with self.subTest(name):
                self.assertContains(page, f'href="{reverse(name)}"')
                self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_people_making_an_account_see_the_terms_first(self):
        page = self.client.get(reverse("account_signup"))
        self.assertContains(page, f'href="{reverse("terms")}"')
        self.assertContains(page, f'href="{reverse("privacy")}"')
        self.assertContains(page, "13 or older")
        # Above the button, so it's on a phone's screen when they press it
        html = page.content.decode()
        self.assertLess(html.index("By creating an account"), html.rindex("Create account"))

    def test_googles_button_makes_an_account_too(self):
        google = {"google": {"APPS": [{"client_id": "test", "secret": "test", "key": ""}]}}
        for name in ("account_signup", "account_login"):
            with self.subTest(name), self.settings(SOCIALACCOUNT_PROVIDERS=google):
                html = self.client.get(reverse(name)).content.decode()
                self.assertLess(html.index("continuing with Google"), html.index("provider-btn"))
            with self.subTest(name), self.settings(SOCIALACCOUNT_PROVIDERS={"google": {"APPS": []}}):
                self.assertNotContains(self.client.get(reverse(name)), "continuing with Google")

    def test_the_disclaimer_stands_out(self):
        page = self.client.get(reverse("terms"))
        self.assertContains(page, 'class="terms-risk"')
        self.assertContains(page, "<strong>LeBird is provided")

    def test_questions_go_to_the_address_the_site_was_given(self):
        with self.settings(CONTACT_EMAIL="hello@example.com"):
            self.assertContains(self.client.get(reverse("privacy")), 'href="mailto:hello@example.com"')
        with self.settings(CONTACT_EMAIL=""):
            page = self.client.get(reverse("privacy"))
            self.assertNotContains(page, "mailto:")
            self.assertContains(page, "leave out anything private.")


class RobotsTests(TestCase):
    def test_search_engines_stay_off_pages_that_ask_other_services(self):
        response = self.client.get("/robots.txt")
        self.assertEqual(response["Content-Type"], "text/plain")
        rules = [re.compile(re.escape(rule).replace(r"\*", ".*")) for rule in re.findall(r"^Disallow: (.+)$", ROBOTS, re.M)]

        def allowed(path):
            return not any(rule.match(path) for rule in rules)

        bird = reverse("birds:species_detail", args=["Strix varia"])
        for path in (bird, "/", "/birds/", "/learn/light/", "/privacy/", "/map/", "/photo-id/"):
            self.assertTrue(allowed(path), path)
        for path in (f"{bird}?lat=47.7&lon=-122", f"{bird}guide/", f"{bird}photo/", f"{bird}photos/", "/species/compare/Strix varia/Strix occidentalis/", "/results/", "/map/seasonal/",
                     "/accounts/login/", "/admin/", "/locations/geocode/"):
            self.assertFalse(allowed(path), path)


class ErrorPagesTests(TestCase):
    def test_a_missing_page_still_looks_like_lebird(self):
        response = self.client.get("/no-such-page/")
        self.assertContains(response, "That page has flown", status_code=404)
        self.assertContains(response, 'class="wordmark"', status_code=404)

    def test_the_crash_page_needs_nothing_that_could_also_be_broken(self):
        with mock.patch("django.contrib.staticfiles.storage.staticfiles_storage.url", side_effect=ValueError("no files")):
            response = server_error(RequestFactory().get("/"))
        self.assertContains(response, "LeBird couldn't show this page", status_code=500)

    def test_plain_error_pages_leave_saved_trips_alone(self):
        # base.html clears this browser's trips for anyone signed out, which these can't tell
        for template in ("500.html", "403_csrf.html"):
            self.assertNotIn("lebird-trips", render_to_string(template))

    def test_a_form_that_cant_be_checked_says_what_to_do(self):
        response = Client(enforce_csrf_checks=True).post(reverse("account_login"), {"login": "ann@example.com"})
        self.assertContains(response, "reload the page", status_code=403)
        self.assertContains(csrf_failure(RequestFactory().post("/")), "reload the page", status_code=403)


class AdminTests(TestCase):
    def test_the_admin_has_no_sign_in_form_of_its_own(self):
        # Its own form lets anyone guess passwords as fast as they like
        self.assertEqual(resolve("/admin/login/").url_name, "login")
        for path in ("/admin/", "/admin/login/"):
            response = self.client.get(path, follow=True)
            self.assertTrue(response.redirect_chain[-1][0].startswith(reverse("account_login")), path)
        response = self.client.post("/admin/login/", {"username": "ann", "password": "guess"})
        self.assertTrue(response["Location"].startswith(reverse("account_login")))

    def test_an_ordinary_account_cant_open_it(self):
        self.client.force_login(get_user_model().objects.create_user(username="ann", email="ann@example.com"))
        self.assertEqual(self.client.get("/admin/", follow=True).status_code, 403)

    def test_an_admin_made_from_the_command_line_signs_in_with_their_email(self):
        password = "a-long-and-unusual-passphrase-42"
        get_user_model().objects.create_superuser(username="eve", email="eve@example.com", password=password)
        sign_in = self.client.get("/admin/", follow=True).redirect_chain[-1][0]
        response = self.client.post(sign_in, {"login": "eve@example.com", "password": password}, follow=True)
        self.assertContains(response, "Site administration")
