"""The effects every page shares (static/js/effects.js): lists that fold, and a bird's photo
while the pointer rests on its link, with the small photo it asks for."""
from pathlib import Path

from django.contrib.staticfiles import finders
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from .helpers import StubbedSourcesMixin, run_node

# Just enough of a browser for the script: elements with children and
# listeners, and a clock the scenario winds on by hand. Its elements can't
# animate, so every effect has to do its job without moving.
HARNESS = """
let now = 0, timers = [], asked = [];
globalThis.setTimeout = (fn, ms) => { timers.push({fn, at: now + (ms || 0)}); return timers[timers.length - 1]; };
globalThis.clearTimeout = (t) => { timers = timers.filter((x) => x !== t); };
async function wait(ms) {
    const until = now + ms;
    for (;;) {
        for (let i = 0; i < 10; i++) await null;                       // let promises run
        const due = timers.filter((t) => t.at <= until).sort((a, b) => a.at - b.at)[0];
        if (!due) break;
        timers = timers.filter((t) => t !== due);
        now = due.at;
        due.fn();
    }
    now = until;
}
function el(tag) {
    const heard = {}, attrs = {}, node = {
        tagName: tag, children: [], hidden: false, textContent: "", isConnected: true,
        style: {setProperty(k, v) { this[k] = v; }},
        classList: {add() {}, remove() {}, contains() { return false; }},
        setAttribute(k, v) { attrs[k] = v; }, getAttribute(k) { return attrs[k]; },
        addEventListener(type, fn) { (heard[type] = heard[type] || []).push(fn); },
        fire(type, e) { (heard[type] || []).forEach((fn) => fn(e || {})); },
        appendChild(c) { node.children.push(c); c.parent = node; return c; },
        remove() { if (node.parent) node.parent.children = node.parent.children.filter((c) => c !== node); },
        querySelector() { return null; }, getClientRects() { return [node.getBoundingClientRect()]; },
        getBoundingClientRect() { return {left: 20, right: 120, top: 100, bottom: 120, width: 100, height: 20}; },
    };
    return node;
}
globalThis.window = globalThis;
const onWindow = {};
globalThis.addEventListener = (type, fn) => { (onWindow[type] = onWindow[type] || []).push(fn); };
globalThis.innerWidth = 1400; globalThis.innerHeight = 900;
globalThis.location = new URL("https://lebird.test/species/Corvus%20brachyrhynchos/");
globalThis.getComputedStyle = () => ({paddingTop: "0", paddingBottom: "0", borderTopWidth: "0", borderBottomWidth: "0"});
globalThis.Image = class { set src(url) { this.url = url; Promise.resolve().then(() => this.onload()); } };
globalThis.fetch = (url) => { asked.push(url); return Promise.resolve({ok: true, json: () => Promise.resolve(
    url.includes("Nophoto") ? {name: "Nophoto", photo: "", credit: ""}
                            : {name: "Mourning Dove", photo: "https://photos.test/1/small.jpg", credit: "\\u00a9 Ann Lee"})}); };
const doc = el("document");
doc.documentElement = el("html"); doc.body = el("body"); doc.createElement = el;
doc.getElementById = () => null; doc.querySelectorAll = () => [];
globalThis.document = doc;
function link(href, inner) {
    const a = el("a"), url = new URL(href, location.href);
    Object.assign(a, {href: url.href, origin: url.origin, pathname: url.pathname, search: url.search, hash: url.hash,
                      closest() { return a; }, matches() { return true; }, querySelector() { return inner || null; }});
    return a;
}
const over = (a, type) => doc.fire("pointerover", {target: a, pointerType: type || "mouse", clientX: 60, clientY: 110});
const peeks = () => doc.body.children.filter((c) => c.className === "bird-peek").length;
%(script)s
(async () => { %(scenario)s })().then((out) => process.stdout.write(JSON.stringify(out)),
                                      (err) => { console.error(err); process.exit(1); });
"""
DOVE = "/species/Zenaida%20macroura/"


class EffectsScriptTests(SimpleTestCase):
    def run_js(self, scenario):
        script = Path(finders.find("js/effects.js")).read_text(encoding="utf-8")
        return run_node(self, HARNESS.replace("%(script)s", script).replace("%(scenario)s", scenario))

    def test_a_list_shows_a_few_rows_then_all_then_a_few_again(self):
        out = self.run_js("""
            const list = el("ol"), button = el("button");
            for (let i = 0; i < 6; i++) list.appendChild(el("li"));
            LeBirdFx.fold(list, button, 3);
            const state = () => [list.children.filter((r) => !r.hidden).length, button.textContent,
                                 button.getAttribute("aria-expanded"), button.hidden];
            const out = [state()];
            button.fire("click"); out.push(state());
            button.fire("click"); out.push(state());
            return out;
        """)
        self.assertEqual(out, [[3, "Show more", "false", False], [6, "Show less", "true", False],
                               [3, "Show more", "false", False]])

    def test_a_short_list_has_no_button(self):
        self.assertEqual(self.run_js("""
            const list = el("ol"), button = el("button");
            for (let i = 0; i < 3; i++) list.appendChild(el("li"));
            LeBirdFx.fold(list, button, 3);
            return [list.children.filter((r) => !r.hidden).length, button.hidden];
        """), [3, True])

    def test_part_of_a_page_opens_and_closes_without_animation(self):
        self.assertEqual(self.run_js("""
            const box = el("form"), out = [];
            box.hidden = true;
            [true, true, false, false].forEach((open) => { LeBirdFx.unfold(box, open); out.push(box.hidden); });
            return out;
        """), [False, False, True, True])

    def test_the_photo_shows_after_half_a_second_on_a_birds_link(self):
        out = self.run_js(f"""
            const a = link("{DOVE}?lat=47.7&lon=-122"), out = [];
            over(a);
            await wait(100); out.push([asked.length, peeks()]);
            await wait(350); out.push([asked.length, peeks()]);
            await wait(100); out.push([asked.length, peeks()]);
            const card = doc.body.children[0];
            doc.fire("keydown", {{key: "Escape"}}); out.push([asked.length, peeks()]);
            return {{out, asked, words: card.children[1].children.map((p) => p.textContent), hidden: card.getAttribute("aria-hidden")}};
        """)
        self.assertEqual(out["out"], [[0, 0], [1, 0], [1, 1], [1, 0]])
        self.assertEqual(out["asked"], [f"{DOVE}photo/"])
        self.assertEqual(out["words"], ["Mourning Dove", "© Ann Lee"])
        self.assertEqual(out["hidden"], "true")   # the link already names the bird

    def test_leaving_early_asks_for_nothing_and_a_photo_is_asked_for_once(self):
        self.assertEqual(self.run_js(f"""
            const a = link("{DOVE}"), page = link("/birds/"), out = [];
            over(a); await wait(100); over(page); await wait(5000); out.push([asked.length, peeks()]);
            over(a); await wait(2100); out.push([asked.length, peeks()]);
            over(page); out.push([asked.length, peeks()]);
            over(a); await wait(2100); out.push([asked.length, peeks()]);
            return out;
        """), [[0, 0], [1, 1], [1, 0], [1, 1]])

    def test_scrolling_hides_it_and_it_starts_again_under_a_still_pointer(self):
        self.assertEqual(self.run_js(f"""
            const a = link("{DOVE}"), out = [];
            doc.elementFromPoint = () => a;
            over(a); await wait(600); out.push(peeks());
            onWindow.scroll.forEach((fn) => fn()); out.push(peeks());
            await wait(500); out.push(peeks());
            await wait(200); out.push(peeks());
            return out;
        """), [1, 0, 0, 1])

    def test_the_keyboard_keeps_its_turn_until_the_pointer_moves(self):
        self.assertEqual(self.run_js(f"""
            const a = link("{DOVE}"), page = link("/birds/"), out = [];
            doc.elementFromPoint = () => page;
            over(page);                                        // a mouse left lying on the page
            doc.fire("focusin", {{target: a}});
            onWindow.scroll.forEach((fn) => fn());             // the page scrolls to the link
            over(page);                                        // which browsers report as a pointer event
            await wait(700); out.push(peeks());
            doc.fire("keydown", {{key: "Escape"}}); onWindow.scroll.forEach((fn) => fn());
            await wait(700); out.push(peeks());                // sent away, so it stays away
            doc.fire("focusout", {{target: a}}); doc.fire("focusin", {{target: a}});
            await wait(600); out.push(peeks());
            doc.fire("pointermove", {{target: page, pointerType: "mouse", clientX: 300, clientY: 300}}); out.push(peeks());
            return out;
        """), [1, 0, 1, 0])

    def test_on_a_results_card_the_photo_stays_clear_of_its_buttons(self):
        top = self.run_js(f"""
            const a = link("{DOVE}"), card = el("div"), more = el("div");
            card.appendChild(a); a.parentNode = card;
            card.querySelector = (what) => what === ".tile-more" ? more : null;
            more.getBoundingClientRect = () => ({{bottom: 170}});
            doc.createElement = (tag) => Object.assign(el(tag), {{offsetWidth: 224, offsetHeight: 168}});
            over(a); await wait(600);
            return parseFloat(doc.body.children.find((c) => c.className === "bird-peek").style.top);
        """)
        self.assertGreater(top, 170)   # the link itself ends at 120

    def test_a_migration_maps_link_shows_the_bird_too(self):
        self.assertEqual(self.run_js(f"""
            over(link("{DOVE}migration/?week=12")); await wait(2100); return [asked, peeks()];
        """), [[f"{DOVE}photo/"], 1])

    def test_a_bird_s_name_without_a_link_shows_the_bird_too(self):
        # birds/bird_names.py: <span class="bird-name" data-bird="/species/.../">
        self.assertEqual(self.run_js(f"""
            const name = el("span");
            Object.assign(name, {{dataset: {{bird: "{DOVE}"}}, closest() {{ return name; }}, querySelector() {{ return null; }}}});
            over(name); await wait(2100); return [asked, peeks()];
        """), [[f"{DOVE}photo/"], 1])

    def test_links_with_nothing_new_to_show_are_left_alone(self):
        out = self.run_js(f"""
            const links = {{
                "the bird this page is about": link("/species/Corvus%20brachyrhynchos/?lat=1&lon=2"),
                "a photo already": link("{DOVE}", el("img")),
                "another page": link("/learn/"),
                "another site": link("https://ebird.org/species/moudov/"),
            }}, out = {{}};
            for (const name in links) {{ over(links[name]); await wait(2500); out[name] = [asked.length, peeks()]; }}
            over(link("{DOVE}"), "touch"); await wait(2500); out.touch = [asked.length, peeks()];
            over(link("/species/Nophoto%20avis/")); await wait(2500); out["no photo"] = [asked.length, peeks()];
            return out;
        """)
        self.assertEqual(out.pop("no photo"), [1, 0])
        for name, seen in out.items():
            with self.subTest(name):
                self.assertEqual(seen, [0, 0])


class SpeciesPhotoTests(StubbedSourcesMixin, TestCase):
    taxon_profile = {
        "taxon_id": 3454, "common_name": "Mourning Dove", "wikipedia_url": "",
        "photo_url": "https://inaturalist-open-data.s3.amazonaws.com/photos/1/medium.jpg",
        "photo_credit": "© Ann Lee (CC BY-NC)",
    }

    def get(self, sci="Zenaida macroura"):
        return self.client.get(reverse("birds:species_photo", args=[sci]))

    def test_gives_a_small_photo_with_its_credit(self):
        response = self.get()
        self.assertEqual(response.json(), {
            "name": "Mourning Dove", "credit": "© Ann Lee (CC BY-NC)",
            "photo": "https://inaturalist-open-data.s3.amazonaws.com/photos/1/small.jpg",
        })
        self.assertIn("public", response["Cache-Control"])
        self.assertIn("max-age=86400", response["Cache-Control"])

    def test_a_bird_without_a_photo_is_asked_about_again_next_time(self):
        self.mocks["get_taxon_profile"].return_value = None
        response = self.get()
        self.assertEqual(response.json(), {"name": "Mourning Dove", "photo": "", "credit": ""})
        self.assertEqual(response["Cache-Control"], "no-store")

    def test_only_birds_are_looked_up(self):
        self.assertEqual(self.get("Felis catus").status_code, 404)
        self.mocks["get_taxon_profile"].assert_not_called()


class EffectsOnPagesTests(TestCase):
    def test_pages_load_the_effects_before_their_own_scripts(self):
        html = self.client.get(reverse("birds:home")).content.decode()
        tag = '<script src="/static/js/effects.js"></script>'
        self.assertIn(tag, html.split("</head>")[0])


class BirdNameTests(SimpleTestCase):
    """{{ name|bird_name }} (birds/bird_names.py): a name the hover photo can find."""

    def render(self, text, **context):
        from django.template import Context, Template
        return Template(text).render(Context(context))

    def test_a_known_bird_gets_its_page_s_address(self):
        self.assertEqual(self.render("{{ n|bird_name }}", n="Willet"),
                         '<span class="bird-name" data-bird="/species/Tringa%20semipalmata/">Willet</span>')
        self.assertEqual(self.render("{{ n|bird_name:s }}", n="Odd name", s="Calidris canutus"),
                         '<span class="bird-name" data-bird="/species/Calidris%20canutus/">Odd name</span>')

    def test_a_name_lebird_doesnt_know_stays_plain_and_safe(self):
        self.assertEqual(self.render("{{ n|bird_name }}", n="<b>Shorebirds</b>"), "&lt;b&gt;Shorebirds&lt;/b&gt;")
