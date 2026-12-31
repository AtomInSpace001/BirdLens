"""How to use LeBird: the guide page, the ? in every page's header, and the tours (birds/guide.py).
Every part a tour lights has to be on its page still, and a tour's card in sight beside it
(static/js/tour.js). test_page_checks.py takes the tours themselves, in a browser."""
import json
import re
from datetime import date
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from django.contrib.staticfiles import finders
from django.test import SimpleTestCase, TestCase
from django.urls import resolve, reverse

from birds import guide
from photo_id.tests.helpers import PhotoIdFolder
from users.models import Trip
from users.tests.test_accounts import make_user
from users.tests.test_trip_page import plan

from .helpers import StubbedSourcesMixin, ebird_record, run_node
from .test_migration_overview import ALL_PATHS, SHARES
from .test_species_detail import HAWK_DAY, SOUNDS, WIKI, YEAR

SWAN = "Cygnus olor"


class GuidePageTests(StubbedSourcesMixin, TestCase):
    ebird_records = [ebird_record(SWAN, "Mute Swan")]

    def setUp(self):
        super().setUp()
        self.html = self.client.get(reverse("birds:guide")).content.decode()

    def section(self, key):
        return re.search(rf'<section [^>]*id="how-{key}".*?</section>', self.html, re.S).group(0)

    def test_every_task_has_its_steps_and_a_drawing(self):
        self.assertEqual(re.findall(r'<section [^>]*id="how-(\w+)"', self.html), [task.key for task in guide.TASKS])
        for task in guide.TASKS:
            with self.subTest(task.key):
                section = self.section(task.key)
                self.assertIn(f">{task.title}</h2>", section)
                self.assertEqual(re.findall(r"<li>(.*?)</li>", section), list(task.steps))
                self.assertRegex(section, r'<div class="how-art" aria-hidden="true">\s*<svg')

    def test_show_me_opens_the_page_its_tour_begins_on(self):
        for task in guide.TASKS:
            with self.subTest(task.key):
                link = re.search(r'<a class="btn btn-quiet" href="([^"]+)">Show me', self.section(task.key)).group(1).replace("&amp;", "&")
                address = urlsplit(link)
                self.assertEqual(resolve(address.path).url_name, guide.TOURS[task.tour][0].page)
                self.assertEqual(parse_qs(address.query)["tour"], [task.tour])
                self.assertEqual(self.client.get(link).status_code, 200)

    def test_its_other_links_lead_somewhere(self):
        main = re.search(r'<main id="main".*?</main>', self.html, re.S).group(0)
        links = [link for link in re.findall(r'<a [^>]*href="([^"]+)"', main) if "tour=" not in link]
        self.assertGreaterEqual(len(links), 2)
        for link in links:
            with self.subTest(link):
                self.assertEqual(self.client.get(link).status_code, 200)

    def test_its_a_press_away_from_every_page(self):
        link = f'href="{reverse("birds:guide")}"'
        for name in ("birds:home", "birds:learn", "privacy", "account_login"):
            with self.subTest(name):
                html = self.client.get(reverse(name)).content.decode()
                self.assertIn(link, re.search(r'<header class="site-nav">.*?</header>', html, re.S).group(0))
                self.assertIn(link, re.search(r'<footer class="site-foot">.*?</footer>', html, re.S).group(0))
        # And at the top of Learn
        self.assertRegex(self.client.get(reverse("birds:learn")).content.decode(), rf'<p class="learn-new">New to LeBird\? <a {link}>')


class HelpMenuTests(TestCase):
    def menu(self, url):
        html = self.client.get(url).content.decode()
        return html, re.search(r'<details class="nav-help".*?</details>', html, re.S).group(0)

    def test_it_offers_this_pages_own_tour_where_there_is_one(self):
        for name, tour in (("birds:home", "home"), ("birds:map", "map"), ("birds:bird_index", "bird_index"), ("birds:learn", "learn"),
                           ("photo_id:identify", "identify"), ("birds:guide", ""), ("privacy", ""), ("account_login", "")):
            with self.subTest(name):
                _, menu = self.menu(reverse(name))
                self.assertEqual(re.findall(r'<button type="button" data-tour="(\w*)">Show me this page', menu), [tour] if tour else [])
                self.assertIn(f'<a href="{reverse("birds:home")}?tour=outing" data-tour="outing">Show me around LeBird</a>', menu)

    def test_a_tours_files_wait_until_one_starts(self):
        html, menu = self.menu(reverse("birds:home"))
        for name in ("js/tour.js", "css/tour.css"):
            self.assertIn(f"/static/{name}", menu)
            self.assertNotRegex(html, rf'(src|href)="[^"]*{re.escape(name)}"')

    def test_browsers_keep_the_tours_until_their_words_change(self):
        address = guide.tours_url()
        response = self.client.get(address)
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertIn("max-age=31536000", response["Cache-Control"])
        self.assertIn("immutable", response["Cache-Control"])
        tours = json.loads(response.content)
        self.assertEqual([stop["title"] for stop in tours["tours"]["outing"]], [stop.title for stop in guide.TOURS["outing"]])
        with mock.patch.object(guide, "tours_json", return_value="other words"):
            self.assertNotEqual(guide.tours_url(), address)

    def test_the_invitation_stays_hidden_without_scripts(self):
        # It couldn't be closed for good without them
        html, _ = self.menu(reverse("birds:home"))
        self.assertRegex(html, r'<p class="tour-invite" id="tour-invite" hidden>')
        self.assertContains(self.client.get(reverse("privacy")), "If you take the tour or close the invitation to it, your browser remembers")


class StopsTests(StubbedSourcesMixin, PhotoIdFolder, TestCase):
    """A stop whose part isn't on its page is passed over, so one that has gone for good would
    never be missed in use. Here it is."""
    ebird_records = [ebird_record(SWAN, "Mute Swan")]
    sounds = SOUNDS
    wiki_sections = WIKI
    local_year = YEAR
    time_of_day = HAWK_DAY
    all_paths = ALL_PATHS
    national_shares = SHARES

    def pages(self):
        """Each page with a tour, by its name in the urls: its address, and those of the pieces it loads into itself."""
        user = make_user()
        self.client.force_login(user)
        trip = Trip.objects.plan(user, "Cape May, New Jersey", 38.935, -74.906, 10, date(2027, 5, 14), date(2027, 5, 16))
        # Another day than the trip's, so its results offer to add it
        here = {"lat": 38.935, "lon": -74.906, "display_name": "Cape May, New Jersey", "radius": 10, "target_date": "2027-06-20"}
        return {
            "home": [reverse("birds:home")],
            "results": [reverse("birds:results", query=here)],
            "species_detail": [reverse("birds:species_detail", args=[SWAN], query=here)],
            "map": [reverse("birds:map")],
            "bird_index": [reverse("birds:bird_index")],
            "migration": [reverse("birds:migration")],
            "identify": [reverse("photo_id:identify")],
            "sort": [reverse("photo_id:sort")],
            "trip": [trip.url, reverse("users:trip_plan", args=[trip.pk])],
            "account": [reverse("users:account")],
            "learn": [reverse("birds:learn")],
        }

    def test_every_part_a_stop_lights_is_still_on_its_page(self):
        pages, made = self.pages(), {}
        for name, addresses in pages.items():
            with mock.patch("users.views.build_plan", return_value=plan()):
                html = "".join(self.client.get(address).content.decode() for address in addresses)
            # Its elements, and those its own scripts make
            made[name] = {"#": set(re.findall(r'\bid="([\w-]+)"', html)),
                          ".": {word for names in re.findall(r'(?:\bclass=|\bel\("\w+", )"([^"]*)"', html) for word in names.split()}}
        for tour, stops in guide.TOURS.items():
            for stop in stops:
                for kind, part in re.findall(r"([#.])([\w-]+)", " ".join((stop.at, stop.also, stop.after))):
                    with self.subTest(tour=tour, stop=stop.title, part=kind + part):
                        self.assertTrue(part in made[stop.page][kind], f"Nothing on the {stop.page} page is {kind}{part}")

    def test_each_tour_keeps_to_its_own_page_but_the_outing(self):
        self.assertEqual([page for page in dict.fromkeys(stop.page for stop in guide.TOURS["outing"])], ["home", "results", "species_detail"])
        for name in guide.TOURS.keys() - {"outing", "keep"}:
            with self.subTest(name):
                self.assertEqual({stop.page for stop in guide.TOURS[name]}, {name})   # which is how its page finds it


# Just enough of a browser for static/js/tour.js to be read, and then the sums it's asked to do
SUMS = """
const part = {dataset: {page: ""}, clientWidth: 1400};
globalThis.window = globalThis;
globalThis.document = {documentElement: part, getElementById: () => part};
%s
process.stdout.write(JSON.stringify((() => { %s })()));
"""

# Every size of window, part and scrolling worth trying, and what's wrong where something is
EVERYWHERE = """
const wrong = [], BIRD = {w: 54, h: 47};
for (const [w, h] of [[320, 568], [390, 844], [667, 375], [700, 900], [844, 390], [1024, 768], [1400, 900], [2200, 1200]]) {
    const sheet = w < 700, low = h <= 520, view = {w, h, sheet, top: sheet || low ? 0 : 76, most: 3000 - h};
    const card = sheet ? {w: w - 24, h: 254} : {w: 344, h: low ? 200 : 230};
    for (const pw of [60, 300, w * .6, w - 8]) for (const ph of [30, 200, 500, 1500]) for (const px of [4, (w - pw) / 2, w - pw - 4])
    for (const py of [90, 700, 1400, 2960 - ph]) for (const y of [0, 600, 3000 - h]) {
        const p = {x: px, y: py, w: pw, h: ph}, to = LeBirdTour.place(p, card, {...view, y});
        const seen = {...p, y: py - to.scroll}, bird = LeBirdTour.stand(seen, {...card, x: to.x, y: to.y}, to.side);
        const apart = to.x >= px + pw || to.x + card.w <= px || to.y >= seen.y + ph || to.y + card.h <= seen.y;
        const room = h - view.top - card.h;   // for the part above or below the card, with LeBird over the higher one
        const bad = to.scroll < 0 || to.scroll > view.most ? "scrolls too far"
            : to.x < 12 || to.y < 12 || to.x + card.w > w - 12 || to.y + card.h > h - 12 ? "the card is at the window's edge"
            : bird.x < 0 || bird.y < 0 || bird.x + BIRD.w > w || bird.y + BIRD.h > h ? "LeBird is out of the window"
            : !apart && ph < room - 90 && ph + py < 2900 && py > 80 ? "the card covers a part there's room for" : "";
        if (bad) wrong.push([bad, to.side, {w, h, y}, p, to]);
    }
}
return [wrong.length, wrong.slice(0, 3)];
"""


class PlaceTests(SimpleTestCase):
    """Where the card and LeBird go, and how far the page scrolls (static/js/tour.js)."""

    def sums(self, code):
        script = Path(finders.find("js/tour.js")).read_text(encoding="utf-8")
        return run_node(self, SUMS % (script, code))

    def test_the_card_goes_beside_the_part_or_where_theres_room(self):
        out = self.sums("""
            const card = {w: 344, h: 230}, view = {w: 1400, h: 900, y: 0, top: 76, most: 2000, sheet: false};
            const side = (x, y, w, h) => LeBirdTour.place({x, y, w, h}, card, view).side;
            return [side(300, 300, 500, 120), side(700, 300, 600, 120), side(200, 300, 1000, 120), side(200, 1900, 1000, 900),
                    LeBirdTour.place({x: 200, y: 2700, w: 1000, h: 120}, card, view).side,
                    LeBirdTour.place({x: 8, y: 300, w: 374, h: 120}, {w: 366, h: 254}, {...view, w: 390, h: 844, top: 0, sheet: true}).side];
        """)
        self.assertEqual(out, ["right", "left", "below", "over", "above", "sheet"])

    def test_a_part_in_sight_already_leaves_the_page_where_it_is(self):
        out = self.sums("""
            const card = {w: 344, h: 230}, view = {w: 1400, h: 900, y: 500, top: 76, most: 2000, sheet: false};
            const scroll = (y, stay) => LeBirdTour.place({x: 300, y, w: 500, h: 120}, card, view, stay).scroll;
            return [scroll(700), scroll(1800) > 500, scroll(520) < 500, scroll(1800, true)];
        """)
        self.assertEqual(out, [500, True, True, 500])

    def test_everything_stays_in_the_window_and_out_of_each_others_way(self):
        self.assertEqual(self.sums(EVERYWHERE), [0, []])

    def test_lebird_stands_on_the_part_or_else_on_the_card(self):
        out = self.sums("""
            const card = {x: 900, y: 300, w: 344, h: 230};
            return [LeBirdTour.stand({x: 300, y: 300, w: 500, h: 120}, card, "right"), LeBirdTour.stand({x: 300, y: 20, w: 500, h: 700}, card, "right"),
                    LeBirdTour.stand({x: 1260, y: 20, w: 130, h: 700}, card, "left"), LeBirdTour.stand({x: 0, y: 0, w: 0, h: 0}, card, "over")];
        """)
        on_the_card = {"x": 1166, "y": 255}
        # Facing the part, which is to its right only when the card is to the part's left
        self.assertEqual(out, [{"x": 318, "y": 254, "face": 1}, {**on_the_card, "face": -1}, {**on_the_card, "face": 1}, {**on_the_card, "face": -1}])
