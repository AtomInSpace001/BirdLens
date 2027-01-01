"""Every main page in a real browser, at phone and desktop widths.

The other tests read the stylesheet and the page markup as text. These open
the pages in Chromium (through Playwright) and check what a person would see:

- no script errors, and none of LeBird's own files failing to load
- the stylesheet is applied: its page colour and fonts are in use
- nothing is wider than the screen
- every fold opens and closes, changes only its own label, and any menu it
  opens stays inside the window
- the section bar's links land with their section in view, not under the
  header or the bar, and the bar never sits on the header
- on some pages, their own parts: a card's list strip is as wide as the
  card, a clicked map shape keeps no outline and opens its popup, the place
  map switches between trails and aerial, Back from a bird's migration
  map leads back the way you came, the sound quiz's Next goes back up to
  the new question, a bird's photos step through with their credits, and a
  bird can be looked up to compare it with another
- LeBird's tours light the part they're about at every stop, with their card
  in sight beside it, and end, close and go on from page to page as they
  should

The pages get the same stand-in data as the other tests, and the browser may
only ask the test server: map tiles and every other outside address are
blocked. With PAGE_CHECK_SHOTS set to a folder, each page's screenshot is
saved there for a person to look at (CI keeps them with each run).

Needs Playwright (requirements-dev.txt) and a browser: Playwright's own
Chromium (`python -m playwright install chromium`), or else Google Chrome.
Without them the tests are skipped, unless PAGE_CHECKS_REQUIRED is set, as it
is in CI's page check job.
"""
import os
import re
import select
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path
from unittest import SkipTest, mock
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

import requests
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.servers.basehttp import WSGIServer
from django.test import override_settings
from django.test.testcases import LiveServerThread, QuietWSGIRequestHandler
from django.urls import reverse

from birds import guide
from birds.models import QuizClue, QuizMixUp
from photo_id.tests.helpers import write_folder
from users.models import Trip, UserBird
from users.tests.test_accounts import make_user
from users.tests.test_trip_page import plan

from .helpers import PLACE_PROFILE, StubbedSourcesMixin, ebird_record, inat_result
from .test_migration_overview import ALL_PATHS, SHARES
from .test_species_detail import HAWK_DAY, SOUNDS, SQUARES, WIKI, YEAR, named

try:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright
except ImportError:   # not installed: the tests skip, or fail in CI
    sync_playwright = None

WIDTHS = {"phone": {"width": 390, "height": 844}, "desktop": {"width": 1400, "height": 900}}
CLICK_MS = 5000
REQUIRED = bool(os.environ.get("PAGE_CHECKS_REQUIRED"))
SHOTS = os.environ.get("PAGE_CHECK_SHOTS")

SWAN = ("Cygnus olor", "Mute Swan")
ROBIN = ("Turdus migratorius", "American Robin")
MALLARD = ("Anas platyrhynchos", "Mallard")
HAWK = ("Accipiter cooperii", "Cooper's Hawk")
CAPE_MAY = {"lat": "38.935", "lon": "-74.906", "display_name": "Cape May, New Jersey", "radius": "10"}
HOTSPOT = {"locId": "L2", "locName": "Higbee Beach", "lat": 38.96, "lng": -74.96, "numSpeciesAllTime": 300}
# Where nearby's hotspots: five, so the list folds after three, with two
# birds of a Want to see list reported at the first
SPOTS = {f"L{n}": f"Spot {n}" for n in range(1, 6)}
NAMED = {k: v for n, (loc, name) in enumerate(SPOTS.items()) for k, v in named(loc, name, east_km=2 + n).items()}
RATES = {loc: {"checklists": 100, "detections": 40 - 5 * n} for n, loc in enumerate(SPOTS)}
RATES_AT = ({loc: 100 for loc in SPOTS}, {("L1", "Willet"): 50, ("L1", "Sanderling"): 35})
# Five parks with points, so About this place has a "Show all" and pins on its map
LANDS = [{"name": f"Park {n}", "type": "State park", "restricted": False, "state": "NJ", "checklists": None,
          "lat": 38.92 + n / 100, "lon": -74.92} for n in range(1, 6)]
PICTURE = '<svg xmlns="http://www.w3.org/2000/svg" width="60" height="40"><rect width="60" height="40" fill="gray"/></svg>'
HEADLINES = [{"title": f"Story {n} about shorebirds on the move", "link": f"https://example.org/{n}",
              "date": f"2026-12-{10 + n:02d}T12:00:00+00:00", "source": "Test Birds", "topic": "news"} for n in range(6)]

# In the page: whether the stylesheet's colour and fonts are what's in use
STYLE_JS = """async () => {
    await document.fonts.ready;
    const root = getComputedStyle(document.documentElement);
    const probe = document.createElement("div");
    probe.style.background = "var(--bg)";
    document.body.appendChild(probe);
    const bg = getComputedStyle(probe).backgroundColor;
    probe.remove();
    const sans = root.getPropertyValue("--sans").trim();
    const first = sans.split(",")[0].trim();
    return {
        sheet: [...document.styleSheets].some(s => (s.href || "").includes("/css/birdlens")),
        bg, bodyBg: getComputedStyle(document.body).backgroundColor, sans,
        bodyFont: getComputedStyle(document.body).fontFamily,
        fontLoaded: !!first && document.fonts.check("16px " + first),
    };
}"""

# In the page: how far it is wider than the window, and the widest culprits
OVERFLOW_JS = """() => {
    const doc = document.documentElement, over = doc.scrollWidth - doc.clientWidth;
    if (over <= 1) return {over, culprits: []};
    // Inside a row that scrolls or clips sideways, an element can't widen the page
    const contained = el => {
        for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
            if (getComputedStyle(p).overflowX !== "visible") return true;
        }
        return false;
    };
    const culprits = [];
    for (const el of document.body.querySelectorAll("*")) {
        const r = el.getBoundingClientRect();
        if (r.width && r.right > doc.clientWidth + 1 && el.getClientRects().length && !contained(el)) {
            const name = el.tagName.toLowerCase() + (el.id ? "#" + el.id : "") +
                (el.classList.length ? "." + [...el.classList].join(".") : "");
            culprits.push(name + " (to " + Math.round(r.right) + "px)");
        }
    }
    return {over, culprits: culprits.slice(0, 5)};
}"""

# In the page: number every fold (a <details> or a button with aria-expanded) once
MARK_FOLDS_JS = """() => {
    const folds = [...document.querySelectorAll("details > summary, button[aria-expanded]")];
    folds.forEach((el, i) => { el.dataset.pc = i; });
    return folds.length;
}"""

# In the page: each numbered fold's label, whether it's open, shown, and in the header
FOLDS_JS = """() => [...document.querySelectorAll("[data-pc]")].map(el => ({
    i: +el.dataset.pc,
    text: el.innerText.trim().replace(/\\s+/g, " ") || el.getAttribute("aria-label") || "",
    open: el.tagName === "SUMMARY" ? el.parentElement.open : el.getAttribute("aria-expanded") === "true",
    // Not inside a closed fold, whose contents keep a box but aren't drawn
    shown: el.checkVisibility({visibilityProperty: true}),
    header: !!el.closest(".site-nav"),
    dialog: el.getAttribute("aria-haspopup") === "dialog",
}))"""

# In the page: any pop-up (absolutely placed) part of an open fold that leaves the
# window, or that something else is drawn over
MENU_JS = """(i) => {
    const el = document.querySelector('[data-pc="' + i + '"]');
    const parts = el.tagName === "SUMMARY"
        ? [...el.parentElement.children].filter(k => k !== el)
        : (el.getAttribute("aria-controls") || "").split(/\\s+/).map(id => id && document.getElementById(id)).filter(Boolean);
    const out = [], w = document.documentElement.clientWidth, h = window.innerHeight;
    const name = p => p.id ? "#" + p.id : p.tagName.toLowerCase() + (p.classList.length ? "." + [...p.classList].join(".") : "");
    for (const part of parts) {
        for (const p of [part, ...part.querySelectorAll("*")]) {
            const pos = getComputedStyle(p).position;
            if ((pos === "absolute" || pos === "fixed") && p.getClientRects().length) {
                const r = p.getBoundingClientRect();
                if (r.width && (r.left < -1 || r.right > w + 1)) {
                    out.push("leaves the window: " + name(p) + " runs from " + Math.round(r.left) + " to " + Math.round(r.right) + "px");
                }
                // Points across it, inside the window: each must show the pop-up itself
                // (or what holds it); small marks such as an icon's lines are left alone
                const covers = new Set();
                if (r.width < 24 || r.height < 24) continue;
                for (const fx of [0.1, 0.5, 0.9]) {
                    for (const fy of [0.1, 0.5, 0.9]) {
                        const x = r.left + r.width * fx, y = r.top + r.height * fy;
                        if (x < 0 || x >= w || y < 0 || y >= h) continue;
                        const top = document.elementFromPoint(x, y);
                        if (top && !p.contains(top) && !top.contains(p)) {
                            const box = top.closest("[id], [class]") || top;
                            covers.add(name(box));
                        }
                    }
                }
                if (covers.size) out.push("is drawn over: " + name(p) + " is covered by " + [...covers].join(", "));
            }
        }
    }
    return out;
}"""

# In the page: after a jump, is the section's heading clear of the header and the bar?
LANDED_JS = """(hash) => {
    const target = document.getElementById(hash.slice(1));
    const heading = target.querySelector("h2, h3") || target;
    const nav = document.querySelector(".section-nav").getBoundingClientRect();
    const inner = document.querySelector(".site-nav-inner");
    const head = inner ? inner.getBoundingClientRect() : {bottom: 0};
    const links = [...document.querySelectorAll(".section-nav a")].map(a => a.getAttribute("href"));
    const lit = document.querySelector('.section-nav a[aria-current="true"]');
    const doc = document.documentElement;
    return {
        top: Math.round(heading.getBoundingClientRect().top),
        covers: Math.round(Math.max(nav.bottom, head.bottom)),
        lit: lit ? lit.getAttribute("href") : null, links,
        atEnd: window.innerHeight + window.scrollY >= doc.scrollHeight - 2,
    };
}"""

# In the page: whether the section bar sits clear of the header
CLEAR_JS = """() => {
    const nav = document.querySelector(".section-nav").getBoundingClientRect();
    const inner = document.querySelector(".site-nav-inner");
    return {navTop: Math.round(nav.top), headBottom: inner ? Math.round(inner.getBoundingClientRect().bottom) : 0};
}"""


# A card's list strip, hovered: how far it sticks out past the card on each side
# (the strip, and the colours behind it), and how visible the card's photo tag still is
STRIP_JS = """(card) => {
    const strip = card.querySelector(".tile-more");
    const c = card.getBoundingClientRect(), s = strip.getBoundingClientRect();
    const back = getComputedStyle(strip, "::before");
    const mark = card.querySelector(".tile-mark");
    const visible = (el) => el && el.checkVisibility({visibilityProperty: true});
    return {left: c.left - s.left, right: s.right - c.right,
            backLeft: -parseFloat(back.left), backRight: -parseFloat(back.right),
            open: getComputedStyle(strip).visibility === "visible" && s.height > 20,
            mark: visible(mark) ? parseFloat(getComputedStyle(mark).opacity) : null};
}"""

# In the page: what LeBird's tour is showing, and where; nothing while its card is away or sliding in,
# LeBird is on the way, or the part is still loading
TOUR_JS = """() => {
    const card = document.querySelector(".tour:not(.is-over) .tour-card:not(.is-away)");
    // (with less motion, a moved part is still seen where it was until the next frame is drawn)
    if (!card || card.getAnimations().length || document.querySelector(".tour-bird").getAnimations().length ||
        document.querySelector(".tour-bird.is-flying, .tour-note.waiting, .tour [aria-busy='true']")) return null;
    const box = (el) => { const r = el.getBoundingClientRect(); return {x: r.left, y: r.top, w: r.width, h: r.height}; };
    const text = (name) => card.querySelector(".tour-" + name).textContent, lit = document.querySelector(".tour-lit");
    const next = card.querySelector(".tour-next");
    // What would still answer to a press, though the rest of the page is dimmed
    const loose = [...document.querySelectorAll("a[href], button, input, select, summary")].filter((el) =>
        !el.closest(".tour-lit, .tour-card") && el.checkVisibility() && getComputedStyle(el).pointerEvents !== "none");
    return {title: text("title"), count: text("count"), note: text("note"), next: next.hidden ? "" : next.textContent,
            focused: card.contains(document.activeElement), loose: loose.map((el) => el.innerText || el.id || el.className).slice(0, 5),
            works: !!lit && getComputedStyle(lit).pointerEvents !== "none",
            card: box(card), bird: box(document.querySelector(".tour-bird")), lit: lit && box(lit), w: innerWidth, h: innerHeight};
}"""

# The focused element, if it shows an outline: what it is
OUTLINE_JS = """() => {
    const el = document.activeElement;
    if (!el || el === document.body) return "";
    const s = getComputedStyle(el);
    return s.outlineStyle !== "none" && parseFloat(s.outlineWidth) > 0
        ? el.tagName.toLowerCase() + " (" + (el.getAttribute("class") || "") + ")" : "";
}"""


def outside_service(url, *args, **kwargs):
    """Stands in for every outside service the server asks: eBird's hotspots
    for the map, and a dropped connection for anything else, which the pages
    handle quietly."""
    if "ref/hotspot/geo" in url:
        response = mock.Mock(status_code=200, ok=True, headers={})
        response.json.return_value = [HOTSPOT]
        response.raise_for_status.return_value = None
        return response
    raise requests.ConnectionError("Page checks don't reach outside services")


class NoIdleConnections(QuietWSGIRequestHandler):
    """Chrome now and then opens a spare connection and says nothing on it. With one request at a time
    the page itself then waited behind it, for half a minute, so a silent one is let go."""
    def handle(self):
        if select.select([self.connection], [], [], 2)[0]:
            super().handle()


class OneRequestAtATime(LiveServerThread):
    """Answers the browser one request at a time. Every request uses the
    test's one SQLite connection, and two at once (a signed-in page asks for
    its parts together, each reading the session) can trip over each other."""

    def _create_server(self, connections_override=None):
        return WSGIServer((self.host, self.port), NoIdleConnections, allow_reuse_address=False)


def why(error):
    """The useful part of a failed click: what was in the way, if anything."""
    lines = str(error).splitlines()
    return next((line.strip() for line in lines if "intercepts pointer events" in line), lines[0])


class PageChecks(StubbedSourcesMixin, StaticLiveServerTestCase):
    host = "localhost"   # a secure context, as the real site is
    server_thread_class = OneRequestAtATime
    ebird_records = [ebird_record(*SWAN), ebird_record(*ROBIN, days_ago=3), ebird_record(*MALLARD, days_ago=1)]
    inat_all = [inat_result(*SWAN, count=200, taxon_id=11), inat_result(*ROBIN, count=150, taxon_id=12),
                inat_result(*MALLARD, count=120, taxon_id=13), inat_result(*HAWK, count=30, taxon_id=14)]
    inat_season = [inat_result(*SWAN, count=80, taxon_id=11), inat_result(*MALLARD, count=40, taxon_id=13)]
    sounds = SOUNDS
    # Two photos of each bird: photo 1200 is the first of bird number 12
    photo_taxa = {SWAN[1]: 11, ROBIN[1]: 12, MALLARD[1]: 13, HAWK[1]: 14}
    photo_lists = {taxon: [{"photo_url": f"https://static.inaturalist.org/photos/{taxon}0{n}/medium.jpg",
                            "photo_credit": "(c) Ann Lee, some rights reserved (CC BY-NC)"} for n in range(2)]
                   for taxon in photo_taxa.values()}
    wiki_sections = WIKI
    local_year = YEAR
    national_year = YEAR
    time_of_day = HAWK_DAY
    local_squares = SQUARES
    species_code = "coohaw"
    hotspot_rates = RATES
    named_hotspots = NAMED
    rates_at = RATES_AT
    taxonomy = {"Cooper's Hawk": HAWK[0]}
    all_paths = ALL_PATHS
    national_shares = SHARES

    @classmethod
    def setUpClass(cls):
        if sync_playwright is None:
            if REQUIRED:
                raise RuntimeError("Playwright is required for the page checks: pip install -r requirements-dev.txt")
            raise SkipTest("Playwright isn't installed, so pages can't be checked in a browser.")
        # Playwright's driver keeps an event loop in this thread, which makes
        # Django refuse database calls unless told it's safe; here it is.
        cls._async_unsafe = os.environ.get("DJANGO_ALLOW_ASYNC_UNSAFE")
        os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
        cls._playwright = sync_playwright().start()
        try:
            cls.browser = cls._launch()
        except BaseException:
            cls._playwright.stop()
            raise
        super().setUpClass()

    @classmethod
    def _launch(cls):
        try:
            return cls._playwright.chromium.launch()
        except PlaywrightError:
            if REQUIRED:
                raise
        try:
            return cls._playwright.chromium.launch(channel="chrome")
        except PlaywrightError:
            raise SkipTest("No browser for the page checks: run `python -m playwright install chromium`.") from None

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls.browser.close()
        cls._playwright.stop()
        if cls._async_unsafe is None:
            os.environ.pop("DJANGO_ALLOW_ASYNC_UNSAFE", None)
        else:
            os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = cls._async_unsafe

    def setUp(self):
        super().setUp()
        for target, kwargs in (("core.lookups.requests.get", {"side_effect": outside_service}),
                               ("users.views.build_plan", {"return_value": plan()}),
                               ("birds.views.get_headlines", {"return_value": HEADLINES})):
            patcher = mock.patch(target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    # ── The pages ────────────────────────────────────────────────────────────

    def test_home(self):
        self.check_page("home", reverse("birds:home"))

    def test_results(self):
        # Signed in, with a trip coming up: Add to trip is a menu of trips
        user = make_user()
        soon = date.today() + timedelta(days=20)
        Trip.objects.plan(user, "Cape May, New Jersey", 38.935, -74.906, 10, soon, soon + timedelta(days=1))
        # A bird on the Want to see list, so its card has a tag on its photo
        UserBird.objects.create(user=user, scientific_name=SWAN[0], common_name=SWAN[1], saved=True)
        self.mocks["get_place_profile"].return_value = {**PLACE_PROFILE, "public_lands": LANDS}
        self.check_page("results", reverse("birds:results"), {**CAPE_MAY, "target_date": soon.isoformat(), "radius": "5"},
                        user=user,
                        shows=["Your search", "Add to trip", "Show all 5", "Trails and the view from above"],
                        extra=lambda page: self.strip_problems(page, ".tile") + self.place_map_problems(page))

    def test_a_bird(self):
        user = make_user()
        for sci, common in (("Tringa semipalmata", "Willet"), ("Calidris alba", "Sanderling")):
            UserBird.objects.create(user=user, scientific_name=sci, common_name=common, saved=True)
        self.stub_bird_photos()
        self.check_page("bird", reverse("birds:species_detail", args=[HAWK[0]]),
                        {**CAPE_MAY, "common_name": HAWK[1], "target_date": "2026-09-14"}, user=user,
                        shows=["Also on your Want to see list: Willet 50%, Sanderling 35%", "Show all 5", "In the field"],
                        extra=lambda page: self.photo_problems(page) + self.map_click_problems(page))

    def stub_bird_photos(self):
        """The photos a bird's arrows step through: the two of photo_lists."""
        taxa = {sci: self.photo_taxa[common] for sci, common in (SWAN, MALLARD, HAWK)}
        for target, kwargs in (("inat_taxa", {"return_value": taxa}),
                               ("get_bird_photos", {"side_effect": self.photo_lists.get})):
            patcher = mock.patch(f"birds.views.{target}", **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def show_photos(self, page):
        """From here on iNaturalist's photos load, each a gray picture."""
        page.route("https://static.inaturalist.org/**", lambda route: route.fulfill(content_type="image/svg+xml", body=PICTURE))

    def photo_problems(self, page):
        """The bird's photo has its arrows without a pointer resting on it, and each photo its own credit."""
        self.show_photos(page)
        figure = page.locator(".species-figure")
        figure.scroll_into_view_if_needed()
        figure.locator(".card-photo-next").click(timeout=CLICK_MS)
        figure.locator("img[src*='/1400/']").wait_for(timeout=CLICK_MS)
        shown = {"count": figure.locator(".card-photo-count").inner_text(), "photos in it": figure.locator("img").count(),
                 "credit's link": figure.locator(".photo-credit a").get_attribute("href")}
        # The page's own photo, number 14, and then its two others
        wanted = {"count": "2 of 3", "photos in it": 1, "credit's link": "https://www.inaturalist.org/photos/1400"}
        return [] if shown == wanted else [f"After a press on its arrow the bird's photo has {shown}"]

    def test_comparing_two_birds(self):
        self.stub_bird_photos()
        self.check_page("compare", reverse("birds:compare", args=[SWAN[0], MALLARD[0]]), CAPE_MAY,
                        shows=["Mute Swan or Mallard?", "Listen", "Where to look", "Compare Mute Swan with another bird"],
                        extra=self.compare_problems)

    def test_looking_up_a_bird_to_compare(self):
        self.stub_bird_photos()
        self.check_page("bird-look-alikes", reverse("birds:species_detail", args=[SWAN[0]]), CAPE_MAY,
                        shows=["Look-alikes", "Compare Mute Swan with another bird"], extra=self.compare_search_problems)

    def compare_search_problems(self, page):
        """The birds that match a name open in sight under the box, and the keyboard reaches them."""
        page.locator("#compare-q").scroll_into_view_if_needed()   # at the foot of the window
        page.locator("#compare-q").press_sequentially("mall")
        page.locator("#compare-matches a").first.wait_for(state="visible", timeout=CLICK_MS)
        page.wait_for_timeout(200)
        problems, seen, view = [], page.locator("#compare-matches").bounding_box(), page.viewport_size
        if seen["x"] < 0 or seen["x"] + seen["width"] > view["width"] or seen["y"] < 0 or seen["y"] + seen["height"] > view["height"]:
            problems.append(f"The birds that match open out of sight: {seen}")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        try:
            page.wait_for_url(lambda url: "/species/compare/" in url, timeout=CLICK_MS)
        except PlaywrightError:
            return problems + [f"Choosing a bird that matches stays on {page.url}"]
        title = page.locator("h1").inner_text()
        if title != "Mute Swan or Mallard?" or "lat=" not in page.url:
            problems.append(f"Choosing Mallard opens '{title}' at {page.url}")
        return problems

    def compare_problems(self, page):
        """The photos stay side by side and step apart from each other; playing one bird's
        recording stops the other's."""
        problems = []
        sides = [page.locator(f".compare-bird >> nth={i}") for i in range(2)]
        for side in sides:   # on phones too, with no pointer to rest
            side.locator(".card-photo-count").wait_for(state="visible", timeout=CLICK_MS)
        a, b = (side.bounding_box() for side in sides)
        if abs(a["y"] - b["y"]) > 1 or b["x"] < a["x"] + a["width"]:
            problems.append(f"The two birds aren't side by side: {a}, {b}")
        self.show_photos(page)
        sides[1].locator(".card-photo-next").click(timeout=CLICK_MS)
        page.wait_for_timeout(300)
        counts = [side.locator(".card-photo-count").inner_text() for side in sides]
        if counts != ["1 of 2", "2 of 2"]:
            problems.append(f"After one press on the second bird's arrow the photos read {counts}")
        stopped = page.evaluate("""() => {
            const [a, b] = document.querySelectorAll("#compare-sounds audio");
            let paused = false;
            a.pause = () => { paused = true; };
            b.dispatchEvent(new Event("play"));
            return paused;
        }""")
        if not stopped:
            problems.append("Playing one bird's recording doesn't stop the other's")
        return problems

    def test_back_links(self):
        """Every way into a page with a Back link: Back leads to the page before, says
        where that is, never returns to a sign-in page, never loops, and still leads
        somewhere in a tab with no history."""
        self.mocks["has_migration_data"].return_value = True
        user = make_user()
        trip = Trip.objects.plan(user, "Cape May, New Jersey", 38.935, -74.906, 10, date(2027, 5, 14), date(2027, 5, 16))
        here = {**CAPE_MAY, "target_date": "2027-05-14"}
        bird = reverse("birds:species_detail", args=[HAWK[0]])
        bird_here = f"{bird}?{urlencode(here)}"
        results = f"{reverse('birds:results')}?{urlencode(here)}"
        migration = reverse("birds:species_migration", args=[HAWK[0]])
        sounds_here = f"{reverse('birds:ear_training')}?{urlencode(here)}"
        sight_here = f"{reverse('birds:sight_quiz')}?{urlencode(here)}"
        birds, hotspot_map, account = reverse("birds:bird_index"), reverse("birds:map"), reverse("users:account")
        overview, learn = f"{reverse('birds:migration')}?week=17", reverse("birds:learn")
        open_map = ("click", "a:text-is('Open its migration map')")
        # By their names on the US list, which Compare goes by
        bird_now, other_bird = (reverse("birds:species_detail", args=[sci]) for sci in ("Astur cooperii", "Accipiter striatus"))
        compare = reverse("birds:compare", args=["Astur cooperii", "Accipiter striatus"])
        BACK = "back"
        routes = [
            # (what, the pages and clicks, where Back must end, what each Back must say)
            ("Birds, a bird", [birds, bird, BACK], birds, ["Back to Birds"]),
            ("Birds, a bird, its migration map", [birds, bird, open_map, BACK, BACK], birds, [f"Back to {HAWK[1]}", "Back to Birds"]),
            ("Birds, a migration map", [birds, migration, BACK], birds, ["Back to Birds"]),
            ("Results, a bird", [results, bird_here, BACK], results, ["Back to birds near Cape May, New Jersey"]),
            ("Results, a bird, its migration map", [results, bird_here, open_map, BACK, BACK], results,
             [f"Back to {HAWK[1]}", "Back to birds near Cape May, New Jersey"]),
            ("A trip, a bird", [trip.url, bird_here, BACK], trip.url, ["Back to your trip"]),
            ("Migration, a bird's map", [overview, f"{migration}?week=17", BACK], overview, ["Back to Migration"]),
            ("Migration, a bird", [overview, bird, BACK], overview, ["Back to Migration"]),
            ("Your account, a bird", [account, bird, BACK], account, ["Back to your account"]),
            ("The hotspot map, a bird", [hotspot_map, bird, BACK], hotspot_map, ["Back to the hotspot map"]),
            ("Photo ID, a bird", [reverse("photo_id:identify"), bird, BACK], reverse("photo_id:identify"), ["Back to Photo ID"]),
            ("A bird, a place picked on it", [birds, bird, bird_here, BACK, BACK], birds,
             [f"Back to {HAWK[1]}", "Back to Birds"]),
            ("Results, Sound ID", [results, sounds_here, BACK], results, ["Back to birds near Cape May, New Jersey"]),
            ("A bird, Sound ID", [bird_here, sounds_here, BACK], bird_here, [f"Back to {HAWK[1]}"]),
            ("Sound ID, a bird", [sounds_here, bird_here, BACK], sounds_here, ["Back to the sound quiz"]),
            ("Learn, Sound ID", [learn, reverse("birds:ear_training"), BACK], learn, ["All Learn guides"]),
            ("Sight ID, a bird", [sight_here, bird_here, BACK], sight_here, ["Back to the photo quiz"]),
            ("A trip, its sound quiz", [trip.url, ("click", "a:text-is('by sound')"), BACK], trip.url, ["Back to your trip"]),
            # From one quiz to the other, Back leads on to the birds, not round again
            ("Results, Sound ID, Sight ID", [results, sounds_here, ("click", "a:text-is('Quiz by sight instead')"), BACK],
             results, ["Back to birds near Cape May, New Jersey"]),
            ("A bird, Compare", [birds, bird_now, compare, BACK, BACK], birds, [f"Back to {HAWK[1]}", "Back to Birds"]),
            ("Compare, its other bird", [compare, other_bird, BACK], compare, ["Back to the comparison"]),
            ("Compare, straight in", [compare, BACK], bird_now, [f"Back to {HAWK[1]}"]),
            ("A trip's Your trips", [trip.url, BACK], account, ["Your trips"]),
            # No page before it, or none to go back to: its own link, and no loop
            ("A bird, straight in", [bird, BACK], hotspot_map, ["Back to the hotspot map"]),
            ("A migration map, straight in", [migration, BACK, BACK], hotspot_map,
             [f"Back to {HAWK[1]}", "Back to the hotspot map"]),
            ("A bird after signing in", [reverse("account_login"), bird, BACK], hotspot_map, ["Back to the hotspot map"]),
            ("A bird in a new tab", [birds, ("new tab", bird), BACK], hotspot_map, ["Back to the hotspot map"]),
        ]
        signed_out = {"A bird after signing in"}   # signed in, the sign-in page sends you on
        for name, steps, ends, labels in routes:
            with self.subTest(route=name):
                problems = self.walk(steps, ends, labels, None if name in signed_out else user)
                self.assertFalse(problems, f"{name}: " + "; ".join(problems))

    def walk(self, steps, ends, labels, user):
        """Opens each page as if by a link from the one before (a click for ("click",
        selector), a fresh tab for ("new tab", path)), and presses each Back."""
        self.finish_pages()
        context = self.browser.new_context(viewport=WIDTHS["desktop"], reduced_motion="reduce")
        self.addCleanup(self.finish_pages)
        if user:
            self.client.force_login(user)
            context.add_cookies([{"name": "sessionid", "value": self.client.cookies["sessionid"].value,
                                  "url": self.live_server_url}])
        own = self.live_server_url
        context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(own) else route.abort())
        page = context.new_page()
        went, said, problems = [], [], []
        for step in steps:
            if step == "back":
                link = page.locator("a.back-link").first
                said.append(link.inner_text().strip().lstrip("←").strip())
                before = page.url
                link.click(timeout=CLICK_MS)
                deadline = time.monotonic() + 5
                while page.url == before and time.monotonic() < deadline:
                    page.wait_for_timeout(50)
                if page.url == before:
                    problems.append(f"'{said[-1]}' did nothing")
                    break
            elif step[0] == "click":
                page.locator(step[1]).first.click(timeout=CLICK_MS)
            elif step[0] == "new tab":
                # Opened by a link into a tab of its own: no history to go back through
                with context.expect_page() as opened:
                    page.evaluate("(url) => window.open(url)", own + step[1])
                page = opened.value
            else:
                referer = page.url if page.url.startswith(own) else None
                page.goto(own + step, referer=referer)
            page.wait_for_load_state()
            went.append(page.url[len(own):])
        def where(url):
            parts = urlsplit(url)
            return parts.path, parse_qs(parts.query)
        if not problems and where(page.url[len(own):]) != where(ends):
            problems.append(f"ended on {went[-1]}, not {ends}")
        if said != labels[:len(said)] or len(said) != len(labels):
            problems.append(f"Back said {said}, not {labels}")
        if problems:
            problems.append("went " + " → ".join(went))
        return problems

    def test_sound_id(self):
        self.check_page("sound-id", reverse("birds:ear_training"))

    def test_the_sound_quiz(self):
        self.check_page("sound-quiz", reverse("birds:ear_training"),
                        {**CAPE_MAY, "target_date": date.today().isoformat()}, extra=self.quiz_problems)

    def quiz_problems(self, page):
        """Unlimited questions: after an answer, Next goes back up to the new question's recording,
        and Finish ends the round."""
        page.click(".quiz-length-chip[data-length='0']", timeout=CLICK_MS)
        page.click("#quiz-begin", timeout=CLICK_MS)
        page.click(".quiz-choice >> nth=0", timeout=CLICK_MS)
        page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
        page.click("#quiz-next", timeout=CLICK_MS)
        page.wait_for_timeout(300)
        after = page.evaluate("""() => ({top: document.getElementById("quiz-question").getBoundingClientRect().top,
                                         y: scrollY, most: document.documentElement.scrollHeight - innerHeight,
                                         focused: document.activeElement.id,
                                         count: document.getElementById("quiz-count").textContent})""")
        problems = []
        # At the top of the window, under the header, or as near as a short page lets it come
        if not (0 <= after["top"] <= 120 or (after["top"] >= 0 and after["y"] >= after["most"] - 1)):
            problems.append(f"After Next the question is {after['top']:.0f}px down the window, not back at its top")
        if after["focused"] != "quiz-prompt":
            problems.append(f"After Next the focus is on #{after['focused']}, not the question")
        if after["count"] != "Question 2":
            problems.append(f"Unlimited questions count as '{after['count']}'")
        page.click("#quiz-finish", timeout=CLICK_MS)
        if not page.inner_text("#quiz-result").endswith(" of 1."):   # one answered; the second not yet
            problems.append(f"Finish says '{page.inner_text('#quiz-result')}'")
        return problems

    def stub_taxa(self):
        """The photo quiz's birds have the numbers photo_lists goes by."""
        taxa = {sci: self.photo_taxa[common] for sci, common in (SWAN, ROBIN, MALLARD, HAWK)}
        patcher = mock.patch("birds.views.inat_taxa", return_value=taxa)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_photo_quiz(self):
        self.stub_taxa()
        self.check_page("photo-quiz", reverse("birds:sight_quiz"),
                        {**CAPE_MAY, "target_date": date.today().isoformat()}, extra=self.photo_quiz_problems)

    def photo_quiz_problems(self, page):
        """A question's photo has its credit and nothing that names the bird; a miss is remembered,
        comes back, and is first in the study list."""
        page.route("https://static.inaturalist.org/**", lambda route: route.fulfill(content_type="image/svg+xml", body=PICTURE))
        page.click(".quiz-length-chip[data-length='0']", timeout=CLICK_MS)
        page.click("#quiz-begin", timeout=CLICK_MS)
        look = """() => ({photo: document.querySelector("#quiz-photo img").src, credit: document.getElementById("quiz-credit").innerHTML})"""
        shown = page.evaluate(look)
        problems = []
        if "/large." not in shown["photo"] or "Ann Lee" not in shown["credit"]:
            problems.append(f"The question shows {shown['photo']} with the credit '{shown['credit']}'")
        if "<a" in shown["credit"]:
            problems.append("The question's credit links to the photo's page, which names the bird")
        # A wrong answer: the photo's number says which bird it is
        bird = next(name for name, taxon in self.photo_taxa.items() if f"/{taxon}0" in shown["photo"])
        page.click(f".quiz-choice:not(:text-is(\"{bird}\")) >> nth=0", timeout=CLICK_MS)
        if bird not in page.inner_text(".quiz-verdict"):
            problems.append(f"After a miss it says '{page.inner_text('.quiz-verdict')}', not {bird}")
        for _ in range(3):
            page.click("#quiz-next", timeout=CLICK_MS)
            page.click(".quiz-choice >> nth=0", timeout=CLICK_MS)
        page.click("#quiz-next", timeout=CLICK_MS)
        back = page.evaluate(look)["photo"]
        if f"/{self.photo_taxa[bird]}0" not in back:
            problems.append(f"The bird missed didn't come back after three others: {back}")
        page.click("#quiz-finish", timeout=CLICK_MS)
        first = page.locator(".study-bird >> nth=0")
        if "is-missed" not in (first.get_attribute("class") or "") or not first.locator(".study-photos img").count():
            problems.append("The study list doesn't start with a bird missed, with its photos")
        # The totals have the answers so far, one for each photo however often it came up
        self.settle(page)
        totals = {c.page: c.asked for c in QuizClue.objects.filter(kind="sight")}
        if not totals or set(totals.values()) != {1} or not QuizMixUp.objects.exists():
            problems.append(f"After the round the totals have {totals}, and {QuizMixUp.objects.count()} mix-ups")
        QuizClue.objects.all().delete()
        QuizMixUp.objects.all().delete()
        kept = page.evaluate("""() => Object.keys(JSON.parse(localStorage.getItem("lebird-sight-memory")) || {}).length""")
        if kept != 4:
            problems.append(f"The browser remembers {kept} birds, not the 4 asked about")
        return problems

    def test_the_photo_quiz_for_a_trip(self):
        self.stub_taxa()
        user = make_user()
        trip = Trip.objects.plan(user, "Cape May, New Jersey", 38.935, -74.906, 10, date(2027, 5, 14), date(2027, 5, 16))
        self.check_page("photo-quiz-trip", reverse("birds:sight_quiz"), {"trip": trip.pk}, user=user,
                        shows=["Learn the birds of your trip to Cape May, New Jersey by sight", "on your trip"])

    def test_sound_id_for_a_region(self):
        self.check_page("sound-id-region", reverse("birds:ear_training"),
                        {**CAPE_MAY, "target_date": date.today().isoformat(), "radius": "100", "from": "learn"},
                        shows=["within 100 miles", "Change place"])

    def test_hotspot_map(self):
        self.check_page("map", reverse("birds:map"), {"lat": CAPE_MAY["lat"], "lon": CAPE_MAY["lon"]})

    def test_birds(self):
        self.check_page("birds", reverse("birds:bird_index"))

    def test_migration(self):
        self.check_page("migration", reverse("birds:migration"))

    def test_learn(self):
        self.check_page("learn", reverse("birds:learn"))

    def test_photo_id(self):
        self.check_page("photo-id", reverse("photo_id:identify"))

    def test_account(self):
        user = make_user()
        Trip.objects.plan(user, "Cape May, New Jersey", 38.935, -74.906, 10, date(2027, 5, 14), date(2027, 5, 16))
        self.check_page("account", reverse("users:account"), user=user)

    def test_a_trip(self):
        user = make_user()
        trip = Trip.objects.plan(user, "Cape May, New Jersey", 38.935, -74.906, 10, date(2027, 5, 14), date(2027, 5, 16))
        # Before the trip, a bird can be marked as found already
        self.check_page("trip", trip.url, user=user,
                        extra=lambda page: self.strip_problems(page, ".trip-bird", shows="Mark as found"))

    # ── LeBird's tours (birds/guide.py) ──────────────────────────────────────

    def test_the_guide_page(self):
        self.check_page("guide", reverse("birds:guide"), shows=[task.title for task in guide.TASKS], extra=self.show_me_problems)

    def show_me_problems(self, page):
        """The guide's Show me goes to the part it's about, wherever that is."""
        page.click("#how-trip .how-go a", timeout=CLICK_MS)
        problems, seen = self.tour_walk(page)
        titles = [stop["title"] for stop in seen]
        return problems if titles == ["Keep it as a trip"] else problems + [f"Keep a trip shows {titles}"]

    def test_the_whole_tour(self):
        self.check_tour(self.outing_problems)

    def outing_problems(self, page):
        """From the invitation to the last card, with everything moving as it does for most people; then
        Back to a page before, and closed."""
        page.emulate_media(reduced_motion="no-preference")
        page.goto(self.live_server_url)
        page.click("#tour-invite a", timeout=CLICK_MS)
        problems, seen = self.tour_walk(page)
        titles, wanted = [stop["title"] for stop in seen], [stop.title for stop in guide.TOURS["outing"]] + [guide.END["title"]]
        if titles != wanted:
            return problems + [f"The tour goes {titles}"]
        if seen[2]["count"] != f"3 of {len(guide.TOURS['outing'])}":
            problems.append(f"The third card says '{seen[2]['count']}'")
        # Along the bottom of a phone the card keeps its height, so its buttons stay under the thumb
        heights = {round(stop["card"]["h"]) for stop in seen[:-1]}
        if page.viewport_size["width"] < 700 and len(heights) > 1:
            problems.append(f"On a phone the card is {sorted(heights)}px tall by turns")
        for title in wanted[7], wanted[6], wanted[5]:   # the last of them on the results page again
            page.click(".tour-back", timeout=CLICK_MS)
            stop = self.tour_card(page, title)
            if not stop:
                return problems + [f"Back doesn't lead to '{title}'"]
        if "/results/" not in page.url:
            problems.append(f"Back from the bird's page stays on {page.url}")
        page.click(".tour-close", timeout=CLICK_MS)
        problems += self.closed_problems(page)
        page.goto(self.live_server_url)
        if page.locator("#tour-invite").is_visible():
            problems.append("The home page still offers the tour to someone who has taken it")
        return problems

    def test_a_tour_of_someones_own_place(self):
        self.check_tour(self.own_place_problems)

    def own_place_problems(self, page):
        """A place that can't be looked up, then one from the list: the tour goes on about that one. Escape ends it."""
        page.route(re.compile(r"/locations/geocode/\?"), lambda route: route.abort())
        page.goto(self.live_server_url)
        page.click("#nav-help > summary", timeout=CLICK_MS)
        page.click("#nav-help a[data-tour='outing']", timeout=CLICK_MS)
        where, how_far, light = (guide.TOURS["outing"][n].title for n in (0, 1, 2))
        if not self.tour_card(page, where):
            return ["The ? menu doesn't start the tour"]
        problems, box = [], page.locator("#plan-form .search-row input")
        box.fill("zzyzx nowhere at all")
        if page.inner_text(".tour-next") != "Next":
            problems.append(f"With a place typed, the button says '{page.inner_text('.tour-next')}'")
        page.click(".tour-next", timeout=CLICK_MS)
        self.tour_card(page, how_far)
        page.click(".tour-next", timeout=CLICK_MS)
        stop = self.tour_card(page, where)
        if not stop or not stop["note"]:
            return problems + [f"With a place that can't be looked up, the tour says {stop and stop['note']!r}"]
        box.fill("")
        box.press_sequentially("Duvall, W")
        page.locator("#suggestions [role='option']").first.click(timeout=CLICK_MS)
        page.click(".tour-next", timeout=CLICK_MS)
        self.tour_card(page, how_far)
        page.click(".tour-next", timeout=CLICK_MS)
        if not self.tour_card(page, light) or "Duvall" not in page.url:
            problems.append(f"The tour of Duvall goes on to {page.url}")
        page.keyboard.press("Escape")
        problems += self.closed_problems(page)
        page.reload()
        self.settle(page)
        if page.locator(".tour").count():
            problems.append("A tour that was closed is back when the page is loaded again")
        return problems

    def test_a_tour_when_the_birds_dont_load(self):
        self.check_tour(self.no_birds_problems)

    def no_birds_problems(self, page):
        """It goes on with what's there, and says why it stops before a bird."""
        page.route("**/results/birds/**", lambda route: route.abort())
        page.goto(self.live_server_url + "/?tour=outing")
        self.tour_card(page)
        kept = "tour=" in page.url   # which would start it again on the way back
        problems, seen = self.tour_walk(page)
        titles, birds = [stop["title"] for stop in seen], guide.BIRDS.title
        if birds in titles or guide.LIGHT.title not in titles or titles[-1] != "That's all for now":
            problems.append(f"Without birds the tour goes {titles}")
        return problems + (["The home page's address still starts a tour"] if kept else [])

    def test_the_invitation_to_the_tour(self):
        self.check_tour(self.invitation_problems)

    def invitation_problems(self, page):
        """There on a first visit; closed, it stays away, as it does from someone with a few searches behind them."""
        problems = []
        def expect(when, wanted):
            page.goto(self.live_server_url)
            if page.locator("#tour-invite").is_visible() != wanted:
                problems.append(f"The invitation is {'missing' if wanted else 'there'} {when}")
        expect("on a first visit", True)
        page.click("#tour-invite-close", timeout=CLICK_MS)
        expect("once closed", False)
        page.evaluate("""() => {
            localStorage.clear();
            localStorage.setItem("birdlens_places", JSON.stringify([1, 2, 3].map((n) => (
                {name: "Place " + n, lat: 38 + n, lon: -74.906, count: 1, last: n}))));
        }""")
        expect("after three searches", False)
        return problems

    def test_the_tours_of_pages_for_planning(self):
        here = "?" + urlencode({**CAPE_MAY, "target_date": "2027-05-14"})
        user = make_user()
        trip = Trip.objects.plan(user, "Cape May, New Jersey", 38.935, -74.906, 10, date(2027, 5, 14), date(2027, 5, 16))
        for name, path in (("home", reverse("birds:home")), ("results", reverse("birds:results") + here),
                           ("species_detail", reverse("birds:species_detail", args=[SWAN[0]]) + here), ("map", reverse("birds:map")),
                           ("trip", trip.url), ("account", reverse("users:account"))):
            with self.subTest(tour=name):
                self.check_tour(self.tour_of(name, path), user)

    def test_the_tours_of_the_other_pages(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        write_folder(Path(folder.name))
        with override_settings(PHOTO_ID_DIR=folder.name):
            for name, path, only in (("bird_index", reverse("birds:bird_index"), None), ("learn", reverse("birds:learn"), None),
                                     ("migration", reverse("birds:migration") + "?week=17", None),
                                     # Until there's a photo, its results and their place aren't on the page
                                     ("identify", reverse("photo_id:identify"), ["Start with a photo", "Got a whole folder?"])):
                with self.subTest(tour=name):
                    self.check_tour(self.tour_of(name, path, only))
            with self.subTest(tour="sort"):
                self.check_tour(self.sort_problems)

    def sort_problems(self, page):
        """Only Chrome and Edge on a computer can open a folder: anywhere else, that's all its tour says."""
        phone = page.viewport_size["width"] < 700
        page.add_init_script(f"window.showDirectoryPicker = {'undefined' if phone else '() => {}'};")
        return self.tour_of("sort", reverse("photo_id:sort"), ["This one needs a computer" if phone else "Choose a folder"])(page)

    def tour_of(self, name, path, only=None):
        """For check_tour: a page's own tour, begun from its ?, stops at every one of its parts, or only at those named."""
        def problems_in(page):
            page.goto(self.live_server_url + path)
            self.settle(page)
            page.click("#nav-help > summary", timeout=CLICK_MS)
            page.click("#nav-help button[data-tour]", timeout=CLICK_MS)
            problems, seen = self.tour_walk(page)
            titles, wanted = [stop["title"] for stop in seen], only or [stop.title for stop in guide.TOURS[name]]
            return problems if titles == wanted else problems + [f"It goes {titles}, not {wanted}"]
        return problems_in

    def check_tour(self, problems_in, user=None):
        for width, viewport in WIDTHS.items():
            with self.subTest(width=width):
                problems = []
                page = self.open_tab(viewport, user, problems)
                problems += problems_in(page)
                self.assertFalse(problems, f"At {viewport['width']}px:\n  " + "\n  ".join(problems))

    def tour_card(self, page, title=None, after=None):
        """What the tour shows once it has come to rest: at the stop called title, or at any but the one
        called after. None if it doesn't get there."""
        deadline, was = time.monotonic() + 15, None
        while time.monotonic() < deadline:
            try:
                now = page.evaluate(TOUR_JS)
            except PlaywrightError:   # between two pages
                now = None
            if now and now == was and (title is None or now["title"] == title) and now["title"] != after:
                return now
            was = now
            page.wait_for_timeout(60)
        return None

    def tour_walk(self, page):
        """Takes the tour from its first card to its last by its Next button. Returns (problems, what
        it showed at each stop)."""
        problems, seen = [], []
        while len(seen) < 12:
            stop = self.tour_card(page, after=seen[-1]["title"] if seen else None)
            if not stop:
                problems.append(f"After '{seen[-1]['title']}' no other card came" if seen else "The tour didn't start")
                break
            seen.append(stop)
            problems += self.stop_problems(page, stop)
            if not stop["next"]:   # the outing's end, with links in place of Next
                break
            page.click(".tour-next", timeout=CLICK_MS)
            if stop["next"] == "Done":
                problems += self.closed_problems(page)
                break
        return problems, seen

    def stop_problems(self, page, stop):
        """The card and LeBird are inside the window, what the card's about is in sight, and only that can be pressed."""
        at, problems, width, height = f"at '{stop['title']}'", [], stop["w"], stop["h"]
        for name in ("card", "bird"):
            box = stop[name]
            if box["x"] < 0 or box["y"] < 0 or box["x"] + box["w"] > width + .5 or box["y"] + box["h"] > height + .5:
                problems.append(f"The tour's {name} is out of the window {at}: {box}")
        lit, card = stop["lit"], stop["card"]
        if not lit:
            return problems + [f"Nothing is lit {at}"]
        # The first of it, clear of the card
        beside = lit["x"] >= card["x"] + card["w"] or lit["x"] + lit["w"] <= card["x"] or card["y"] + card["h"] <= lit["y"]
        most = height if beside or card["w"] < lit["w"] / 2 else card["y"]
        if lit["y"] < 0 or lit["y"] + min(lit["h"], 60) > most:
            problems.append(f"What the card is about isn't in sight {at}: {lit}, with the card at {card}")
        if stop["loose"] or not stop["works"]:
            problems.append(f"{stop['loose'] or 'Nothing'} can be pressed {at}")
        if not stop["focused"]:
            problems.append(f"The keyboard isn't on the card {at}")
        return problems + self.overflow_problems(page, at)

    def closed_problems(self, page):
        """Once closed the tour is gone, the page is itself again, and the keyboard is on the ?."""
        try:
            page.locator(".tour").wait_for(state="detached", timeout=CLICK_MS)
        except PlaywrightError:
            return ["The tour doesn't close"]
        left = page.evaluate("""() => ({touring: document.documentElement.classList.contains("is-touring"),
                                        lit: document.querySelectorAll(".tour-lit").length,
                                        kept: sessionStorage.getItem("lebird-tour"),
                                        focused: document.activeElement.className})""")
        clean = {"touring": False, "lit": 0, "kept": None, "focused": "nav-help-btn"}
        return [] if left == clean else [f"After closing the tour the page has {left}"]

    # ── The checks ───────────────────────────────────────────────────────────

    def check_page(self, name, path, query=None, user=None, shows=(), extra=None):
        """extra(page): the page's own checks, run after the rest; returns problems."""
        url = self.live_server_url + path
        if query:
            url += "?" + urlencode(query)
        for width, viewport in WIDTHS.items():
            with self.subTest(width=width):
                problems = self.look_at(name, width, url, viewport, user, shows, extra)
                self.assertFalse(problems, f"{name} at {viewport['width']}px:\n  " + "\n  ".join(problems))

    def open_tab(self, viewport, user, problems):
        """A tab in a browser of its own, signed in as user if there is one. Script errors, and anything
        of ours that's blocked or doesn't load, are added to problems."""
        self.finish_pages()
        context = self.browser.new_context(viewport=viewport, reduced_motion="reduce")
        self.addCleanup(self.finish_pages)
        if user:
            self.client.force_login(user)
            context.add_cookies([{"name": "sessionid", "value": self.client.cookies["sessionid"].value,
                                  "url": self.live_server_url}])
        own = self.live_server_url
        context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(own) else route.abort())
        page = context.new_page()
        page.on("pageerror", lambda error: problems.append(f"Script error: {error}"))
        # What the page's own policy (core/content_policy.py) stopped it loading or running
        page.on("console", lambda said: "Content Security Policy" in said.text and problems.append(f"Blocked: {said.text}"))
        page.on("response", lambda r: r.url.startswith(own) and r.status >= 400 and
                problems.append(f"{r.status} from {r.url[len(own):]}"))
        return page

    def look_at(self, name, width, url, viewport, user, shows, extra=None):
        problems = []
        page = self.open_tab(viewport, user, problems)
        page.goto(url)
        self.settle(page)

        text = page.locator("body").inner_text()
        problems += [f"Doesn't show '{words}'" for words in shows if words.lower() not in text.lower()]
        problems += self.style_problems(page)
        problems += self.overflow_problems(page, "on arrival")
        if SHOTS:
            Path(SHOTS).mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(Path(SHOTS) / f"{name}-{viewport['width']}.png"), full_page=True)
        problems += self.fold_problems(page)
        problems += self.section_bar_problems(page)
        if extra:
            problems += extra(page)
        return problems

    def finish_pages(self):
        """Closes the pages opened so far and waits until the server has dealt with all they
        asked for: the test's own next query uses the same connection (OneRequestAtATime)."""
        if not self.browser.contexts:
            return
        for context in self.browser.contexts:
            context.close()
        # Answered in its turn, so after theirs. (Windows takes 2 s to turn "localhost" into this address.)
        urlopen(f"http://127.0.0.1:{self.server_thread.port}/healthz/", timeout=30).close()

    def settle(self, page):
        """Waits for the page's own requests to finish."""
        try:
            page.wait_for_load_state("networkidle", timeout=10000)
        except PlaywrightError:
            pass

    def style_problems(self, page):
        style = page.evaluate(STYLE_JS)
        problems = []
        if not style["sheet"]:
            problems.append("The stylesheet isn't loaded")
        if style["bodyBg"] != style["bg"]:
            problems.append(f"The page colour is {style['bodyBg']}, not the stylesheet's {style['bg']}")
        def plain(fonts):
            return fonts.replace(" ", "").replace('"', "").replace("'", "")
        if not style["sans"] or plain(style["bodyFont"]) != plain(style["sans"]):
            problems.append(f"The text font is {style['bodyFont']}, not the stylesheet's {style['sans'] or '(none)'}")
        if not style["fontLoaded"]:
            problems.append(f"The font {style['sans'].split(',')[0]} didn't load")
        return problems

    def overflow_problems(self, page, when):
        overflow = page.evaluate(OVERFLOW_JS)
        if overflow["over"] <= 1:
            return []
        return [f"The page is {overflow['over']}px wider than the window {when}: " + ", ".join(overflow["culprits"])]

    def fold_problems(self, page):
        if not page.evaluate(MARK_FOLDS_JS):
            return []
        problems, done = [], set()
        for fold in page.evaluate(FOLDS_JS):
            if fold["shown"] and fold["i"] not in done:
                problems += self.try_fold(page, fold["i"], done)
        return problems

    def folds(self, page):
        return {f["i"]: f for f in page.evaluate(FOLDS_JS)}

    def try_fold(self, page, i, done, depth=0):
        """Opens fold i, checks it and the folds it reveals, then closes it again."""
        done.add(i)
        if self.folds(page)[i]["header"]:
            page.evaluate("window.scrollTo(0, 0)")   # the header slides away as the page scrolls down
        before = self.folds(page)
        fold = before[i]
        if not fold["shown"]:
            return []
        label = fold["text"] or f"fold {i}"
        problems = []
        if not self.turn(page, fold, "open", label, problems):
            return problems
        wrong, deadline = page.evaluate(MENU_JS, i), time.monotonic() + 2
        while wrong and time.monotonic() < deadline:   # it may still be on its way open
            page.wait_for_timeout(100)
            wrong = page.evaluate(MENU_JS, i)
        problems += [f"'{label}' opens a menu that {m}" for m in wrong]
        problems += self.overflow_problems(page, f"with '{label}' open")
        if depth < 3:   # the folds inside it
            for j, inner in self.folds(page).items():
                if j not in done and inner["shown"] and not before.get(j, {}).get("shown"):
                    problems += self.try_fold(page, j, done, depth + 1)
        if fold["header"]:
            page.evaluate("window.scrollTo(0, 0)")
        if not self.turn(page, fold, "close", label, problems):
            return problems
        after = self.folds(page)[i]
        if after["open"] != fold["open"] or after["text"] != fold["text"]:
            problems.append(f"'{label}' came back as '{after['text']}', {'open' if after['open'] else 'closed'}")
        return problems

    def turn(self, page, fold, turn, label, problems):
        """Clicks a fold to open or close it; False, with the problem noted, if it didn't."""
        i = fold["i"]
        was = self.folds(page)
        try:
            if turn == "close" and fold["dialog"]:
                page.keyboard.press("Escape")   # a dialog covers the button that opened it
            else:
                page.locator(f'[data-pc="{i}"]').click(timeout=CLICK_MS)
        except PlaywrightError as error:
            problems.append(f"'{label}' couldn't be clicked to {turn}: {why(error)}")
            return False
        page.wait_for_timeout(150)
        now = self.folds(page)
        for _ in range(30):   # a menu closes once a frame is drawn, which took a busy computer 1.3 s
            if now[i]["open"] != was[i]["open"]:
                break
            page.wait_for_timeout(100)
            now = self.folds(page)
        else:
            problems.append(f"'{label}' didn't {turn}")
            return False
        for j, other in now.items():
            if j == i or j not in was:
                continue
            if other["text"] != was[j]["text"] and other["shown"] and was[j]["shown"]:
                problems.append(f"'{label}' changed another fold's label, '{was[j]['text']}' to '{other['text']}'")
            if other["open"] and not was[j]["open"]:
                problems.append(f"'{label}' opened another fold, '{other['text']}'")
        return True

    def section_bar_problems(self, page):
        bar = page.locator(".section-nav")
        if not bar.count() or not bar.first.is_visible():
            return []
        problems = []
        links = page.evaluate("() => [...document.querySelectorAll('.section-nav a')].map(a => a.getAttribute('href'))")
        for n, href in enumerate(links):
            try:
                page.locator(f'.section-nav a[href="{href}"]').click(timeout=CLICK_MS)
            except PlaywrightError as error:
                problems.append(f"The section bar's {href} couldn't be clicked: {why(error)}")
                continue
            self.wait_for_scroll(page)
            landed = page.evaluate(LANDED_JS, href)
            if landed["top"] < landed["covers"] - 1:
                problems.append(f"{href} lands under the header or the section bar "
                                f"(its heading at {landed['top']}px, covered to {landed['covers']}px)")
            lit = landed["lit"]
            later = lit in landed["links"][n:]
            if lit != href and not (landed["atEnd"] and later):
                problems.append(f"{href} lands with {lit} lit in the section bar "
                                f"(its heading at {landed['top']}px, covered to {landed['covers']}px)")
        # Scrolling back up brings the header back: the bar must move below it
        page.mouse.wheel(0, -300)
        page.wait_for_timeout(400)
        self.wait_for_scroll(page)
        clear = page.evaluate(CLEAR_JS)
        if clear["navTop"] < clear["headBottom"]:
            problems.append(f"The section bar ({clear['navTop']}px) sits on the header (to {clear['headBottom']}px)")
        return problems

    # ── A page's own parts ───────────────────────────────────────────────────

    def strip_problems(self, page, cards, shows=None):
        """A card's list strip, hovered: as wide as the card, the photo's tag out of the
        way, and showing the button named in shows."""
        card = page.locator(f"{cards}:has(.tile-more):has(.tile-mark)").first
        if not card.count():
            card = page.locator(f"{cards}:has(.tile-more)").first
        if not card.count():
            return [f"No {cards} card with list buttons to hover"]
        card.scroll_into_view_if_needed()
        card.hover()
        page.wait_for_timeout(800)
        s = card.evaluate(STRIP_JS)
        strip_text = card.locator(".tile-more").inner_text()
        page.mouse.move(1, 1)
        if not s["open"]:
            return [f"A {cards} card's list strip doesn't open on hover"]
        problems = []
        if shows and shows.lower() not in strip_text.lower():
            problems.append(f"A {cards} card's list strip doesn't show '{shows}', only '{strip_text.strip()}'")
        for side in ("left", "right"):
            for part, out in (("strip", s[side]), ("strip's background", s["back" + side.title()])):
                if abs(out) > 0.5:
                    problems.append(f"A {cards} card's {part} sticks out {out:+.1f}px on the {side}")
        if s["mark"] is not None and s["mark"] > 0.05:
            problems.append(f"A {cards} card's Found / Want to see tag stays on the photo with its strip open")
        return problems

    def map_click_problems(self, page):
        """Where nearby: a clicked square or hotspot keeps no outline, and a hotspot opens its popup."""
        if not page.locator("#nearby-map").count():
            return ["No Where nearby map"]
        page.locator("#nearby-map").scroll_into_view_if_needed()
        problems = []
        for what, shape in (("a square", '#nearby-map path.leaflet-interactive:not([fill="#f5cc72"])'),
                            ("a hotspot", '#nearby-map path[fill="#f5cc72"]')):
            target = page.locator(shape).first
            if not target.count():
                problems.append(f"The Where nearby map has no {what} to click")
                continue
            try:
                target.click(timeout=CLICK_MS)
            except PlaywrightError as error:
                problems.append(f"{what.capitalize()} on the Where nearby map couldn't be clicked: {why(error)}")
                continue
            page.wait_for_timeout(200)
            ring = page.evaluate(OUTLINE_JS)
            if ring:
                problems.append(f"Clicking {what} on the Where nearby map outlines the {ring}")
        popup = page.locator("#nearby-map .leaflet-popup", has_text="Plan a shoot here")
        try:
            popup.wait_for(timeout=CLICK_MS)
        except PlaywrightError:
            problems.append("A hotspot's popup doesn't open with Plan a shoot here")
        else:
            problems += self.popup_style_problems(page, popup, "A hotspot's popup")
            page.locator("#nearby-map .leaflet-popup-close-button").click(timeout=CLICK_MS)
        return problems

    def popup_style_problems(self, page, popup, what):
        colours = popup.locator(".leaflet-popup-content-wrapper").evaluate(
            "(el) => [getComputedStyle(el).backgroundColor, "
            "getComputedStyle(document.body).getPropertyValue('--surface').trim()]")
        probe = page.evaluate("(c) => { const d = document.createElement('div'); d.style.color = c; "
                              "document.body.append(d); const v = getComputedStyle(d).color; d.remove(); return v; }",
                              colours[1])
        return [] if colours[0] == probe else [f"{what} is {colours[0]}, not the page's surface {probe}"]

    def place_map_problems(self, page):
        """About this place: its map is built when scrolled to, its parks open popups,
        and Trails / Aerial swap the map's tiles."""
        part = page.locator("#place-map-part")
        if not part.count() or not part.is_visible():
            return ["About this place has no map"]
        part.scroll_into_view_if_needed()
        try:
            page.locator(".map-views button").first.wait_for(timeout=CLICK_MS)
        except PlaywrightError:
            return ["About this place's map isn't built when scrolled to"]
        problems = []
        tiles = ("() => [...document.querySelectorAll('#place-map img.leaflet-tile')]"
                 ".map(t => new URL(t.src).hostname)")
        for view, host in (("Aerial", "basemap.nationalmap.gov"), ("Trails", "tiles.stadiamaps.com")):
            page.locator(".map-views button", has_text=view).click(timeout=CLICK_MS)
            page.wait_for_timeout(300)
            pressed = page.locator(".map-views button", has_text=view).get_attribute("aria-pressed")
            hosts = set(page.evaluate(tiles))
            if pressed != "true" or hosts != {host}:
                problems.append(f"{view} on the place map shows tiles from {sorted(hosts) or 'nowhere'}, "
                                f"pressed={pressed}")
        pins = page.locator('#place-map path[fill="#e3a13b"]')
        if pins.count() != len(LANDS):
            problems.append(f"The place map has {pins.count()} park pins, not {len(LANDS)}")
        elif pins.count():
            pins.first.click(timeout=CLICK_MS)
            page.wait_for_timeout(200)
            popup = page.locator("#place-map .leaflet-popup", has_text="Park")
            try:
                popup.wait_for(timeout=CLICK_MS)
            except PlaywrightError:
                problems.append("A park's pin on the place map doesn't open its popup")
            else:
                problems += self.popup_style_problems(page, popup, "A park's popup")
            ring = page.evaluate(OUTLINE_JS)
            if ring:
                problems.append(f"Clicking a park's pin outlines the {ring}")
        return problems

    def wait_for_scroll(self, page):
        last, steady, deadline = None, 0, time.monotonic() + 3
        while steady < 3 and time.monotonic() < deadline:
            y = page.evaluate("window.scrollY")
            steady = steady + 1 if y == last else 0
            last = y
            page.wait_for_timeout(80)
        page.wait_for_timeout(200)   # the header and the bar follow the scroll
