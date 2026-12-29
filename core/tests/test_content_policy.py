"""The Content-Security-Policy header, and that the templates keep to it."""
import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

TEMPLATES = Path(settings.BASE_DIR) / "templates"
SCRIPTS = Path(settings.BASE_DIR) / "static" / "js"


def policy(response):
    return {name: values.split() for name, _, values in
            (part.partition(" ") for part in response["Content-Security-Policy"].split("; "))}


class PolicyTests(TestCase):
    def test_a_script_needs_the_answers_own_nonce(self):
        first, second = (self.client.get(reverse("birds:home")) for _ in range(2))
        nonces = {re.search(r"'nonce-([^']+)'", r["Content-Security-Policy"])[1] for r in (first, second)}
        self.assertEqual(len(nonces), 2)
        scripts = re.findall(r"<script(?![^>]*\b(?:src=|type=\"application/json))[^>]*>", first.content.decode())
        self.assertTrue(scripts)
        for tag in scripts:
            self.assertIn(re.search(r'nonce="([^"]+)"', tag)[1], nonces)
        self.assertNotIn("'unsafe-inline'", policy(first)["script-src"])
        self.assertNotIn("'unsafe-eval'", policy(first)["script-src"])

    def test_nothing_else_may_frame_a_page_or_move_its_links(self):
        rules = policy(self.client.get(reverse("birds:home")))
        self.assertEqual([rules[name] for name in ("default-src", "frame-ancestors", "base-uri")], [["'none'"]] * 3)

    def test_only_the_sort_page_may_run_models(self):
        self.assertIn("'wasm-unsafe-eval'", policy(self.client.get(reverse("photo_id:sort")))["script-src"])
        self.assertNotIn("'wasm-unsafe-eval'", policy(self.client.get(reverse("birds:home")))["script-src"])

    def test_pages_for_errors_and_signing_in_have_it_too(self):
        for url in ("/nothing-here/", reverse("account_login"), reverse("privacy")):
            response = self.client.get(url)
            self.assertIn("script-src", policy(response), url)
            self.assertNotIn('nonce=""', response.content.decode(), url)


class TemplateTests(SimpleTestCase):
    """The browser would quietly not run these, so the page would just stop working."""

    def test_every_inline_script_has_the_nonce(self):
        for path in TEMPLATES.rglob("*.html"):
            for tag in re.findall(r"<script\b[^>]*>", path.read_text(encoding="utf-8")):
                if "src=" not in tag and "application/json" not in tag:
                    self.assertIn('nonce="{{ csp_nonce }}"', tag, path.name)

    def test_no_handlers_in_the_markup(self):
        for path in [*TEMPLATES.rglob("*.html"), *SCRIPTS.glob("*.js")]:
            found = re.findall(r"""<[a-z][^<>]*\son[a-z]+=\\?["'][^>]*>|javascript:""", path.read_text(encoding="utf-8"))
            self.assertEqual(found, [], path.name)
