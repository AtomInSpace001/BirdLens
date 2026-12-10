"""Walk through BirdLens like a user, across ~25 scenarios, and check every result.

Searches six kinds of place (coast, college town, big city, desert, a place
with almost no birding, Alaska) at every radius and a spread of dates, then
drives the pages in a real browser: home page, results, filters, species
pages, the hotspot map, phone width and bad input.

Uses live eBird, iNaturalist and map services, so it isn't part of CI. Run it
after big changes, with the dev server running:

    pip install playwright            # uses your installed Google Chrome
    python manage.py runserver
    python scripts/user_flows.py [output folder]     # default: user_flow_output
    python scripts/user_flows.py out B14 B15         # only these browser flows

Prints PASS / FAIL lines, then REVIEW lines (top birds per search) that need
a person to judge: are these the birds you'd expect there, then?
"""
import datetime as dt
import re
import sys
import time
import traceback
from decimal import ROUND_HALF_UP, Decimal
from html import unescape
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import requests
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

OUT = sys.argv[1] if len(sys.argv) > 1 else "user_flow_output"
ONLY = sys.argv[2:]   # names of browser flows to run alone, e.g. B14
BASE = "http://127.0.0.1:8000"
TODAY = dt.date.today()
CATS = {"raptor", "waterbird", "warbler", "songbird", "shorebird", "hummingbird", "other"}
RAPTOR_WORDS = ("hawk", "eagle", "owl", "falcon", "vulture", "kite", "harrier", "kestrel",
                "merlin", "osprey", "caracara", "goshawk", "buzzard", "condor", "boobook")

PLACES = {
    "Cape May":   (38.9351, -74.906, "Cape May, New Jersey"),
    "Purdue":     (40.42670165946355, -86.92708343674465, "My location"),
    "Chicago":    (41.8781, -87.6298, "Chicago, Illinois"),
    "Tucson":     (32.2226, -110.9747, "Tucson, Arizona"),
    "Rural NV":   (39.5, -116.5, "Central Nevada"),
    "Anchorage":  (61.2181, -149.9003, "Anchorage, Alaska"),
}

lines: list[str] = []
review: list[str] = []


def log(status, name, detail=""):
    line = f"{status:<6} {name}" + (f"  -- {detail}" if detail else "")
    lines.append(line)
    print(line, flush=True)


def check(name, cond, detail=""):
    log("PASS" if cond else "FAIL", name, "" if cond else detail)
    return cond


def params(place, radius, day):
    lat, lon, name = PLACES[place]
    return {"lat": lat, "lon": lon, "display_name": name, "radius": radius, "target_date": day.isoformat()}


def text_of(html):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", html))).strip()


def shown2(x):
    return Decimal(str(x)).quantize(Decimal("0.01"), ROUND_HALF_UP)


# ── Part 1: searches, checked through the page, the data API and species pages ──

SCENARIOS = [
    ("Cape May", 5, TODAY, "baseline"),
    ("Cape May", 2, TODAY, "smallest radius"),
    ("Cape May", 10, TODAY, "radius 10"),
    ("Cape May", 20, TODAY, "largest radius"),
    ("Cape May", 5, TODAY + dt.timedelta(days=6), "last forecast day"),
    ("Cape May", 5, TODAY + dt.timedelta(days=7), "first day past the forecast"),
    ("Cape May", 5, TODAY + dt.timedelta(days=21), "recent sightings fading"),
    ("Cape May", 5, TODAY + dt.timedelta(days=60), "far future, history only"),
    ("Cape May", 5, dt.date(TODAY.year + 1, 7, 4), "summer"),
    ("Cape May", 5, TODAY - dt.timedelta(days=40), "a past date"),
    ("Purdue", 2, TODAY, "user's own search"),
    ("Purdue", 5, dt.date(TODAY.year + 1, 5, 12), "spring migration"),
    ("Chicago", 5, TODAY, "big city"),
    ("Tucson", 5, TODAY, "desert, no daylight saving"),
    ("Rural NV", 10, TODAY, "little birding"),
    ("Anchorage", 5, TODAY, "outside the local data (Alaska)"),
]


def run_search(place, radius, day, label):
    tag = f"[{place} {radius}mi {day} {label}]"
    p = params(place, radius, day)
    days_out = (day - TODAY).days

    # Results page shell
    page = requests.get(f"{BASE}/results/", params=p, timeout=120)
    html = page.text
    check(f"{tag} results page loads", page.status_code == 200, f"status {page.status_code}")
    check(f"{tag} heading names the place", f"Birds near {p['display_name']}" in unescape(html))
    has_weather = 'class="w-pending"' not in html
    if 0 <= days_out <= 6:
        check(f"{tag} weather shown within the forecast window", has_weather)
    else:
        note = re.search(r'<p class="w-pending">(.*?)</p>', html, re.S)
        check(f"{tag} weather explained outside the forecast window", not has_weather and note is not None)
        if note:
            log("INFO", f"{tag} weather note", text_of(note.group(1)))

    # Data API
    t = time.perf_counter()
    r = requests.get(f"{BASE}/results/birds/", params=p, timeout=240)
    secs = time.perf_counter() - t
    data = r.json()
    cards = data.get("cards", [])
    log("INFO", f"{tag} {data.get('total_species')} species in {secs:.1f}s, water nearby: {data.get('has_water')}")
    if place != "Rural NV":
        check(f"{tag} finds birds", len(cards) > 20, f"only {len(cards)}")
    note = data.get("data_note", "")
    if place in ("Rural NV", "Anchorage"):
        check(f"{tag} warns that the ranking rests on little data", bool(note))
    elif place in ("Cape May", "Purdue", "Chicago"):
        check(f"{tag} no data warning where data is plentiful", not note, note)
    if note:
        log("INFO", f"{tag} data warning", note)
    check(f"{tag} total matches cards", data.get("total_species") == len(cards))
    scores = [c["expected_score"] for c in cards]
    check(f"{tag} sorted by score", scores == sorted(scores, reverse=True))
    check(f"{tag} scores within 0-1", all(0 <= s <= 1 for s in scores))
    check(f"{tag} categories valid", {c["category"] for c in cards} <= CATS)
    sci = [c["scientific_name"] for c in cards]
    check(f"{tag} no bird listed twice", len(sci) == len(set(sci)),
          str([s for s in set(sci) if sci.count(s) > 1][:5]))
    common = [c["common_name"].lower() for c in cards]
    dup_common = sorted({n for n in common if common.count(n) > 1})
    if dup_common:
        review.append(f"{tag} same common name under two scientific names: {dup_common[:5]}")
    expect_recent = abs(days_out) < 28
    check(f"{tag} recent sightings used only for nearby dates",
          data.get("uses_recent_sightings") == expect_recent,
          f"uses_recent={data.get('uses_recent_sightings')} days_out={days_out}")
    if not expect_recent:
        check(f"{tag} far dates show no 'recent' tags", not any(c["has_recent"] for c in cards))
    if data.get("has_water"):
        check(f"{tag} no water penalty when water is near", not any(c["habitat_filtered"] for c in cards))
    rare = data.get("rare_visitors", [])
    rare_ok = {c["scientific_name"] for c in cards if c["rarity_event"] and c["has_recent"]}
    check(f"{tag} unusual visitors come from the list", len(rare) <= 5 and all(v["scientific_name"] in rare_ok for v in rare))
    odd_raptors = [c["common_name"] for c in cards if c["category"] == "raptor"
                   and not any(w in c["common_name"].lower() for w in RAPTOR_WORDS)]
    if odd_raptors:
        review.append(f"{tag} raptors without a raptor word in the name: {odd_raptors}")
    review.append(f"{tag} top 10: " + ", ".join(f"{c['common_name']} {c['expected_score']:.2f}" for c in cards[:10]))

    # Species pages for the top 4 and one from further down
    picks = cards[:4] + cards[len(cards) // 2: len(cards) // 2 + 1]
    for c in picks:
        sp = requests.get(BASE + c["detail_url"], timeout=120)
        name = f"{tag} species page {c['common_name']}"
        if not check(f"{name} loads", sp.status_code == 200, f"status {sp.status_code}"):
            continue
        h = sp.text
        score = re.search(r"<dt>Score</dt>\s*<dd>\s*([\d.]+)", h)
        check(f"{name} score matches tile", score and Decimal(score.group(1)) == shown2(c["expected_score"]),
              f"page {score and score.group(1)} vs tile {c['expected_score']:.4f}")
        table = re.search(r'<table class="data-table score-parts">(.*?)</table>', h, re.S)
        if check(f"{name} has the score breakdown", table is not None):
            rows = re.findall(r"<tr[^>]*>(.*?)</tr>", table.group(1), re.S)[1:]
            adds, total, penalty = [], None, False
            for row in rows:
                cells = [text_of(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
                if cells and cells[0] == "Score":
                    total = Decimal(cells[-1])
                elif cells and cells[0].startswith("No water within"):
                    penalty = True
                elif len(cells) == 4 and cells[3]:
                    adds.append(Decimal(cells[3]))
            if not penalty:
                check(f"{name} parts add up to the score", total is not None and sum(adds) == total,
                      f"{adds} vs {total}")
        back = re.search(r'<a class="back-link"\s+href="([^"]+)"', h)
        if back:
            q = parse_qs(urlsplit(unescape(back.group(1))).query)
            check(f"{name} back link keeps the search",
                  q.get("radius") == [str(radius)] and q.get("target_date") == [day.isoformat()]
                  and q.get("display_name") == [p["display_name"]])
        parts_note = re.search(r'<p class="muted small parts-note">(.*?)</p>', h, re.S)
        if c is cards[0]:
            log("INFO", f"{tag} checklist note", text_of(parts_note.group(1)) if parts_note else "(no local data)")
    return data


# ── Part 2: browser flows ──────────────────────────────────────────────────────

def browser_flows():
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="chrome", headless=True)
        errors: list[str] = []
        outside_misses: set[str] = set()

        def on_response(page, r):
            if r.status < 400 or "favicon" in r.url:
                return
            if r.url.startswith(BASE):
                errors.append(f"HTTP {r.status} from BirdLens on {page.url}: {r.url}")
            else:
                outside_misses.add(f"HTTP {r.status}: {r.url}")

        def new_page(width=1400, **ctx):
            page = b.new_context(viewport={"width": width, "height": 900}, **ctx).new_page()
            page.on("pageerror", lambda e: errors.append(f"pageerror on {page.url}: {e}"))
            # Failed loads are reported with their URL by on_response instead
            page.on("console", lambda m: errors.append(f"console.error on {page.url}: {m.text}")
                    if m.type == "error" and "Failed to load resource" not in m.text else None)
            page.on("response", lambda r: on_response(page, r))
            return page

        def flow(name, fn):
            if ONLY and not any(name.startswith(f"[{only}]") or name.startswith(f"[{only} ") for only in ONLY):
                return
            try:
                fn()
            except Exception as e:
                log("FAIL", name, f"{type(e).__name__}: {e}".splitlines()[0][:300])
                traceback.print_exc()

        # B1: results page, filters, infinite scroll, ribbon
        def b1():
            page = new_page()
            page.goto(f"{BASE}/results/?{urlencode(params('Cape May', 5, TODAY))}")
            page.wait_for_selector(".species-card-link", timeout=180000)
            total = int(re.sub(r"\D", "", page.locator("#total-count").inner_text()) or 0)
            log("INFO", "[B1] total count text", page.locator("#total-count").inner_text())
            check("[B1] now marker shown for today", page.locator(".ribbon-now").count() == 1)
            labels = page.locator(".ribbon-label").count()
            check("[B1] light ribbon has time labels", labels >= 5, f"{labels} labels")
            check("[B1] history notice hidden for today", page.locator("#history-notice").is_hidden())
            # Scroll until everything has loaded
            for _ in range(60):
                if page.locator("#no-more").is_visible():
                    break
                page.mouse.wheel(0, 20000)
                page.wait_for_timeout(250)
            n_tiles = page.locator(".species-card-link").count()
            check("[B1] infinite scroll loads every bird", n_tiles == total, f"{n_tiles} tiles vs total {total}")
            check("[B1] end message counts every bird",
                  page.locator("#no-more").inner_text().strip() == f"That's all {total} species.",
                  page.locator("#no-more").inner_text())
            counts = 0
            for cat in sorted(CATS):
                page.click(f".cat-btn[data-cat='{cat}']")
                vis = page.locator(".species-card-link:visible")
                seen = set(vis.evaluate_all("els => els.map(e => e.dataset.cat)"))
                counts += vis.count()
                check(f"[B1] {cat} filter shows only {cat}s", seen <= {cat}, str(seen))
                check(f"[B1] {cat} chip is pressed",
                      page.get_attribute(f".cat-btn[data-cat='{cat}']", "aria-pressed") == "true")
            check("[B1] groups add up to the total", counts == total, f"{counts} vs {total}")
            page.click(".cat-btn[data-filter-type='photo']")
            appeal = set(page.locator(".species-card-link:visible").evaluate_all("els => els.map(e => e.dataset.photoAppeal)"))
            check("[B1] photogenic filter shows only photogenic birds", appeal <= {"high"}, str(appeal))
            page.click(".cat-btn[data-cat='all']")
            check("[B1] All brings every bird back", page.locator(".species-card-link:visible").count() == total)
            page.mouse.wheel(0, 3000)
            page.wait_for_timeout(400)
            if page.locator("#to-top").is_visible():
                page.click("#to-top")
                page.wait_for_timeout(1200)
                check("[B1] back-to-top returns to the top", page.evaluate("window.scrollY") < 200)
            page.screenshot(path=f"{OUT}/uf_results.png")
            # Radius links keep the place and date
            radius_links = page.locator("[aria-label='Search radius in miles'] a").evaluate_all(
                "els => els.map(e => e.href)")
            check("[B1] radius links keep place and date",
                  len(radius_links) == 3 and all(TODAY.isoformat() in h and "lat=" in h for h in radius_links),
                  str(radius_links[:2]))

        flow("[B1] results page", b1)

        # B2: far-off date: history notice, no now marker
        def b2():
            page = new_page()
            page.goto(f"{BASE}/results/?{urlencode(params('Cape May', 5, TODAY + dt.timedelta(days=60)))}")
            page.wait_for_selector(".species-card-link", timeout=180000)
            check("[B2] far date shows the history notice", page.locator("#history-notice").is_visible())
            check("[B2] far date has no now marker", page.locator(".ribbon-now").count() == 0)

        flow("[B2] far-off date", b2)

        # B3: tile -> species page -> back
        def b3():
            page = new_page()
            url = f"{BASE}/results/?{urlencode(params('Purdue', 2, TODAY))}"
            page.goto(url)
            page.wait_for_selector(".species-card-link", timeout=180000)
            tile = page.locator(".species-card-link").nth(2)
            tile_score = tile.locator(".score b").inner_text()
            tile.click()
            page.wait_for_selector("h1.display", timeout=60000)
            page_score = page.locator(".species-facts dd").first.inner_text().split()[0]
            check("[B3] clicked tile's score matches its page", tile_score == page_score, f"{tile_score} vs {page_score}")
            page.wait_for_timeout(2500)
            bio = page.locator("#wiki-bio").inner_text()
            check("[B3] Wikipedia summary loads", "Loading" not in bio and len(bio) > 80, bio[:80])
            page.screenshot(path=f"{OUT}/uf_species.png", full_page=True)
            page.click(".back-link")
            page.wait_for_selector(".species-card-link", timeout=180000)
            q = parse_qs(urlsplit(page.url).query)
            check("[B3] back link returns to the same search",
                  q.get("radius") == ["2"] and q.get("target_date") == [TODAY.isoformat()], page.url)

        flow("[B3] tile to species page and back", b3)

        # B4: home page: type, pick a suggestion, radius, date, recent places
        def b4():
            page = new_page()
            page.goto(BASE + "/")
            page.click(".radius-btn[data-radius='10']")
            check("[B4] radius chip toggles",
                  page.get_attribute(".radius-btn[data-radius='10']", "aria-pressed") == "true"
                  and page.get_attribute(".radius-btn[data-radius='5']", "aria-pressed") == "false")
            day = TODAY + dt.timedelta(days=3)
            page.fill("#target-date", day.isoformat())
            page.locator("#search-input").press_sequentially("Cape May", delay=80)
            page.wait_for_selector("#suggestions li, #suggestions button, #suggestions a", timeout=20000)
            n = page.locator("#suggestions li, #suggestions button, #suggestions a").count()
            check("[B4] typing shows place suggestions", n > 0)
            page.locator("#suggestions li, #suggestions button, #suggestions a").first.click()
            page.wait_for_url("**/results/**", timeout=30000)
            q = parse_qs(urlsplit(page.url).query)
            check("[B4] suggestion opens results with the chosen radius and date",
                  q.get("radius") == ["10"] and q.get("target_date") == [day.isoformat()] and "lat" in q, page.url)
            page.goto(BASE + "/")
            recent = page.locator("#search-chips li")
            check("[B4] recent places list the search", recent.count() >= 1 and "Cape May" in recent.first.inner_text(),
                  recent.first.inner_text() if recent.count() else "(none)")
            page.click("#search-input")
            past = page.locator("#suggestions .suggestion.is-past")
            check("[B4] an empty box offers past searches", past.count() == 1 and "Cape May" in past.first.inner_text(),
                  past.first.inner_text() if past.count() else "(none)")
            page.keyboard.type("ca")   # two letters: too few for the place search, so only past searches
            check("[B4] typing shows matching past searches at once",
                  page.locator("#suggestions .suggestion.is-past").count() == 1)
            page.keyboard.press("Escape")
            check("[B4] Escape closes the suggestions", page.locator("#suggestions").is_hidden())
            # Find birds button with typed text, no suggestion picked
            page.fill("#search-input", "")
            page.locator("#search-input").press_sequentially("Magee Marsh, Ohio", delay=60)
            page.click("#find-btn")
            page.wait_for_url("**/results/**", timeout=30000)
            check("[B4] Find birds goes to results for typed text", "lat=" in page.url, page.url)

        flow("[B4] home page", b4)

        # B5: use my location
        def b5():
            page = new_page(geolocation={"latitude": 40.4267, "longitude": -86.9271}, permissions=["geolocation"])
            page.goto(BASE + "/")
            page.click("#use-location")
            page.wait_for_url("**/results/**", timeout=30000)
            q = parse_qs(urlsplit(page.url).query)
            check("[B5] Use my location searches here",
                  q.get("lat", [""])[0].startswith("40.42") and q.get("lon", [""])[0].startswith("-86.92"), page.url)

        flow("[B5] use my location", b5)

        # B6: hotspot map
        def b6():
            page = new_page()
            page.goto(BASE + "/map/", wait_until="networkidle")
            page.fill("#map-address", "Cape May, NJ")
            with page.expect_response(lambda r: "/map/hotspots/" in r.url, timeout=60000) as resp:
                page.click("#search-btn")
            n = len(resp.value.json().get("hotspots", []))
            check("[B6] map search finds hotspots", n > 0, f"{n} hotspots")
            page.wait_for_timeout(4000)
            marks = page.locator(".hs-cluster, .hs-icon > .hs-badge").count()
            check("[B6] hotspots drawn on the map", marks > 0, f"{marks} markers")
            check("[B6] suggestions closed after search", not page.locator("#sugg-list").is_visible())
            panel_before = page.locator("#panel-body").inner_text()
            check("[B6] seasonal panel lists birds", len(panel_before) > 20, panel_before[:60])
            with page.expect_response(lambda r: "/map/seasonal/" in r.url, timeout=60000):
                page.locator("#month-slider").fill(str((TODAY.month + 5) % 12 + 1))
                page.locator("#month-slider").dispatch_event("change")
            page.wait_for_timeout(1500)
            check("[B6] month slider changes the seasonal panel",
                  page.locator("#panel-body").inner_text() != panel_before)
            page.locator(".leaflet-control-zoom-in").click()
            page.wait_for_timeout(800)
            page.locator(".leaflet-control-zoom-in").click()
            page.wait_for_timeout(2000)
            # Close the place pin's label so it can't cover a hotspot, then open one
            if page.locator(".leaflet-popup-close-button").count():
                page.locator(".leaflet-popup-close-button").first.click()
            # Leaflet keeps markers just outside the view in the page, and the
            # legend can cover some: pick one a user could actually click
            on_top = page.evaluate("""() => [...document.querySelectorAll('.hs-icon > .hs-badge')]
                .map((el, i) => {
                    const r = el.getBoundingClientRect();
                    const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
                    return hit && (hit === el || el.contains(hit)) ? i : -1;
                }).filter(i => i >= 0)""")
            if check("[B6] single hotspots visible after zooming in", bool(on_top)):
                page.locator(".hs-icon > .hs-badge").nth(on_top[len(on_top) // 2]).click()
                page.wait_for_timeout(800)
                popup = page.locator(".hs-popup")
                text = popup.first.inner_text() if popup.count() else ""
                check("[B6] hotspot popup opens with an eBird link", "Open in eBird" in text, text[:80])
                if "Last checklist" in text:
                    check("[B6] popup dates read like the rest of the site",
                          re.search(r"Last checklist: [A-Z][a-z]+ \d{1,2}, \d{4}", text) is not None, text)
            page.screenshot(path=f"{OUT}/uf_map.png")

        flow("[B6] hotspot map", b6)

        # B7: phone width, no sideways scrolling
        def b7():
            page = new_page(width=390)
            urls = {
                "home": BASE + "/",
                "results": f"{BASE}/results/?{urlencode(params('Cape May', 5, TODAY))}",
                "species": f"{BASE}/species/Junco hyemalis/?{urlencode(params('Purdue', 2, TODAY))}",
                "map": BASE + "/map/",
            }
            for name, url in urls.items():
                page.goto(url)
                if name == "results":
                    page.wait_for_selector(".species-card-link", timeout=180000)
                page.wait_for_timeout(1000)
                over = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                check(f"[B7] {name} fits a phone screen", over <= 1, f"{over}px too wide")
                page.screenshot(path=f"{OUT}/uf_phone_{name}.png", full_page=name != "results")

        flow("[B7] phone width", b7)

        # B8: bad or odd input
        def b8():
            r = requests.get(f"{BASE}/results/", timeout=30)
            check("[B8] results with no place explains itself", r.status_code == 200 and "missing a place" in r.text)
            r = requests.get(f"{BASE}/results/", params={"lat": "north", "lon": "-74"}, timeout=30)
            check("[B8] bad coordinates explain themselves", r.status_code == 200 and "missing a place" in r.text)
            r = requests.get(f"{BASE}/results/birds/", timeout=30)
            check("[B8] data API without a place is a 400", r.status_code == 400)
            p = params("Cape May", 5, TODAY)
            r = requests.get(f"{BASE}/results/", params={**p, "target_date": "not-a-date", "radius": "7"}, timeout=60)
            check("[B8] bad date and radius fall back to today",
                  r.status_code == 200 and f"{TODAY.strftime('%B')} {TODAY.day}, {TODAY.year}" in r.text,
                  f"status {r.status_code}")
            r = requests.get(f"{BASE}/species/Notabird imaginarius/", params=p, timeout=120)
            check("[B8] unknown species page doesn't crash", r.status_code == 200, f"status {r.status_code}")
            r = requests.get(f"{BASE}/species/Junco hyemalis/", timeout=60)
            check("[B8] species page without a search doesn't crash", r.status_code == 200, f"status {r.status_code}")
            r = requests.get(f"{BASE}/map/seasonal/", params={"lat": "x"}, timeout=30)
            check("[B8] seasonal API rejects bad input", r.status_code == 400)

        flow("[B8] bad input", b8)

        # B9: About this place
        def b9():
            for place, expect_region in (("Cape May", True), ("Anchorage", False)):
                for width in (1400, 390):
                    page = new_page(width=width)
                    page.goto(f"{BASE}/results/?{urlencode(params(place, 5, TODAY))}")
                    page.wait_for_selector("#place-body:not([hidden])", timeout=60000)
                    tag = f"[B9] {place} at {width}px"
                    check(f"{tag}: overview from Wikipedia",
                          page.locator(".place-overview a[href*='wikipedia.org']").count() == 1)
                    has_region = page.locator(".place-facts dt", has_text="Region").count() == 1
                    check(f"{tag}: region {'shown' if expect_region else 'left out outside the lower 48'}",
                          has_region == expect_region)
                    check(f"{tag}: terrain shown", page.locator(".place-facts dt", has_text="Terrain").count() == 1)
                    shares = [int(t.rstrip("%")) for t in page.locator(".cover-pct").all_inner_texts()]
                    check(f"{tag}: land cover adds up to 100%", sum(shares) == 100, str(shares))
                    lands = page.locator(".lands li").count()
                    check(f"{tag}: parks and refuges listed", 1 <= lands <= 6, f"{lands} places")
                    check(f"{tag}: sources credited", "PAD-US" in page.locator("#place-sources").inner_text())
                    over = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                    check(f"{tag}: fits the screen", over <= 1, f"{over}px too wide")
                    page.locator("#place-profile").screenshot(path=f"{OUT}/uf_place_{place.split()[0].lower()}_{width}.png")

            # The birds never wait for the place lookup, and a failed lookup just hides the section
            page = new_page()
            held = []
            page.route("**/results/place/**", lambda route: held.append(route))  # never answered while we look
            page.goto(f"{BASE}/results/?{urlencode(params('Cape May', 5, TODAY))}")
            page.wait_for_selector(".species-card-link", timeout=180000)
            check("[B9] birds load while the place is still being looked up",
                  len(held) == 1 and page.locator("#place-status").is_visible())
            page.close()
            page = new_page()
            page.route("**/results/place/**", lambda route: route.abort())
            page.goto(f"{BASE}/results/?{urlencode(params('Cape May', 5, TODAY))}")
            page.wait_for_selector(".species-card-link", timeout=180000)
            page.wait_for_timeout(500)
            check("[B9] a failed place lookup hides the section", page.locator("#place-profile").is_hidden())
            # The page logs the failure it was made to have; that's not a script error
            errors[:] = [e for e in errors if "BirdLens place error" not in e]

            r = requests.get(f"{BASE}/results/place/", params={"lat": "north", "lon": "-74"}, timeout=30)
            check("[B9] place API rejects bad coordinates", r.status_code == 400)
            r = requests.get(f"{BASE}/results/place/", params={"lat": "95", "lon": "-74"}, timeout=30)
            check("[B9] place API rejects a latitude off the globe", r.status_code == 400)

        flow("[B9] about this place", b9)

        # B10: species field guide: season chart, sounds, field notes
        def b10():
            birds = [
                ("Junco hyemalis", "Dark-eyed Junco", "Purdue", 2),
                ("Buteo platypterus", "Broad-winged Hawk", "Cape May", 5),
            ]
            for width in (1400, 390):
                for sci, common, place, radius in birds:
                    tag = f"[B10] {common} at {place}, {width}px"
                    page = new_page(width)
                    page.goto(f"{BASE}/species/{sci}/?{urlencode(params(place, radius, TODAY))}")
                    page.wait_for_function(
                        "document.querySelector('#listen-status').textContent.indexOf('Finding') < 0"
                        " && document.querySelector('#season-status').hidden",
                        timeout=60000,
                    )
                    check(f"{tag}: season chart shown", page.locator("#season-body").is_visible())
                    summary = page.locator("#season-summary").inner_text()
                    check(f"{tag}: season summary", summary.startswith(("Best here", "Here all year")), summary)
                    log("INFO", f"{tag}: season", summary)
                    check(f"{tag}: 52 weeks", page.locator("#season-chart .scol").count() == 52)
                    mark = page.locator("#season-trip-mark").bounding_box()
                    check(f"{tag}: trip marker on screen", mark and mark["x"] >= 0 and mark["x"] + mark["width"] <= width,
                          str(mark))
                    chart = page.locator("#season-chart")
                    chart.scroll_into_view_if_needed()
                    box = chart.bounding_box()
                    page.mouse.move(box["x"] + box["width"] * 0.98, box["y"] + box["height"] * 0.9)
                    tip = page.locator("#season-tip")
                    tip_box = tip.bounding_box()
                    check(f"{tag}: hovering a week explains it", tip.inner_text().startswith("Week of"), tip.inner_text())
                    check(f"{tag}: week tip stays on screen",
                          tip_box and tip_box["x"] >= 0 and tip_box["x"] + tip_box["width"] <= width, str(tip_box))
                    sources = page.eval_on_selector_all("#sounds audio", "els => els.map(e => e.getAttribute('src'))")
                    check(f"{tag}: recordings to play", 1 <= len(sources) <= 3 and all(sources), str(sources))
                    check(f"{tag}: playback note", page.locator(".playback-note").is_visible())
                    check(f"{tag}: where to look", len(page.locator("#where-h ~ .note-text").first.inner_text()) > 40)
                    check(f"{tag}: photo notes", page.locator(".photo-notes dd").count() == 4)
                    over = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                    check(f"{tag}: fits the screen", over <= 1, f"{over}px too wide")
                    page.screenshot(path=f"{OUT}/uf_species_{sci.split()[0].lower()}_{width}.png", full_page=True)
                    page.close()

            # Outside the lower 48: no chart, but sounds and notes still load
            page = new_page()
            page.goto(f"{BASE}/species/Corvus corax/?{urlencode(params('Anchorage', 10, TODAY))}")
            page.wait_for_function("document.querySelector('#listen-status').textContent.indexOf('Finding') < 0",
                                   timeout=60000)
            page.wait_for_function("document.querySelector('#season-status').textContent.indexOf('Reading') < 0",
                                   timeout=60000)
            check("[B10] Alaska explains there's no chart",
                  "lower 48" in page.locator("#season-status").inner_text() and page.locator("#season-body").is_hidden())
            check("[B10] Alaska still has recordings", page.locator("#sounds audio").count() >= 1)

            r = requests.get(f"{BASE}/species/Junco hyemalis/guide/",
                             params={"common_name": "Dark-eyed Junco", "lat": "north", "lon": "-86"}, timeout=60)
            check("[B10] guide ignores a bad place", r.status_code == 200 and r.json()["season"] is None)

        flow("[B10] species field guide", b10)

        # B11: Learn: read the guides in order, then the ear-training quiz from a search
        def b11():
            for width in (1400, 390):
                tag = f"[B11] {width}px"
                page = new_page(width)
                page.goto(BASE + "/")
                page.click("text=Learn")
                check(f"{tag}: Learn is in the main menu", page.url.endswith("/learn/"), page.url)
                titles = [t.strip() for t in page.locator(".guide-title").all_inner_texts()]
                check(f"{tag}: Learn lists seven guides", len(titles) == 7, str(titles))
                page.locator(".guide-item").first.click()
                read = []
                while True:
                    read.append(page.locator("h1").inner_text().strip())
                    over = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                    check(f"{tag}: '{read[-1]}' fits the screen", over <= 1, f"{over}px too wide")
                    following = page.locator(".article-pager-link.is-next")
                    if not following.count():
                        break
                    following.click()
                check(f"{tag}: Next walks through every guide in order", read == titles, f"{read} vs {titles}")

                # From a search's results page to the quiz, and through one round
                page.goto(f"{BASE}/results/?{urlencode(params('Cape May', 5, TODAY))}")
                page.click("text=Learn their sounds")
                page.wait_for_selector("#quiz-begin", state="visible", timeout=90000)
                check(f"{tag}: quiz opens for the search", "Cape May" in page.locator("h1").inner_text())
                log("INFO", f"{tag}: quiz", page.locator("#quiz-intro").inner_text())
                page.click("#quiz-begin")
                asked = 0
                while True:
                    page.wait_for_selector(".quiz-choice", timeout=10000)
                    names = page.locator(".quiz-choice").all_inner_texts()
                    if asked == 0:
                        check(f"{tag}: four different answers", len(set(names)) == 4, str(names))
                        check(f"{tag}: a recording to play", bool(page.locator("#quiz-audio").get_attribute("src")))
                    page.locator(".quiz-choice").nth(asked % 4).click()
                    verdict = page.locator(".quiz-verdict").inner_text()
                    right = page.locator(".quiz-choice.is-right").inner_text().rstrip(" ✓")
                    if asked == 0:
                        check(f"{tag}: answer names the bird", right in verdict, f"{right!r} vs {verdict!r}")
                    asked += 1
                    label = page.locator("#quiz-next").inner_text()
                    page.click("#quiz-next")
                    if label != "Next":
                        break
                result = page.locator("#quiz-result").inner_text()
                check(f"{tag}: round ends with a score", re.fullmatch(rf"You knew \d+ of {asked}\.", result) is not None, result)
                check(f"{tag}: study list shows the quiz's birds", page.locator(".study-bird").count() >= asked)
                over = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                check(f"{tag}: quiz fits the screen", over <= 1, f"{over}px too wide")
                page.screenshot(path=f"{OUT}/uf_quiz_{width}.png", full_page=True)
                page.close()

        flow("[B11] learn", b11)

        # B12: links out of the map and the parks list, and the score's parts
        def b12():
            def query(url):
                return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}

            page = new_page()
            page.goto(BASE + "/map/", wait_until="networkidle")
            page.fill("#map-address", "Cape May, NJ")
            with page.expect_response(lambda r: "/map/hotspots/" in r.url, timeout=60000):
                page.click("#search-btn")
            page.wait_for_function("document.querySelectorAll('#panel-body .cat-birds a').length > 0", timeout=60000)

            # "and N more" shows the whole group
            more = page.locator("#panel-body button.more").first
            if more.count():
                index = more.evaluate("b => [...document.querySelectorAll('#panel-body li.cat-row')].indexOf(b.closest('li'))")
                row = page.locator("#panel-body li.cat-row").nth(index)
                hidden = int(re.search(r"\d+", more.inner_text()).group())
                before = row.locator("a").count()
                more.click()
                toggle = row.locator("button.more")
                check("[B12] 'and N more' shows the rest of the group",
                      row.locator("a").count() == before + hidden and toggle.inner_text().strip() == "show fewer"
                      and toggle.get_attribute("aria-expanded") == "true")
                check("[B12] the toggle keeps focus after expanding",
                      toggle.evaluate("b => document.activeElement === b"))
                toggle.click()
                check("[B12] 'show fewer' folds the group back",
                      row.locator("a").count() == before and row.locator("button.more").inner_text().startswith("and ")
                      and row.locator("button.more").get_attribute("aria-expanded") == "false")

            # A bird in the panel opens its general page
            bird = page.locator("#panel-body .cat-birds a").first
            name = bird.inner_text()
            bird.click()
            page.wait_for_load_state()
            check("[B12] a map bird opens its own page", "/species/" in page.url and "lat=" not in page.url, page.url)
            check("[B12] the bird's page names it", page.locator("h1").inner_text().strip() == name,
                  f"{page.locator('h1').inner_text()!r} vs {name!r}")
            check("[B12] the bird's page has no score without a place", page.locator(".species-facts").count() == 0)
            check("[B12] the bird's page has a photo", page.locator(".species-photo img").count() == 1)
            page.wait_for_function("document.querySelector('#listen-status').textContent.indexOf('Finding') < 0",
                                   timeout=60000)
            check("[B12] the bird's page plays its sounds", page.locator("#sounds audio").count() >= 1)
            check("[B12] the bird's page offers to plan a trip", page.locator(".plan-prompt .btn").is_visible())
            page.screenshot(path=f"{OUT}/uf_bird_general.png", full_page=True)
            page.locator("#back-link").click()
            page.wait_for_url("**/map/**", timeout=10000)
            check("[B12] Back returns to the map", "/map/" in page.url, page.url)

            # A hotspot popup's name plans a 2-mile shoot there today
            page.goto(BASE + "/map/", wait_until="networkidle")
            page.fill("#map-address", "Cape May, NJ")
            with page.expect_response(lambda r: "/map/hotspots/" in r.url, timeout=60000):
                page.click("#search-btn")
            page.wait_for_timeout(3000)
            for _ in range(2):
                page.locator(".leaflet-control-zoom-in").click()
                page.wait_for_timeout(900)
            if page.locator(".leaflet-popup-close-button").count():
                page.locator(".leaflet-popup-close-button").first.click()
            on_top = page.evaluate("""() => [...document.querySelectorAll('.hs-icon > .hs-badge')]
                .map((el, i) => {
                    const r = el.getBoundingClientRect();
                    const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
                    return hit && (hit === el || el.contains(hit)) ? i : -1;
                }).filter(i => i >= 0)""")
            if check("[B12] a hotspot to open", bool(on_top)):
                page.locator(".hs-icon > .hs-badge").nth(on_top[0]).click()
                link = page.locator(".hs-popup a.hs-pop-name")
                link.wait_for(timeout=5000)
                spot = link.inner_text().strip()
                plan_href = page.locator(".hs-popup a.hs-pop-link", has_text="Plan a shoot here").get_attribute("href")
                link.click()
                page.wait_for_load_state()
                q = query(page.url)
                check("[B12] hotspot name opens a search there", "/results/" in page.url and q.get("display_name") == spot, page.url)
                check("[B12] ... within 2 miles, today", q.get("radius") == "2" and q.get("target_date") == TODAY.isoformat(), str(q))
                check("[B12] ... and the results page names the hotspot", spot in page.locator("h1").inner_text())

                # "Plan a shoot here" opens the planner with the hotspot filled in
                sent = query(plan_href)
                check("[B12] 'Plan a shoot here' goes to the planner",
                      urlsplit(plan_href).path == "/" and sent.get("place") == spot and sent.get("radius") == "2", plan_href)
                page.goto(BASE + plan_href)
                check("[B12] ... with the hotspot in the box", page.input_value("#search-input") == spot,
                      page.input_value("#search-input"))
                check("[B12] ... and 2 miles picked", page.get_attribute(".radius-btn[data-radius='2']", "aria-pressed") == "true")
                day = TODAY + dt.timedelta(days=4)
                page.click(".radius-btn[data-radius='5']")
                page.fill("#target-date", day.isoformat())
                page.screenshot(path=f"{OUT}/b12_planner_from_map.png")
                page.click("#find-btn")
                page.wait_for_url("**/results/**", timeout=30000)
                q = query(page.url)
                check("[B12] ... then searches the hotspot itself, with the day and radius picked there",
                      q.get("display_name") == spot and q.get("lat") == sent.get("lat") and q.get("lon") == sent.get("lon")
                      and q.get("radius") == "5" and q.get("target_date") == day.isoformat(), str(q))

            # A park's "Find birds here" in "About this place" opens a 2-mile search there, on the trip's date
            trip = TODAY + dt.timedelta(days=10)
            page.goto(f"{BASE}/results/?{urlencode(params('Cape May', 5, trip))}")
            find_birds = ".lands .land-links a[href*='/results/']"
            page.wait_for_selector(find_birds, timeout=90000)
            park = page.locator(".lands li", has=page.locator(find_birds)).first
            park_name = park.locator(".land-name").inner_text().strip()
            maps = park.locator(".land-links a[href*='google.com/maps']")
            check("[B12] a park links to Google Maps, in a new tab",
                  maps.count() == 1 and maps.get_attribute("target") == "_blank")
            park.locator(find_birds).click()
            page.wait_for_load_state()
            q = query(page.url)
            check("[B12] a park opens a search there", q.get("display_name") == park_name and q.get("radius") == "2", str(q))
            check("[B12] ... on the trip's date", q.get("target_date") == trip.isoformat(), str(q))

            # Beside a bird's score, the parts that make it up
            page.goto(f"{BASE}/results/?{urlencode(params('Cape May', 5, TODAY))}")
            page.wait_for_selector(".species-card-link", timeout=180000)
            page.locator(".species-card-link").first.click()
            page.wait_for_load_state()
            adds = page.locator(".score-adds li").all_inner_texts()
            check("[B12] the score lists its parts", len(adds) >= 2, str(adds))
            total = sum(Decimal(re.search(r"\+(\d\.\d\d)", a).group(1)) for a in adds if "+" in a)
            score = Decimal(page.locator(".species-facts dd").first.inner_text().split()[0])
            water = any("×" in a for a in adds)
            check("[B12] the parts add up to the score", water or total == score, f"{adds} vs {score}")
            page.close()

        flow("[B12] links from the map and parks, score parts", b12)

        # B13: the migration map, opened from a bird's page for a spring trip
        def b13():
            trip = dt.date(TODAY.year + 1, 5, 12)
            search = params("Cape May", 5, trip)
            trip_week = str(min(trip.isocalendar().week, 52))

            def state(page):
                return page.evaluate("""() => ({
                    week: document.getElementById('mig-week').value,
                    label: document.getElementById('mig-week-name').textContent,
                    valuetext: document.getElementById('mig-week').getAttribute('aria-valuetext'),
                    pressed: [...document.querySelectorAll('#mig-season button[aria-pressed=true]')]
                        .map(b => b.dataset.season),
                    now: document.getElementById('mig-now').textContent,
                })""")

            for width in (1400, 390):
                tag = f"[B13 {width}px]"
                page = new_page(width)
                page.goto(f"{BASE}/species/Buteo%20platypterus/?{urlencode(search)}")
                link = page.locator(".across a")
                check(f"{tag} the bird's page links its migration map", link.count() == 1)
                link.click()
                page.wait_for_load_state()
                q = {k: v[0] for k, v in parse_qs(urlsplit(page.url).query).items()}
                check(f"{tag} ... carrying the search", urlsplit(page.url).path.endswith("/migration/")
                      and q.get("target_date") == trip.isoformat() and q.get("lat") == str(search["lat"]), page.url)
                page.wait_for_selector("#mig-controls:not([hidden])", timeout=60000)
                page.wait_for_timeout(1500)

                s = state(page)
                check(f"{tag} starts at the trip's week", s["week"] == trip_week, str(s))
                check(f"{tag} ... with spring's arrows", s["pressed"] == ["spring"], str(s))
                check(f"{tag} the slider reads its week", s["valuetext"] == "Week of " + s["label"], str(s))
                check(f"{tag} says where it is that week", "shaded in" in s["now"], s["now"])
                check(f"{tag} pins the trip's place", "Cape May" in page.locator(".mig-pin-label").inner_text())
                check(f"{tag} draws arrowheads", page.locator(".mig-arrowhead").count() >= 1)
                # The base map comes from Stadia Maps, so give it time to arrive
                base_map = ("document.querySelectorAll('.leaflet-labels-pane canvas').length === 1"
                            " || document.querySelectorAll('.leaflet-tile').length > 0")
                try:
                    page.wait_for_function(base_map, timeout=20000)
                except PlaywrightTimeoutError:
                    pass
                check(f"{tag} the names sit above the shading", page.evaluate(base_map),
                      "no base map after 20 s: is Stadia Maps reachable?")
                spring = page.locator(".mig-group", has=page.locator("h3", has_text="Spring")).inner_text()
                fall = page.locator(".mig-group", has=page.locator("h3", has_text="Fall")).inner_text()
                check(f"{tag} spring paths head north", "flyway" in spring and " north" in spring, spring[:200])
                check(f"{tag} fall paths head south", "flyway" in fall and " south" in fall, fall[:200])
                check(f"{tag} no 'show that week' at the trip's week", page.locator("#mig-back").is_hidden())

                # Fall jumps to the start of fall's arrows, and back again
                page.click("#mig-season button[data-season=fall]")
                s = state(page)
                check(f"{tag} Fall jumps into fall", int(s["week"]) >= 27 and s["pressed"] == ["fall"], str(s))
                page.click("#mig-back")
                check(f"{tag} 'Show that week' returns to the trip", state(page)["week"] == trip_week)

                # Play moves through the weeks; Pause stops it
                page.click("#mig-play")
                page.wait_for_timeout(1400)
                page.click("#mig-play")
                played = state(page)["week"]
                page.wait_for_timeout(700)
                check(f"{tag} Play moves the weeks on, Pause stops them",
                      int(played) > int(trip_week) and state(page)["week"] == played, played)

                over = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                check(f"{tag} fits the screen", over <= 1, f"{over}px too wide")
                page.screenshot(path=f"{OUT}/b13_bwha_{width}.png", full_page=True)

                page.click(".back-link")
                page.wait_for_load_state()
                check(f"{tag} Back returns to the bird for the same trip",
                      "/species/Buteo%20platypterus/" in page.url and f"target_date={trip.isoformat()}" in page.url, page.url)
                page.close()

            # A resident: no arrows, and the page says why
            page = new_page()
            page.goto(f"{BASE}/species/Cardinalis%20cardinalis/migration/")
            page.wait_for_selector("#mig-controls:not([hidden])", timeout=60000)
            check("[B13] a resident gets no arrows", page.locator(".mig-group").count() == 0
                  and page.locator("#mig-season").is_hidden() and page.locator("#mig-arrow-key").is_hidden())
            check("[B13] ... and says why", "stays in much the same places" in page.locator("#mig-note").inner_text())
            page.close()

            # An owl's shifts run against the season: drawn, but marked and explained
            page = new_page()
            page.goto(f"{BASE}/species/Bubo%20virginianus/migration/")
            page.wait_for_selector("#mig-controls:not([hidden])", timeout=60000)
            tags = page.locator(".mig-paths .mig-against").count()
            check("[B13] an owl's paths against the season are marked", tags >= 1 and tags == page.locator(".mig-paths li").count(),
                  f"{tags} marked of {page.locator('.mig-paths li').count()}")
            check("[B13] ... and explained", page.locator("#mig-against-note").is_visible())
            moving = page.request.get(f"{BASE}/migration/moving/").json()["birds"]
            names = [b["name"] for b in moving]
            check("[B13] ... and left out of the Migration page's list",
                  "Great Horned Owl" not in names and "Broad-winged Hawk" in names)
            check("[B13] ... which lists no path against the season", not any(
                (p["season"] == "spring" and p["direction"].startswith("south"))
                or (p["season"] == "fall" and p["direction"].startswith("north"))
                for b in moving for p in b["paths"]))
            page.close()

            # A migrant's map has no such note
            page = new_page()
            page.goto(f"{BASE}/species/Buteo%20platypterus/migration/")
            page.wait_for_selector("#mig-controls:not([hidden])", timeout=60000)
            check("[B13] a migrant's map has no 'against the season' note",
                  page.locator(".mig-against").count() == 0 and page.locator("#mig-against-note").is_hidden())
            page.close()

        flow("[B13] migration map", b13)

        # B14: the Birds page: search as you type, groups, show all and fewer
        def b14():
            for width in (1400, 390):
                tag = f"[B14 {width}px]"
                page = new_page(width)
                page.goto(f"{BASE}/birds/")
                rows = page.locator(".bird-row")
                status = page.locator("#bird-status")

                def typed(text, wait_for):
                    page.fill("#bird-q", text)
                    page.wait_for_function("t => document.getElementById('bird-status').textContent.includes(t)",
                                           arg=wait_for, timeout=10000)
                    return status.inner_text()

                check(f"{tag} Birds is the page the menu marks",
                      page.locator('.site-links a[aria-current="page"]').inner_text() == "Birds")
                check(f"{tag} lists the most reported birds first",
                      rows.count() == 30 and "most reported first" in status.inner_text(), status.inner_text())
                first = rows.first.locator(".bird-row-name").inner_text()
                check(f"{tag} ... starting with a common bird",
                      first in ("Northern Cardinal", "American Robin", "Mourning Dove", "American Crow"), first)

                said = typed("owl", "owl")
                names = page.locator(".bird-row-name").all_inner_texts()
                # Northern Boobook is an owl without the word in its name
                check(f"{tag} typing 'owl' finds owls", " match “owl”" in said
                      and all("Owl" in n or n == "Northern Boobook" for n in names), f"{said} {names}")
                check(f"{tag} ... the commonest first", names[:1] == ["Great Horned Owl"], str(names[:3]))
                check(f"{tag} ... and the address keeps the search", "q=owl" in page.url, page.url)
                chips = page.locator(".bird-groups .chip").all_inner_texts()
                check(f"{tag} ... offering only the groups with owls", len(chips) == 2, str(chips))

                said = typed("cardnal", "cardnal")
                check(f"{tag} a misspelling finds the bird", "“cardinal”" in said
                      and page.locator(".bird-row-name").first.inner_text() == "Northern Cardinal", said)
                said = typed("zzzz", "zzzz")
                check(f"{tag} nothing found says what to try", "No birds match" in said and rows.count() == 0, said)

                said = typed("", "most reported first")
                page.click('.bird-groups .chip[data-group="warbler"]')
                page.wait_for_function("document.getElementById('bird-status').textContent.includes('warblers')")
                chip = page.locator('.bird-groups .chip[aria-current="true"]')
                check(f"{tag} a group shows only its birds",
                      chip.get_attribute("data-group") == "warbler" and rows.count() == 30, status.inner_text())
                check(f"{tag} ... and keeps focus on its button",
                      page.evaluate("document.activeElement.dataset.group") == "warbler")
                total = int(status.inner_text().split()[0].replace(",", ""))
                page.click(".bird-more")
                page.wait_for_function("n => document.querySelectorAll('.bird-row').length === n", arg=total)
                more = page.locator(".bird-more")
                check(f"{tag} 'Show all' shows every warbler", rows.count() == total and more.inner_text() == "Show fewer",
                      f"{rows.count()} of {total}")
                check(f"{tag} ... with focus on 'Show fewer'",
                      page.evaluate("document.activeElement.textContent.trim()") == "Show fewer")
                more.click()
                page.wait_for_function("document.querySelectorAll('.bird-row').length === 30")
                check(f"{tag} 'Show fewer' folds the list back", more.inner_text().startswith("Show all"))

                # A search keeps the group, and offers the rest when the group has none
                said = typed("sandhill crane", "sandhill crane")
                check(f"{tag} a search in a group says when the group has none",
                      said.startswith("None of the warblers match") and rows.count() == 0, said)
                page.click("#bird-status a")
                page.wait_for_function("document.querySelectorAll('.bird-row').length > 0")
                check(f"{tag} ... and its link shows every group",
                      page.locator('.bird-groups .chip[aria-current="true"]').get_attribute("data-group") == "")
                page.locator(".bird-row-name").first.click()
                page.wait_for_load_state()
                check(f"{tag} a bird opens its own page", "/species/Antigone%20canadensis/" in page.url
                      and page.locator("h1").inner_text().strip() == "Sandhill Crane", page.url)
                page.go_back()
                page.wait_for_load_state()
                check(f"{tag} Back returns to the search", page.input_value("#bird-q") == "sandhill crane"
                      and page.locator(".bird-row-name").first.inner_text() == "Sandhill Crane", page.url)
                page.locator(".bird-row-map a").first.click()
                page.wait_for_selector("#mig-controls:not([hidden])", timeout=60000)
                check(f"{tag} its migration map opens", "/species/Antigone%20canadensis/migration/" in page.url, page.url)
                page.go_back()
                page.wait_for_load_state()

                typed("rock pigeon", "rock pigeon")
                check(f"{tag} a bird the data can't measure says so",
                      "domestic" in page.locator(".bird-row-share").first.inner_text()
                      and page.locator(".bird-row-map a").count() == 0)
                typed("great gray owl", "great gray owl")
                check(f"{tag} a bird eBird hides says so",
                      "Hidden by eBird" in page.locator(".bird-row-share").first.inner_text())

                over = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                check(f"{tag} fits the screen", over <= 1, f"{over}px too wide")
                typed("", "most reported first")
                page.screenshot(path=f"{OUT}/b14_birds_{width}.png", full_page=True)
                page.close()

        flow("[B14] birds page", b14)

        # B15: the Migration page: who's on the move, by week, region and group
        def b15():
            this_week = min(TODAY.isocalendar().week, 52)

            def state(page):
                return page.evaluate("""() => ({
                    week: Number(document.getElementById('move-chart').getAttribute('aria-valuenow')),
                    label: document.getElementById('moving-week-name').textContent,
                    heading: document.getElementById('moving-count').textContent,
                    rows: document.querySelectorAll('#move-list .move-row').length,
                    empty: !document.getElementById('moving-empty').hidden,
                    search: location.search,
                })""")

            for width in (1400, 390):
                tag = f"[B15 {width}px]"
                page = new_page(width)
                page.goto(f"{BASE}/migration/")
                page.wait_for_selector("#moving-body:not([hidden])", timeout=120000)
                check(f"{tag} Migration is the page the menu marks",
                      page.locator('.site-links a[aria-current="page"]').inner_text() == "Migration")
                s = state(page)
                check(f"{tag} starts at this week", s["week"] == this_week, str(s))
                if s["empty"]:
                    check(f"{tag} a quiet week says so", s["heading"].startswith("No birds on the move"), s["heading"])
                    page.click("#moving-ahead")
                    s = state(page)
                    check(f"{tag} ... and goes on to the next week with birds moving", s["rows"] > 0, str(s))
                else:
                    check(f"{tag} lists the birds on the move", s["rows"] > 0, str(s))

                page.click('#move-chart .mcol[data-week="19"]')
                s = state(page)
                check(f"{tag} a bar picks its week", s["week"] == 19 and "the week of May" in s["heading"]
                      and "week=19" in s["search"], str(s))
                moving = int(s["heading"].split()[0].replace(",", ""))
                details = page.locator(".move-row-detail").all_inner_texts()
                check(f"{tag} ... with up to 30 birds heading north", s["rows"] == min(moving, 30)
                      and sum("Heading north" in d for d in details) > len(details) / 2, str(details[:3]))
                page.focus("#move-chart")
                page.keyboard.press("ArrowRight")
                s = state(page)
                check(f"{tag} the arrow keys move a week", s["week"] == 20, str(s))

                page.select_option("#moving-where", "Atlantic")
                s = state(page)
                check(f"{tag} a region narrows the list", "in the East" in s["heading"]
                      and "where=Atlantic" in s["search"], str(s))
                page.click('#moving-groups button[data-group="warbler"]')
                s = state(page)
                check(f"{tag} a group narrows it again", " warblers on the move in the East" in s["heading"], s["heading"])
                check(f"{tag} ... and keeps focus on its button",
                      page.evaluate("document.activeElement.dataset.group") == "warbler")

                page.click('#moving-groups button[data-group=""]')
                total = int(state(page)["heading"].split()[0].replace(",", ""))
                more = page.locator("#move-more")
                if check(f"{tag} more than 30 birds to show", total > 30 and more.is_visible(), str(total)):
                    more.click()
                    check(f"{tag} 'Show all' shows them all", state(page)["rows"] == total
                          and more.inner_text() == "Show fewer" and more.get_attribute("aria-expanded") == "true")
                    more.click()
                    check(f"{tag} 'Show fewer' folds them back", state(page)["rows"] == 30)

                link = page.locator(".move-row-name").first
                name = link.inner_text()
                check(f"{tag} a bird's map opens at the week picked", link.get_attribute("href").endswith("?week=20"))
                link.click()
                page.wait_for_selector("#mig-controls:not([hidden])", timeout=60000)
                check(f"{tag} ... on its map", page.locator("#mig-week").input_value() == "20"
                      and "You picked the week of" in page.locator("#mig-jump").inner_text()
                      and name in page.locator("h1").inner_text(), page.url)
                check(f"{tag} ... whose back link returns to Migration",
                      page.locator(".back-link").inner_text() == "Back to Migration")
                page.click(".back-link")
                page.wait_for_selector("#moving-body:not([hidden])", timeout=60000)
                check(f"{tag} ... at the same week", state(page)["week"] == 20, page.url)

                page.fill("#map-find-q", "crane")
                page.wait_for_selector("#map-find-results .map-find-hit", timeout=10000)
                hits = page.locator(".map-find-hit")
                check(f"{tag} the search finds migration maps", "Sandhill Crane" in hits.all_inner_texts()
                      and hits.first.get_attribute("href").endswith("?week=20"), str(hits.all_inner_texts()))

                over = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                check(f"{tag} fits the screen", over <= 1, f"{over}px too wide")
                page.screenshot(path=f"{OUT}/b15_migration_{width}.png", full_page=True)
                page.close()

        flow("[B15] migration page", b15)

        # B16: one place history for the planner and the map
        def b16():
            page = new_page()
            page.goto(BASE + "/map/", wait_until="networkidle")
            check("[B16] no recent places before any search", page.locator("#map-recent").is_hidden())
            page.locator("#map-address").press_sequentially("Cape May", delay=60)
            page.wait_for_selector("#sugg-list .suggestion", timeout=20000)
            with page.expect_response(lambda r: "/map/hotspots/" in r.url, timeout=60000):
                page.locator("#sugg-list .suggestion").first.click()
            chips = page.locator("#map-recent-list .chip")
            check("[B16] the map lists the place it searched",
                  chips.count() == 1 and "Cape May" in chips.first.inner_text()
                  and chips.first.get_attribute("aria-current") == "true",
                  str(chips.all_inner_texts()))

            # The planner offers the map's search, then remembers its own
            page.goto(BASE + "/")
            check("[B16] the planner's recent places include the map's search",
                  "Cape May" in page.locator("#search-chips").inner_text())
            page.click("#search-input")
            past = page.locator("#suggestions .suggestion.is-past")
            check("[B16] the planner's empty box offers the map's search",
                  past.count() == 1 and "Cape May" in past.first.inner_text())
            page.screenshot(path=f"{OUT}/b16_planner_past_1400.png")
            page.keyboard.press("Escape")   # the open list covers the radius chips
            page.click(".radius-btn[data-radius='10']")
            page.locator("#search-input").press_sequentially("Hawk Mountain", delay=60)
            page.wait_for_selector("#suggestions .suggestion:not(.is-past)", timeout=20000)
            page.locator("#suggestions .suggestion:not(.is-past)").first.click()
            page.wait_for_url("**/results/**", timeout=30000)

            # Back on the map: both places, newest first, offered as chips and in the box
            page.goto(BASE + "/map/", wait_until="networkidle")
            texts = page.locator("#map-recent-list .chip").all_inner_texts()
            check("[B16] the map lists the planner's search first", len(texts) == 2 and "Hawk Mountain" in texts[0]
                  and "Cape May" in texts[1], str(texts))
            page.click("#map-address")
            check("[B16] the map's empty box offers both places",
                  page.locator("#sugg-list .suggestion.is-past").count() == 2)
            page.keyboard.type("haw")
            items = page.locator("#sugg-list .suggestion").all_inner_texts()
            check("[B16] typing offers the matching past search first", bool(items) and "Hawk Mountain" in items[0],
                  str(items))
            page.screenshot(path=f"{OUT}/b16_map_typing_1400.png")
            page.keyboard.press("Escape")

            # A chip searches its place again; the chips keep their order
            with page.expect_response(lambda r: "/map/hotspots/" in r.url, timeout=60000):
                page.locator("#map-recent-list .chip", has_text="Cape May").click()
            texts_after = page.locator("#map-recent-list .chip").all_inner_texts()
            current = page.locator("#map-recent-list .chip[aria-current='true']")
            check("[B16] a chip searches its place, and the chips stay put",
                  texts_after == texts and current.count() == 1 and "Cape May" in current.inner_text(),
                  str(texts_after))
            check("[B16] ... with the place in the box", "Cape May" in page.input_value("#map-address"))

            # From the keyboard: an empty box, down arrow, Enter
            page.fill("#map-address", "")
            page.focus("#map-address")
            page.keyboard.press("ArrowDown")
            check("[B16] the down arrow moves into the suggestions",
                  page.evaluate("document.activeElement.classList.contains('suggestion')"))
            with page.expect_response(lambda r: "/map/hotspots/" in r.url, timeout=60000):
                page.keyboard.press("Enter")
            check("[B16] Enter on a suggestion searches it", page.locator("#sugg-list").is_hidden())

            for width in (1400, 390):
                page.set_viewport_size({"width": width, "height": 900})
                page.wait_for_timeout(500)
                over = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                check(f"[B16] the map with recent places fits {width}px", over <= 1, f"{over}px too wide")
                page.screenshot(path=f"{OUT}/b16_map_recent_{width}.png")
            page.goto(BASE + "/")
            page.click("#search-input")
            over = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
            check("[B16] the planner with suggestions fits 390px", over <= 1, f"{over}px too wide")
            page.screenshot(path=f"{OUT}/b16_planner_past_390.png", full_page=True)
            page.close()

        flow("[B16] one place history for the planner and the map", b16)

        b.close()
        for miss in sorted(outside_misses):
            log("INFO", "[browser] another site didn't serve a file (photos, map tiles)", miss[:200])
        if errors:
            for e in sorted(set(errors)):
                log("FAIL", "[browser] script error", e[:300])
        else:
            log("PASS", "[browser] no script errors on any page")


if __name__ == "__main__":
    Path(OUT).mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    for place, radius, day, label in ([] if ONLY else SCENARIOS):
        try:
            run_search(place, radius, day, label)
        except Exception as e:
            log("FAIL", f"[{place} {radius}mi {day} {label}] crashed", f"{type(e).__name__}: {e}")
            traceback.print_exc()
    browser_flows()
    print("\n=== REVIEW (needs judgment) ===")
    print("\n".join(review))
    fails = [line for line in lines if line.startswith("FAIL")]
    passes = [line for line in lines if line.startswith("PASS")]
    print(f"\n=== {len(passes)} passed, {len(fails)} failed in {time.perf_counter() - started:.0f}s ===")
    print("\n".join(fails))
