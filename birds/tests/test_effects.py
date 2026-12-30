"""The effects every page shares (static/js/effects.js): lists that fold, and a bird's photo
while the pointer rests on its link, with the small photo it asks for; and the arrows that
step through a bird's photos (static/js/card-photos.js)."""
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.staticfiles import finders
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from birds.utils import inat_taxa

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
// inner: what's in it; beside: it's on a part of the page that shows its bird's photos already
function link(href, inner, beside) {
    const a = el("a"), url = new URL(href, location.href);
    Object.assign(a, {href: url.href, origin: url.origin, pathname: url.pathname, search: url.search, hash: url.hash,
                      closest(sel) { return sel !== "[data-photos-shown]" || beside ? a : null; },
                      matches() { return true; }, querySelector() { return inner || null; }});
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

    # A box of photos that can move: each run is [the photo, where it starts, where it ends]
    PHOTOS = """
        const box = el("span"), runs = [];
        box.querySelector = () => box.children[0];
        const photo = (n) => Object.assign(el("img"), {n, after(next) { box.appendChild(next); },
            animate(frames) { runs.push([n, frames[0].translate, frames[1].translate]); return this.run = {cancel() {}}; }});
        const one = photo(1), two = photo(2), three = photo(3), inBox = () => box.children.map((img) => img.n);
        box.appendChild(one);
    """

    def test_another_photo_slides_in_from_the_side_pressed(self):
        out = self.run_js(self.PHOTOS + """
            doc.documentElement.animate = () => {}; globalThis.matchMedia = () => ({matches: false});
            const out = [];
            LeBirdFx.turn(box, two, 1); out.push(inBox());
            LeBirdFx.turn(box, three, -1); out.push(inBox());   // pressed again on its way: photo 2 lands first
            three.run.onfinish(); out.push(inBox());
            return [out, runs];
        """)
        self.assertEqual(out, [[[1, 2], [2, 3], [3]],
                               [[1, "0", "-30%"], [2, "100%", "0"], [2, "0", "30%"], [3, "-100%", "0"]]])

    def test_another_photo_takes_the_old_ones_place_at_once_without_motion(self):
        self.assertEqual(self.run_js(self.PHOTOS + "LeBirdFx.turn(box, two, 1); return [inBox(), runs];"), [[2], []])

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
            Object.assign(name, {{dataset: {{bird: "{DOVE}"}}, closest(sel) {{ return sel === "[data-photos-shown]" ? null : name; }},
                                 querySelector() {{ return null; }}}});
            over(name); await wait(2100); return [asked, peeks()];
        """), [[f"{DOVE}photo/"], 1])

    def test_links_with_nothing_new_to_show_are_left_alone(self):
        out = self.run_js(f"""
            const links = {{
                "the bird this page is about": link("/species/Corvus%20brachyrhynchos/?lat=1&lon=2"),
                "a photo already": link("{DOVE}", el("img")),
                "its photos beside it": link("{DOVE}", null, true),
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


class SpeciesPhotosTests(TestCase):
    """/species/<name>/photos/: the photos a bird's card and page step through (js/card-photos.js)."""
    PHOTOS = [{"photo_url": f"https://inaturalist-open-data.s3.amazonaws.com/photos/{n}/medium.jpg",
               "photo_credit": f"\u00a9 Photographer {n} (CC BY-NC)"} for n in (1, 2)]

    def get(self, sci="Zenaida macroura", photos=PHOTOS):
        with mock.patch("birds.views.get_bird_photos", return_value=photos) as ask, \
                mock.patch("birds.views.get_taxonomy", return_value={"Zenaida macroura": "Zenaida macroura"}):
            response = self.client.get(reverse("birds:species_photos", args=[sci]))
        self.ask = ask
        return response

    def test_gives_the_bird_s_photos_by_its_inaturalist_number(self):
        response = self.get()
        self.assertEqual(response.json(), {"photos": [
            {"url": f"https://inaturalist-open-data.s3.amazonaws.com/photos/{n}/medium.jpg",
             "large": f"https://inaturalist-open-data.s3.amazonaws.com/photos/{n}/large.jpg",
             "credit": f"\u00a9 Photographer {n} (CC BY-NC)", "page": f"https://www.inaturalist.org/photos/{n}"} for n in (1, 2)]})
        self.ask.assert_called_once_with(inat_taxa()["Zenaida macroura"])
        self.assertIn("max-age=86400", response["Cache-Control"])

    def test_when_inaturalist_cant_be_asked_it_is_asked_again_next_time(self):
        response = self.get(photos=None)
        self.assertEqual(response.json(), {"photos": []})
        self.assertEqual(response["Cache-Control"], "no-store")

    def test_only_birds_are_looked_up(self):
        self.assertEqual(self.get("Felis catus").status_code, 404)
        self.ask.assert_not_called()

    def test_every_page_with_a_birds_photos_loads_the_arrows(self):
        script = '<script src="/static/js/card-photos.js" data-url="/species/SCI/photos/"></script>'
        for template in ("results.html", "users/trip.html", "compare.html", "species_detail.html"):
            self.assertIn(script.replace("/static/js/card-photos.js", "{% static 'js/card-photos.js' %}")
                          .replace("/species/SCI/photos/", "{% url 'birds:species_photos' 'SCI' %}"),
                          (Path(settings.BASE_DIR) / "templates" / template).read_text(encoding="utf-8"))


CARD_PHOTOS = r"""
const listeners = {}, asked = [], turns = [], gone = new Set(), slow = {};
function el(tag) {
    const e = {tagName: tag.toUpperCase(), children: [], attrs: {}, style: {}, dataset: {}, className: "", textContent: "", classes: new Set(),
        append(...kids) { kids.forEach((k) => { k.parent = e; e.children.push(k); }); },
        after(k) { e.parent.append(k); },
        replaceChildren(...kids) { e.children = kids; }, get childNodes() { return e.children; },
        setAttribute(k, v) { e.attrs[k] = v; }, getAttribute(k) { return k in e.attrs ? e.attrs[k] : e[k]; },
        removeAttribute(k) { delete e.attrs[k]; },
        has(sel) { return sel.split(", ").some((one) => { const m = /^\.([\w-]+)(?:\[data-(\w+)\])?$/.exec(one);
            return m ? (` ${e.className} `.includes(` ${m[1]} `) || e.classes.has(m[1])) && (!m[2] || m[2] in e.dataset)
                     : one.toUpperCase() === e.tagName; }); },
        querySelector(sel) { for (const k of e.children) { if (!k.has) continue;   // plain text
            if (k.has(sel)) return k; const f = k.querySelector(sel); if (f) return f; } return null; },
        closest(sel) { for (let n = e; n; n = n.parent) if (n.has(sel)) return n; return null; },
        matches() { return true; },
        classList: {add(c) { e.classes.add(c); }, remove(c) { e.classes.delete(c); },
                    toggle(c, on) { on ? e.classes.add(c) : e.classes.delete(c); },
                    contains(c) { return e.classes.has(c) || e.className.split(" ").includes(c); }},
        set innerHTML(v) {}, offsetLeft: 10, offsetTop: 10, offsetWidth: 240, offsetHeight: 180};
    return e;
}
// Photos load after 1 ms, or as many as slow says for their number, or never if they're gone
const numberOf = (url) => url.split("/")[4];
globalThis.Image = function() {
    const e = el("img");
    let src;
    Object.defineProperty(e, "src", {get: () => src, set(url) {
        src = url;
        setTimeout(() => { const then = gone.has(numberOf(url)) ? e.onerror : e.onload; if (then) then(); }, slow[numberOf(url)] || 1);
    }});
    return e;
};
globalThis.LeBirdFx = {turn(box, img, by) {   // effects.js slides it in
    turns.push([numberOf(img.src), by]);
    box.children[box.children.findIndex((c) => c.tagName === "IMG")] = img;
    img.parent = box;
}};
globalThis.ResizeObserver = class { constructor(then) { this.then = then; } observe() { this.then(); } };
globalThis.fetch = (url) => { asked.push(url); return Promise.resolve({ok: true, json: () => Promise.resolve({photos: [
    {url: "https://x.test/photos/1/large.jpg", credit: "same photo, another size"},
    ...[2, 3, 4, 5].map((n) => ({url: `https://x.test/photos/${n}/medium.jpg`, large: `https://x.test/photos/${n}/large.jpg`,
                                 credit: `© P${n}`, page: `https://inat.test/photos/${n}`}))]})}); };
const always = [];   // what's on the page with its arrows always there
globalThis.document = {currentScript: {dataset: {url: "/species/SCI/photos/"}}, createElement: el, querySelectorAll: () => always,
                       addEventListener(type, f) { (listeners[type] = listeners[type] || []).push(f); }};
const fire = (type, ev) => (listeners[type] || []).forEach((f) => f(ev));
const wait = (ms) => new Promise((done) => setTimeout(done, ms));
const card = el("div"), box = el("span"), img = el("img"), credit = el("span");
card.className = "tile species-card"; card.dataset = {sci: "Zenaida macroura", common: "Mourning Dove"};
box.className = "tile-photo"; credit.className = "tile-credit"; credit.textContent = "© P1";
img.src = "https://x.test/photos/1/medium.jpg";
box.append(img, credit); card.append(box);
const other = el("p"), words = (e) => e.children.map((c) => c.textContent === undefined ? c : c.textContent).join("");
// What a card shows: its photo's number, whose it is, and the count
const seen = () => [numberOf(box.querySelector("img").src), credit.textContent, card.querySelector(".card-photo-count").textContent];
const press = (which, on) => fire("click", {target: (on || card).querySelector(".card-photo-" + which)});
%(page)s
%(script)s
(async () => { %(scenario)s })().then((out) => process.stdout.write(JSON.stringify(out)),
                                      (err) => { console.error(err); process.exit(1); });
"""


# A bird's own page: its large photo, with its credit below
FIGURE = """
const figure = el("figure"), frame = el("div"), large = el("img"), below = el("figcaption"), who = el("a");
figure.className = "species-figure"; figure.dataset = {sci: "Zenaida macroura", common: "Mourning Dove"};
frame.className = "species-photo"; below.className = "photo-credit"; who.textContent = "© P1";
Object.assign(large, {src: "https://x.test/photos/1/large.jpg", sizes: "55vw", complete: true, naturalWidth: 1024});
frame.append(large); below.append("Photo: ", who, ", iNaturalist"); figure.append(frame, below);
always.push(figure);
"""


class CardPhotosScriptTests(SimpleTestCase):
    def run_js(self, scenario, page=""):
        script = Path(finders.find("js/card-photos.js")).read_text(encoding="utf-8")
        return run_node(self, CARD_PHOTOS.replace("%(page)s", page).replace("%(script)s", script).replace("%(scenario)s", scenario))

    def test_resting_on_a_card_asks_once_and_the_arrows_step_through_four(self):
        out = self.run_js("""
            fire("pointerover", {pointerType: "mouse", target: img}); await wait(450);
            const out = [asked.slice(), card.classes.has("has-photos"), card.querySelector(".card-photo-next").attrs["aria-label"], seen()];
            for (let i = 0; i < 4; i++) { press("next"); await wait(40); out.push(seen()); }
            press("prev"); await wait(40); out.push(seen());
            out.push(asked.length, turns);
            return out;
        """)
        self.assertEqual(out, [
            ["/species/Zenaida%20macroura/photos/"], True, "Next photo of Mourning Dove", ["1", "\u00a9 P1", "1 of 4"],
            # The card's own photo isn't shown twice, and there are four at most
            ["2", "\u00a9 P2", "2 of 4"], ["3", "\u00a9 P3", "3 of 4"], ["4", "\u00a9 P4", "4 of 4"], ["1", "\u00a9 P1", "1 of 4"],
            ["4", "\u00a9 P4", "4 of 4"], 1,
            # Each from the side pressed, round the ends too
            [["2", 1], ["3", 1], ["4", 1], ["1", 1], ["4", -1]]])

    def test_pressing_quickly_shows_only_the_last_photo_asked_for(self):
        self.assertEqual(self.run_js("""
            fire("pointerover", {pointerType: "mouse", target: img}); await wait(450);
            slow[2] = 60;
            press("next"); await wait(5); press("next"); await wait(100);
            return [seen(), turns];
        """), [["3", "\u00a9 P3", "3 of 4"], [["3", 1]]])

    def test_a_photo_on_its_way_marks_the_old_one_busy(self):
        # .busy-zone in birdlens.css shows it, after 2.5 s
        self.assertEqual(self.run_js("""
            fire("pointerover", {pointerType: "mouse", target: img}); await wait(450);
            slow[2] = slow[3] = 60; gone.add("3");
            const busy = () => [box.classes.has("busy-zone"), box.attrs["aria-busy"] || "", seen()[0]], out = [busy()];
            press("next"); await wait(20); out.push(busy()); await wait(80); out.push(busy());
            press("next"); await wait(20); out.push(busy()); await wait(80); out.push(busy());
            return out;
        """), [[True, "", "1"], [True, "true", "1"], [True, "", "2"], [True, "true", "2"], [True, "", "2"]])

    def test_a_photo_thats_gone_is_left_out(self):
        self.assertEqual(self.run_js("""
            fire("pointerover", {pointerType: "mouse", target: img}); await wait(450);
            gone.add("2");
            press("next"); await wait(40); const out = [seen()];
            press("next"); await wait(40); out.push(seen());
            return out;
        """), [["1", "\u00a9 P1", "1 of 3"], ["3", "\u00a9 P3", "2 of 3"]])

    def test_a_credit_goes_over_the_photo_where_the_first_had_none(self):
        self.assertEqual(self.run_js("""
            box.children = [img];
            fire("pointerover", {pointerType: "mouse", target: img}); await wait(450);
            press("next"); await wait(40);
            return box.children.map((c) => c.className || c.tagName);
        """), ["IMG", "tile-credit"])

    def test_a_birds_own_page_has_them_from_the_start_larger_and_with_links(self):
        out = self.run_js("""
            await wait(20);
            const showing = () => frame.querySelector("img"), out = [asked.length, figure.classes.has("has-photos"), words(below)];
            press("next", figure); await wait(40);
            const link = below.children[1];
            out.push([showing().src, showing().srcset, showing().sizes], words(below), [link.href, link.target, link.rel], frame.style.backgroundImage);
            press("prev", figure); await wait(40);
            out.push(showing().src, words(below), below.children[1] === who);
            return out;
        """, FIGURE)
        self.assertEqual(out, [
            1, True, "Photo: \u00a9 P1, iNaturalist",
            ["https://x.test/photos/2/large.jpg", "https://x.test/photos/2/medium.jpg 500w, https://x.test/photos/2/large.jpg 1024w", "55vw"],
            "Photo: \u00a9 P2, iNaturalist", ["https://inat.test/photos/2", "_blank", "noopener"], "none",
            "https://x.test/photos/1/large.jpg", "Photo: \u00a9 P1, iNaturalist", True])

    def test_a_pointer_only_passing_over_asks_for_nothing(self):
        self.assertEqual(self.run_js("""
            fire("pointerover", {pointerType: "mouse", target: img}); await wait(100);
            fire("pointerover", {pointerType: "mouse", target: other}); await wait(450);
            fire("pointerover", {pointerType: "touch", target: img}); await wait(450);
            return [asked.length, card.classes.has("has-photos")];
        """), [0, False])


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
