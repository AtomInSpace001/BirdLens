"""Signing up, signing in and out, and the account itself."""
import contextlib
import io
import re
import time
from smtplib import SMTPRecipientsRefused
from unittest import mock

from allauth.account.models import EmailAddress
from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.core.mail.backends.base import BaseEmailBackend
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from birds.tests.helpers import assert_inline_scripts_parse
from users.checks import CONSOLE_EMAIL
from users.models import PlaceSearch, Shoot, Trip, User, UserBird

PASSWORD = "a-long-and-unusual-passphrase-42"
GOOGLE = {
    "google": {
        "SCOPE": ["profile", "email"],
        "APPS": [{"client_id": "test-client.apps.googleusercontent.com", "secret": "test-secret", "key": ""}],
    }
}


def make_user(email="ann@example.com", password=PASSWORD, **extra):
    user = User.objects.create_user(username=email.split("@")[0], email=email, password=password, **extra)
    EmailAddress.objects.create(user=user, email=email, primary=True, verified=True)
    return user


def fresh_counts(test):
    """allauth counts who asks for what in the cache, which tests share."""
    cache.clear()
    test.addCleanup(cache.clear)


def sign_in(client, email="ann@example.com", password=PASSWORD):
    """Signs in through allauth's own page, as a person would; that also
    counts as having just confirmed who they are."""
    return client.post(reverse("account_login"), {"login": email, "password": password})


class SignUpTests(TestCase):
    def test_signing_up_with_email_signs_in_and_opens_the_account(self):
        response = self.client.post(reverse("account_signup"), {
            "email": "new@example.com", "password1": PASSWORD, "password2": PASSWORD,
        })
        self.assertRedirects(response, reverse("users:account"), fetch_redirect_response=False)
        user = User.objects.get(email="new@example.com")
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)
        # A username is made for the admin site; people never see or type it
        self.assertTrue(user.username)

    def test_signing_up_sends_a_confirmation_that_nothing_waits_on(self):
        self.client.post(reverse("account_signup"), {
            "email": "new@example.com", "password1": PASSWORD, "password2": PASSWORD,
        })
        self.assertEqual(len(mail.outbox), 1)
        self.assertTrue(mail.outbox[0].subject.startswith("LeBird: "))
        self.assertEqual(mail.outbox[0].to, ["new@example.com"])
        self.assertIn("Hello from LeBird!", mail.outbox[0].body)
        self.assertEqual(self.client.get(reverse("users:account")).status_code, 200)

    def test_one_account_per_email_whatever_its_capitals(self):
        make_user("ann@example.com")
        response = self.client.post(reverse("account_signup"), {
            "email": "Ann@Example.com", "password1": PASSWORD, "password2": PASSWORD,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(User.objects.count(), 1)

    def test_the_database_refuses_a_second_account_for_an_email(self):
        make_user("ann@example.com")
        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.create_user(username="ann2", email="ANN@example.com", password=PASSWORD)

    def test_accounts_without_an_email_can_coexist(self):
        # An admin made from the command line may have none
        User.objects.create_user(username="one", password=PASSWORD)
        User.objects.create_user(username="two", password=PASSWORD)
        self.assertEqual(User.objects.filter(email="").count(), 2)

    def test_a_weak_password_is_refused_with_the_reason(self):
        response = self.client.post(reverse("account_signup"), {
            "email": "new@example.com", "password1": "password", "password2": "password",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "too common")
        self.assertFalse(User.objects.exists())


class SignInTests(TestCase):
    def setUp(self):
        self.user = make_user()

    def test_signing_in_with_email_returns_to_the_page_you_were_on(self):
        response = self.client.post(reverse("account_login") + "?next=/birds/", {
            "login": "ann@example.com", "password": PASSWORD, "next": "/birds/",
        })
        self.assertRedirects(response, "/birds/", fetch_redirect_response=False)

    def test_signing_in_says_who_you_are(self):
        response = sign_in(self.client)
        page = self.client.get(response["Location"])
        self.assertContains(page, "Signed in as ann@example.com.")

    def test_a_wrong_password_is_refused(self):
        response = sign_in(self.client, password="not-it")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="auth-alert"')
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_the_admin_still_signs_in_by_username(self):
        self.assertTrue(self.client.login(username="ann", password=PASSWORD))

    def test_signing_out_is_a_post_and_returns_home(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("account_logout"))
        self.assertRedirects(response, reverse("birds:home"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_a_password_reset_is_emailed(self):
        response = self.client.post(reverse("account_reset_password"), {"email": "ann@example.com"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("/accounts/password/reset/key/", mail.outbox[0].body)

    def test_one_visitor_cant_use_up_the_days_emails(self):
        fresh_counts(self)
        # A new address every minute, which the limits by the minute let through
        answers, start = [], time.time()
        for n in range(25):
            with mock.patch("time.time", return_value=start + n * 61):
                answers.append(self.client.post(reverse("account_reset_password"), {"email": f"person{n}@example.com"}).status_code)
        self.assertEqual(answers, [302] * 20 + [429] * 5)
        # With every other page that sends one
        a_day = [int(n) for limits in settings.ACCOUNT_RATE_LIMITS.values() for n in re.findall(r"(\d+)/d/ip", limits)]
        self.assertEqual((len(a_day), sum(a_day)), (3, 80))


class RefusingBackend(BaseEmailBackend):
    """An email service whose allowance for the day is used up."""

    def send_messages(self, email_messages):
        raise SMTPRecipientsRefused({email_messages[0].to[0]: (451, b"Daily quota exceeded")})


@override_settings(EMAIL_BACKEND="users.tests.test_accounts.RefusingBackend", CONTACT_EMAIL="hello@example.com")
class EmailCantBeSentTests(TestCase):
    def setUp(self):
        fresh_counts(self)

    def post(self, page, client=None, **form):
        """The page someone ends up on, what it tells them, and what the log says."""
        with self.assertLogs("users.adapter", "ERROR") as log:
            response = (client or self.client).post(reverse(page), form, follow=True)
        self.assertEqual(response.status_code, 200)
        return response.request["PATH_INFO"], [(m.level_tag, str(m)) for m in response.context["messages"]], log.output

    def test_signing_up_works_all_the_same(self):
        page, told, log = self.post("account_signup", email="new@example.com", password1=PASSWORD, password2=PASSWORD)
        self.assertEqual(page, reverse("users:account"))
        self.assertEqual(int(self.client.session["_auth_user_id"]), User.objects.get(email="new@example.com").pk)
        self.assertEqual(told[0], ("warning", "Your account is ready, but LeBird couldn't email you to confirm your address. "
                                              "Everything works without that."))
        self.assertNotIn("sent to", str(told))
        # The log says why, and not who
        self.assertIn("Daily quota exceeded", log[0])
        self.assertNotIn("new@example.com", log[0])

    def test_a_password_reset_says_so_and_not_who_has_an_account(self):
        make_user("ann@example.com")
        answers = [self.post("account_reset_password", Client(), email=email)[:2] for email in ("ann@example.com", "nobody@example.com")]
        self.assertEqual(answers[0], (reverse("account_reset_password"), [
            ("error", "LeBird couldn't send the email just now. Try again later, or write to hello@example.com.")]))
        self.assertEqual(answers[1], answers[0])

    @override_settings(EMAIL_BACKEND=CONSOLE_EMAIL)
    def test_a_site_with_no_email_service_says_so_too(self):
        with contextlib.redirect_stdout(io.StringIO()) as written:
            page, told, log = self.post("account_reset_password", email="nobody@example.com")
        self.assertEqual((page, told[0][0]), (reverse("account_reset_password"), "error"))
        self.assertIn("DJANGO_EMAIL_HOST", log[0])
        self.assertEqual(written.getvalue(), "")   # nor is the email, with its address, in the log

    def test_adding_an_address_says_so(self):
        make_user("ann@example.com")
        sign_in(self.client)
        page, told, _ = self.post("account_email", action_add="", email="new@example.com")
        self.assertEqual(page, reverse("account_email"))
        self.assertIn(("warning", "LeBird couldn't send the email to new@example.com just now. Try again later."), told)


class SignInPageTests(TestCase):
    def test_the_sign_in_page_is_a_birdlens_page(self):
        response = self.client.get(reverse("account_login"))
        self.assertContains(response, "<title>Sign in — LeBird</title>", html=False)
        self.assertContains(response, 'class="page auth-page auth-entrance"')
        self.assertContains(response, 'class="wordmark"')
        self.assertContains(response, 'type="email"')
        self.assertContains(response, "Forgot your password?", count=1)
        self.assertContains(response, "Keep me signed in")
        self.assertNotContains(response, "Remember Me")
        assert_inline_scripts_parse(self, response.content.decode())

    def test_labels_have_no_trailing_colon(self):
        html = self.client.get(reverse("account_login")).content.decode()
        labels = re.findall(r"<label[^>]*>([^<]+)</label>", html)
        self.assertIn("Email", labels)
        self.assertFalse([label for label in labels if label.strip().endswith(":")])

    @override_settings(SOCIALACCOUNT_PROVIDERS={"google": {"APPS": []}})
    def test_without_google_set_up_there_is_no_google_button(self):
        response = self.client.get(reverse("account_login"))
        self.assertNotContains(response, "Continue with Google")
        self.assertNotContains(response, "or with your email")

    @override_settings(SOCIALACCOUNT_PROVIDERS=GOOGLE)
    def test_with_google_set_up_its_button_posts_straight_to_google(self):
        html = self.client.get(reverse("account_login")).content.decode()
        form = re.search(r'<form class="provider-form" method="post" action="([^"]+)">(.*?)</form>', html, re.S)
        self.assertIsNotNone(form)
        self.assertEqual(form.group(1).replace("&amp;", "&"), "/accounts/google/login/?process=login")
        self.assertIn("csrfmiddlewaretoken", form.group(2))
        self.assertIn("Continue with Google", form.group(2))
        self.assertIn("or with your email", html)

    @override_settings(SOCIALACCOUNT_PROVIDERS=GOOGLE)
    def test_the_sign_up_page_offers_google_too(self):
        self.assertContains(self.client.get(reverse("account_signup")), "Continue with Google")

    def test_signed_out_the_nav_offers_sign_in_back_to_this_page(self):
        response = self.client.get("/birds/?q=owl")
        self.assertContains(response, 'class="nav-account" href="/accounts/login/?next=/birds/%3Fq%3Dowl"')

    def test_signed_in_the_nav_links_the_account(self):
        self.client.force_login(make_user())
        response = self.client.get("/birds/")
        self.assertContains(response, 'class="nav-account" href="/accounts/"')
        self.assertContains(response, '<meta name="csrf-token"')

    def test_signed_out_pages_carry_no_csrf_token(self):
        self.assertNotContains(self.client.get("/"), '<meta name="csrf-token"')


class AccountPageTests(TestCase):
    def setUp(self):
        self.user = make_user()

    def test_needs_signing_in(self):
        response = self.client.get(reverse("users:account"))
        self.assertRedirects(response, "/accounts/login/?next=/accounts/", fetch_redirect_response=False)

    def test_an_empty_account_says_how_to_fill_it(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("users:account"))
        self.assertContains(response, "Mark as found")
        self.assertContains(response, "Create trip")
        self.assertContains(response, "Signed in as ann@example.com.")
        self.assertEqual(response["Cache-Control"].count("private"), 1)

    def test_lists_found_birds_latest_first_and_birds_to_see(self):
        UserBird.objects.create(user=self.user, scientific_name="Bubo virginianus",
                                common_name="Great Horned Owl", found_on="2026-03-01")
        UserBird.objects.create(user=self.user, scientific_name="Strix varia",
                                common_name="Barred Owl", found_on="2026-05-01")
        UserBird.objects.create(user=self.user, scientific_name="Bubo scandiacus",
                                common_name="Snowy Owl", saved=True)
        self.client.force_login(self.user)
        html = self.client.get(reverse("users:account")).content.decode()
        found = html[html.index('id="found"'):html.index('id="saved"')]
        self.assertLess(found.index("Barred Owl"), found.index("Great Horned Owl"))
        self.assertIn("Found May 1, 2026", found)
        saved = html[html.index('id="saved"'):html.index('id="trips"')]
        self.assertIn("Snowy Owl", saved)
        self.assertIn("Found it", saved)

    def test_a_long_found_list_shows_a_dozen_and_folds_the_rest(self):
        for i in range(15):
            day = f"2026-01-{i + 1:02d}"
            UserBird.objects.create(user=self.user, scientific_name=f"Genus species{i}",
                                    common_name=f"Bird {i:02d}", found_on=day, photographed_on=day)
        self.client.force_login(self.user)
        html = self.client.get(reverse("users:account")).content.decode()
        self.assertIn("Show all 15", html)
        self.assertIn('<ol class="my-birds" start="13">', html)
        self.assertEqual(html.count('class="my-bird"'), 15)
        self.assertNotIn('id="to-photograph"', html)   # every one photographed

    def test_found_birds_without_a_photo_are_listed_to_photograph(self):
        UserBird.objects.create(user=self.user, scientific_name="Bubo virginianus", common_name="Great Horned Owl",
                                found_on="2026-03-01", photographed_on="2026-03-02")
        UserBird.objects.create(user=self.user, scientific_name="Strix varia", common_name="Barred Owl",
                                found_on="2026-05-01")
        self.client.force_login(self.user)
        response = self.client.get(reverse("users:account"))
        html = response.content.decode()
        self.assertIn("<b>1</b> photographed", html)
        found = html[html.index('id="found"'):html.index('id="to-photograph"')]
        horned = found[found.index("Great Horned Owl"):][:400]
        self.assertIn("tag-photographed", horned)
        later = html[html.index('id="to-photograph"'):html.index('id="saved"')]
        self.assertIn("Barred Owl", later)
        self.assertNotIn("Great Horned Owl", later)
        self.assertIn(f'action="{reverse("users:bird_update", args=["Strix varia"])}"', later)
        self.assertIn('value="photographed"', later)
        assert_inline_scripts_parse(self, html)

    def test_lists_trips_coming_up_and_past(self):
        trip = Trip.objects.plan(user=self.user, place_name="Cape May, New Jersey, United States",
                                   lat=38.9, lon=-74.9, radius=5, date="2099-09-20")
        Trip.objects.plan(user=self.user, place_name="Magee Marsh, Ohio, United States",
                            lat=41.6, lon=-83.2, radius=2, date="2020-05-10")
        self.client.force_login(self.user)
        html = self.client.get(reverse("users:account")).content.decode()
        self.assertLess(html.index("Coming up"), html.index("Cape May, New Jersey"))
        self.assertLess(html.index("Past"), html.index("Magee Marsh, Ohio"))
        self.assertIn(f'href="{trip.url}"', html)
        self.assertIn("Sunday, September 20, 2099</span>", html)
        Shoot.objects.create(trip=trip, place_name="Brigantine", lat=39.4, lon=-74.4, radius=5, date="2099-09-21")
        html = self.client.get(reverse("users:account")).content.decode()
        self.assertIn("Sunday, September 20, 2099 · and 1 more place</span>", html)

    def test_lists_places_with_links_to_their_birds(self):
        PlaceSearch.objects.create(user=self.user, name="Purdue University", lat=40.42, lon=-86.92,
                                   radius=2, count=3, last_used="2026-12-01T12:00:00Z")
        self.client.force_login(self.user)
        response = self.client.get(reverse("users:account"))
        self.assertContains(response, "Purdue University")
        self.assertContains(response, "3 searches")
        self.assertContains(response, "radius=2")
        self.assertContains(response, "Clear place history")

    def test_sign_out_and_delete_are_offered(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("users:account"))
        self.assertContains(response, f'action="{reverse("account_logout")}"')
        self.assertContains(response, reverse("users:delete_account"))
        assert_inline_scripts_parse(self, response.content.decode())


class DeleteAccountTests(TestCase):
    def setUp(self):
        self.user = make_user()
        UserBird.objects.create(user=self.user, scientific_name="Strix varia", common_name="Barred Owl",
                                found_on="2026-05-01")

    def test_asks_first(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("users:delete_account"))
        self.assertContains(response, "Delete my account")
        self.assertContains(response, "data-forgets-places")

    def test_asks_for_the_password_then_deletes_everything_the_account_kept(self):
        sign_in(self.client)
        response = self.client.post(reverse("users:delete_account"))
        # Even just after signing in: deleting is confirmed with the password
        self.assertTrue(response["Location"].startswith("/accounts/reauthenticate/"))
        self.assertTrue(User.objects.exists())
        response = self.client.post(response["Location"], {"password": PASSWORD})
        self.assertRedirects(response, reverse("birds:home"), fetch_redirect_response=False)
        self.assertFalse(User.objects.exists())
        self.assertFalse(UserBird.objects.exists())
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_a_wrong_password_deletes_nothing(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("users:delete_account"))
        self.client.post(response["Location"], {"password": "not-it"})
        self.assertTrue(User.objects.exists())
