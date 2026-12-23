"""The row of links to a long page's sections (js/section-nav.js), and the pages that have one."""
from datetime import date
from pathlib import Path

from django.contrib.staticfiles import finders
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from users.models import Trip
from users.tests.test_accounts import make_user

from .helpers import StubbedSourcesMixin, run_node

# A page: sections with ids, headings and data-nav, some hidden; the nav; and a window
HARNESS = """
const made = [];
function el(tag, more) {
    const attrs = {}, kids = [], names = new Set();
    return Object.assign({
        tag, hidden: false, kids, offsetHeight: 50, offsetWidth: 90, offsetLeft: 0, clientWidth: 1000, scrollWidth: 1000,
        style: {setProperty(k, v) { this[k] = v; }}, top: 0,
        classList: {toggle(c, on) { on ? names.add(c) : names.delete(c); }, contains(c) { return names.has(c); }},
        setAttribute(k, v) { attrs[k] = String(v); }, getAttribute(k) { return k in attrs ? attrs[k] : null; },
        removeAttribute(k) { delete attrs[k]; },
        appendChild(k) { kids.push(k); return k; },
        set textContent(v) { kids.length = 0; this._text = v; }, get textContent() { return this._text; },
        getClientRects() { return this.hidden ? [] : [1]; },
        getBoundingClientRect() { return {top: this.top, bottom: this.top + this.offsetHeight}; },
        scrollTo() {},
    }, more);
}
function section(id, heading, nav) {
    const s = el("section", {id, querySelector: () => heading === null ? null : {textContent: heading}});
    if (nav) s.setAttribute("data-nav", nav);
    return s;
}
const sections = %(sections)s;
sections.forEach((s, i) => { s.top = 200 + 600 * i; });
const nav = el("nav", {hidden: true});
nav.setAttribute("data-sections", "#main > section[id]");
const MIN = "%(min)s";
if (MIN) nav.setAttribute("data-min", MIN);
const root = el("html"), bar = el("bar", {offsetTop: 18, offsetHeight: 58});
const header = el("header", {querySelector: () => bar});
globalThis.window = globalThis;
globalThis.innerHeight = 900; globalThis.scrollY = 0;
const heard = {};
globalThis.addEventListener = (type, fn) => { (heard[type] = heard[type] || []).push(fn); };
globalThis.matchMedia = () => ({matches: false});
globalThis.getComputedStyle = (e) => ({top: e === header ? "-6px" : "auto"});
globalThis.requestAnimationFrame = (fn) => fn();
globalThis.setTimeout = (fn) => { fn(); return 0; };   // the page has settled
globalThis.clearTimeout = () => {};
globalThis.MutationObserver = class { constructor(fn) { globalThis.changed = fn; } observe() {} };
globalThis.document = {
    documentElement: Object.assign(root, {scrollHeight: 5000}),
    querySelector: (q) => q === ".site-nav" ? header : q.startsWith(".section-nav") ? nav : null,
    querySelectorAll: () => sections,
    getElementById: (id) => sections.find((s) => s.id === id) || null,
    createElement: (tag) => { const e = el(tag); made.push(e); return e; },
};
%(script)s
const row = () => nav.hidden ? null : nav.kids[0].kids.map((li) => {
    const a = li.kids[0];
    return a.href + " " + a.textContent + (a.getAttribute("aria-current") ? " *" : "");
});
const scrollTo = (y, tops) => { globalThis.scrollY = y; sections.forEach((s, i) => { s.top = tops[i]; }); heard.scroll.forEach((f) => f()); return row(); };
process.stdout.write(JSON.stringify((() => { %(scenario)s })()));
"""

FIVE = """[section("best", "Your best chance", "Best chance"), section("season", "When to see it here"),
           section("time", "  What time\\n of day "), section("nearby", "Where nearby"), section("listen", "Listen")]"""


class SectionNavScriptTests(SimpleTestCase):
    def run_js(self, scenario, sections=FIVE, min_sections=0):
        script = Path(finders.find("js/section-nav.js")).read_text(encoding="utf-8")
        source = HARNESS
        for key, value in (("sections", sections), ("min", str(min_sections or "")), ("scenario", scenario),
                           ("script", script)):
            source = source.replace(f"%({key})s", value)
        return run_node(self, source)

    def test_each_section_is_a_link_named_by_its_data_nav_or_heading(self):
        self.assertEqual(self.run_js("return row();"), [
            "#best Best chance *", "#season When to see it here", "#time What time of day",
            "#nearby Where nearby", "#listen Listen"])
        self.assertTrue(self.run_js('return root.classList.contains("has-section-nav");'))

    def test_hidden_sections_and_those_without_an_id_or_a_name_are_left_out(self):
        sections = FIVE[:-1] + """, section("", "No id"), section("quiet", null), section("gone", "Gone")]"""
        out = self.run_js('sections[sections.length - 1].hidden = true; changed(); return row();', sections)
        self.assertEqual(len(out), 5)
        self.assertNotIn("#gone Gone", out)

    def test_too_few_sections_show_no_row(self):
        three = FIVE.replace(', section("nearby", "Where nearby"), section("listen", "Listen")', "")
        self.assertIsNone(self.run_js("return row();", three))
        # A page can ask for fewer, as a trip with two shoots does
        self.assertEqual(len(self.run_js("return row();", three, min_sections=3)), 3)

    def test_a_section_that_turns_up_later_joins_the_row(self):
        three = FIVE.replace(', section("nearby", "Where nearby"), section("listen", "Listen")', "")
        out = self.run_js("""
            const before = row(), plan = section("plan", "Your day");
            plan.top = 2000;
            sections.push(plan);
            return [before, (changed(), row())];""", three)
        self.assertIsNone(out[0])
        self.assertEqual(out[1], ["#best Best chance *", "#season When to see it here", "#time What time of day",
                                  "#plan Your day"])

    def test_the_section_being_read_is_marked(self):
        # The row's bottom is at 50; a section counts once its top is 120 px under it
        out = self.run_js("""return [scrollTo(400, [-900, -300, 160, 700, 1500]), scrollTo(800, [-1300, -700, 190, 300, 1100]),
                                     scrollTo(4100, [-5000, -4400, -3700, -3100, 600])];""")
        self.assertEqual([next(link for link in row if link.endswith("*")) for row in out],
                         ["#time What time of day *", "#season When to see it here *", "#listen Listen *"])

    def test_it_says_where_the_row_sticks_and_how_far_jumps_stop_short(self):
        out = self.run_js('return [root.style["--head-h"], root.style["--section-nav-h"]];')
        self.assertEqual(out, ["70px", "50px"])

    def test_current_picks_the_last_section_past_the_line(self):
        out = self.run_js("""const c = LeBirdSections.current;
            return [c([100, 200, 300], 50, false), c([10, 40, 300], 50, false), c([10, 40, 300], 50, true)];""")
        self.assertEqual(out, [0, 1, 2])


NAV = 'class="section-nav" data-sections="#main > section[id]"'


class SectionNavPageTests(StubbedSourcesMixin, TestCase):
    """The long pages carry the row, and their sections the ids and names it links to."""

    def test_a_bird_page(self):
        html = self.client.get(reverse("birds:species_detail", args=["Accipiter cooperii"]),
                               {"common_name": "Cooper's Hawk"}).content.decode()
        self.assertIn(NAV, html)
        self.assertIn("js/section-nav.js", html)
        for part in ('id="best" aria-labelledby="best-h" data-nav="Best chance"', 'data-nav="When to see it"',
                     'id="in-the-field" aria-labelledby="field-h" data-nav="In the field"',
                     'id="where-to-look"', 'id="photographing"', 'id="about"'):
            self.assertIn(part, html)
        # The row comes after the bird's photo and names, before its first section
        self.assertLess(html.index("</article>"), html.index('class="section-nav"'))
        self.assertLess(html.index('class="section-nav"'), html.index('id="best"'))

    def test_search_results(self):
        html = self.client.get(reverse("birds:results"), {"lat": "47.742", "lon": "-121.985", "display_name": "Duvall, WA",
                                                          "radius": "5", "target_date": "2026-12-20"}).content.decode()
        self.assertIn(NAV, html)
        for part in ('id="light"', 'id="place-profile"', 'id="birds" aria-labelledby="total-count" data-nav="Birds"'):
            self.assertIn(part, html)

    def test_account_and_a_trip(self):
        user = make_user()
        self.client.force_login(user)
        html = self.client.get(reverse("users:account")).content.decode()
        self.assertIn(NAV, html)
        self.assertIn('id="settings" aria-labelledby="settings-h" data-nav="Settings"', html)
        trip = Trip.objects.plan(user, "Duvall, King County, Washington", 47.742, -121.985, 5, date(2027, 5, 14), None)
        html = self.client.get(trip.url).content.decode()
        self.assertIn('data-sections="#trip-plan > section[id]" data-min="3"', html)
