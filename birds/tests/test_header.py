"""The header every page shares: its links, the full-screen menu that holds them on narrow
screens, and static/js/header.js, which hides it going down and lights one link at a time."""
import re
from pathlib import Path

from django.contrib.staticfiles import finders
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from users.models import User

from .helpers import run_node

PAGES = ["Plan a shoot", "Hotspot map", "Birds", "Photo ID", "Migration", "Learn"]
ACCOUNT_PARTS = ["Trips", "Birds found", "Want to see", "Past searches", "Settings"]


def links(html: str) -> list[tuple[str, bool]]:
    """Each link's words, and whether it's marked as the page you're on."""
    found = re.findall(r"<a ([^>]*)>(.*?)</a>", html, re.S)
    return [(re.sub(r"<[^>]+>", "", words).strip(), 'aria-current="page"' in attrs)
            for attrs, words in found if 'class="wordmark"' not in attrs]


class HeaderMarkupTests(TestCase):
    def parts(self, url):
        """The links in the header, and in the phone menu."""
        html = self.client.get(url).content.decode()
        bar = re.search(r'<header class="site-nav">.*?</header>', html, re.S).group(0)
        bar = re.sub(r'<details class="nav-help".*?</details>', "", bar, flags=re.S)   # the ?, there at every width (test_guide.py)
        menu = re.search(r'<dialog class="nav-menu".*?</dialog>', html, re.S).group(0)
        return links(bar), links(menu)

    def test_the_header_and_the_menu_have_the_same_links(self):
        for url, here in ((reverse("birds:home"), "Plan a shoot"), (reverse("birds:bird_index"), "Birds"),
                          (reverse("birds:learn"), "Learn"), (reverse("photo_id:identify"), "Photo ID")):
            with self.subTest(url):
                bar, menu = self.parts(url)
                self.assertEqual(bar, [(name, name == here) for name in PAGES + ["Sign in"]])
                self.assertEqual(menu, bar)

    def test_signed_in_both_lead_to_the_account(self):
        self.client.force_login(User.objects.create_user("ann", "ann@example.com", "a-long-Password-1"))
        bar, menu = self.parts(reverse("users:account"))
        self.assertEqual(bar, [(name, False) for name in PAGES] + [("Account", True)] + [(name, False) for name in ACCOUNT_PARTS])
        self.assertEqual(menu, bar)

    def test_account_s_menu_goes_to_each_part_of_the_account_page_and_signs_out(self):
        self.client.force_login(User.objects.create_user("ann", "ann@example.com", "a-long-Password-1"))
        html = self.client.get(reverse("birds:home")).content.decode()
        bar = re.search(r'<header class="site-nav">.*?</header>', html, re.S).group(0)
        account = reverse("users:account")
        for part in ("trips", "found", "saved", "places", "settings"):
            self.assertIn(f'href="{account}#{part}"', bar)
            self.assertIn(f'id="{part}"', self.client.get(account).content.decode())
        self.assertRegex(bar, r'<form method="post" action="%s"><input type="hidden" name="csrfmiddlewaretoken"[^>]*><button type="submit">Sign out</button>'
                         % reverse("account_logout"))
        # It opens on hover and on the keyboard's focus; Escape sends it away (js/header.js)
        css = Path(finders.find("css/birdlens.css")).read_text(encoding="utf-8")
        self.assertIn(".site-nav .nav-account-box:is(:hover, :focus-within):not(.is-shut) .nav-account-menu", css)
        self.assertIn('accountBox.classList.add("is-shut")', Path(finders.find("js/header.js")).read_text(encoding="utf-8"))

    def test_the_sign_in_page_doesnt_offer_to_sign_in(self):
        bar, menu = self.parts(reverse("account_login"))
        self.assertEqual([name for name, _ in bar], PAGES)
        self.assertEqual(menu, bar)

    def test_the_menu_buttons_are_named_and_the_script_follows_both(self):
        html = self.client.get(reverse("birds:home")).content.decode()
        self.assertRegex(html, r'id="nav-open" aria-label="Menu" aria-haspopup="dialog" aria-expanded="false" aria-controls="nav-menu"')
        self.assertRegex(html, r'id="nav-close" aria-label="Close the menu"')
        self.assertLess(html.index("</dialog>"), html.index('<script src="/static/js/header.js"></script>'))


class FooterTests(TestCase):
    def test_every_page_cites_the_ebird_dataset(self):
        for name in ("birds:home", "birds:map", "birds:learn", "photo_id:identify", "account_login"):
            with self.subTest(name):
                html = self.client.get(reverse(name)).content.decode()
                foot = re.search(r'<footer class="site-foot">.*?</footer>', html, re.S).group(0)
                self.assertIn("eBird Basic Dataset", foot)
                self.assertIn("Version: EBD_relJun-2026. Cornell Lab of Ornithology, Ithaca, New York. Jun 2026.", foot)


# Just enough of a browser for the script: the header's elements, which remember their
# classes and listeners, and a page 5000 px long in a 900 px window.
HARNESS = """
function el(name, more) {
    const heard = {}, attrs = {}, names = new Set();
    return Object.assign({
        name, style: {}, offsetWidth: 100, offsetHeight: 40, offsetLeft: 0, offsetTop: 8, focused: false,
        classList: {add(c) { names.add(c); }, remove(c) { names.delete(c); }, contains(c) { return names.has(c); },
                    toggle(c, on) { on ? names.add(c) : names.delete(c); }},
        setAttribute(k, v) { attrs[k] = v; }, getAttribute(k) { return k in attrs ? attrs[k] : null; },
        addEventListener(type, fn) { (heard[type] = heard[type] || []).push(fn); },
        fire(type, e) { (heard[type] || []).forEach((fn) => fn(Object.assign({target: this, preventDefault() {}}, e))); },
        matches() { return this.focused; }, contains() { return false; },
        closest(what) { return what.includes(name) ? this : null; },
    }, more);
}
const links = ["Plan", "Birds", "Account"].map((name, i) => el(name, {
    offsetLeft: 200 + i * 110, closest(what) { return what.includes("a, .nav-account") ? this : null; }}));
const [plan, birds, account] = links;
if (%(here)s) birds.setAttribute("aria-current", "page");
const pill = el(".nav-pill"), wordmark = el(".wordmark"), gap = el("gap");
const bar = el(".site-nav-inner", {
    querySelector: (what) => what === ".nav-pill" ? pill : what === ".wordmark" ? wordmark
        : what === ":focus-visible" ? links.find((a) => a.focused) || null : null,
    querySelectorAll: () => links});
const header = el(".site-nav", {querySelector: () => bar});
const opener = el("#nav-open", {focuses: 0, focus() { this.focuses++; }}), closer = el("#nav-close");
const menu = el("#nav-menu", {open: false, showModal() { this.open = true; }, close() { this.open = false; this.fire("close"); }});
const page = el("window");
globalThis.window = globalThis;
globalThis.addEventListener = page.addEventListener.bind(page);
globalThis.innerHeight = 900; globalThis.scrollY = %(start)s;
globalThis.document = {documentElement: {scrollHeight: 5000}, querySelector: () => header,
                       getElementById: (id) => ({"nav-menu": menu, "nav-open": opener, "nav-close": closer})[id]};
const scroll = (y) => { globalThis.scrollY = y; page.fire("scroll"); return header.classList.contains("is-away") ? "away" : "here"; };
const glass = () => header.classList.contains("is-glass");
const lit = () => [(links.find((a) => a.classList.contains("is-lit")) || {}).name || "", pill.style.opacity];
const point = (what) => { bar.fire("pointerover", {target: what, pointerType: "mouse"}); return lit(); };
%(script)s
Promise.resolve((() => { %(scenario)s })()).then((out) => process.stdout.write(JSON.stringify(out)));
"""


class HeaderScriptTests(SimpleTestCase):
    def run_js(self, scenario, here=True, start=0):
        script = Path(finders.find("js/header.js")).read_text(encoding="utf-8")
        source = HARNESS
        for key, value in (("here", "true" if here else "false"), ("start", str(start)), ("scenario", scenario), ("script", script)):
            source = source.replace(f"%({key})s", value)
        return run_node(self, source)

    def test_it_hides_going_down_and_returns_going_up(self):
        self.assertEqual(self.run_js("return [50, 100, 400, 700, 660, 640, 900, 60].map(scroll);"),
                         ["here", "here", "away", "away", "here", "here", "away", "here"])

    def test_small_moves_and_the_bounce_at_the_end_of_a_page_change_nothing(self):
        self.assertEqual(self.run_js("return [100, 400, 396, 393, 388].map(scroll);"),
                         ["here", "away", "away", "away", "here"])
        # The page ends at 4100: past it, a phone's page springs back
        self.assertEqual(self.run_js("return [100, 4100, 4180, 4120, 4100].map(scroll);"),
                         ["here", "away", "away", "away", "away"])

    def test_coming_back_to_the_middle_of_a_page_leaves_it_showing(self):
        self.assertEqual(self.run_js("return [scroll(1800), glass(), scroll(1900)];"), ["here", True, "away"])

    def test_it_turns_to_glass_once_the_page_scrolls(self):
        self.assertEqual(self.run_js("const out = [glass()]; scroll(40); out.push(glass()); scroll(0); out.push(glass()); return out;"),
                         [False, True, False])
        self.assertIs(self.run_js("return glass();", start=600), True)

    def test_the_keyboard_brings_it_back_and_keeps_it(self):
        self.assertEqual(self.run_js("""
            scroll(100); const out = [scroll(600)];
            plan.focused = true; bar.fire("focusin", {target: plan});
            out.push(header.classList.contains("is-away"), lit(), scroll(900));
            plan.focused = false; bar.fire("focusout", {relatedTarget: null});
            out.push(lit(), scroll(1200));
            return out;
        """), ["away", False, ["Plan", "1"], "here", ["Birds", "1"], "away"])

    def test_the_pill_goes_to_the_link_pointed_at_and_home_again(self):
        out = self.run_js("""
            const out = [lit(), point(account), pill.style.transform, point(gap), point(wordmark)];
            point(plan); bar.fire("pointerleave"); out.push(lit());
            bar.fire("pointerover", {target: plan, pointerType: "touch"}); out.push(lit());
            return out;
        """)
        self.assertEqual(out, [["Birds", "1"], ["Account", "1"], "translate(420px, 8px)", ["Account", "1"],
                               ["Birds", "1"], ["Birds", "1"], ["Birds", "1"]])

    def test_with_no_link_for_this_page_the_pill_fades_away(self):
        self.assertEqual(self.run_js("""
            const out = [lit(), point(plan)]; bar.fire("pointerleave"); out.push(lit()); return out;
        """, here=False), [["", "0"], ["Plan", "1"], ["", "0"]])

    def test_leaving_for_another_page_finishes_the_pills_move(self):
        self.assertEqual(self.run_js("""
            const leaving = () => header.classList.contains("is-leaving");
            bar.fire("click", {target: plan}); const out = [lit(), leaving()];
            page.fire("pageswap"); out.push(lit(), leaving(), pill.style.transform);
            page.fire("pageshow", {persisted: true}); out.push(lit(), leaving());
            return out;
        """), [["Plan", "1"], False, ["Plan", "1"], True, "translate(200px, 8px)", ["Birds", "1"], False])

    def test_the_menu_opens_and_every_way_out_closes_it(self):
        # Closed, the button has the focus again (Safari doesn't do that by itself)
        state = '[menu.open, opener.getAttribute("aria-expanded"), opener.focuses]'
        for way in ('closer.fire("click")', 'menu.fire("cancel")', 'opener.offsetWidth = 0; page.fire("resize")',
                    'page.fire("pageshow", {persisted: true})'):
            with self.subTest(way):
                self.assertEqual(self.run_js(f'opener.fire("click"); const out = [{state}]; {way}; out.push({state}); return out;'),
                                 [[True, "true", 0], [False, "false", 1]])

    def test_the_menu_stays_until_its_closing_animation_ends(self):
        self.assertEqual(self.run_js("""
            let end; menu.getAnimations = () => [{finished: new Promise((done) => { end = done; })}];
            opener.fire("click"); closer.fire("click"); closer.fire("click");
            const out = [menu.open, menu.classList.contains("is-closing")];
            end();
            return new Promise((done) => setTimeout(() => done(out.concat(menu.open, menu.classList.contains("is-closing"))), 10));
        """), [True, True, False, False])
