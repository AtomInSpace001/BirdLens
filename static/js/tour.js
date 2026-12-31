/* LeBird's tours: a few stops round the real pages. Each lights one part of a page and
   says what it's for on a card beside it, and LeBird flies from one to the next. The words
   and the parts are in birds/guide.py. js/help.js loads this once a tour is asked for or
   under way, and remembers how far it has got, so it can go on from page to page.

   The rest of the page is dimmed and can't be pressed, but the lit part works as it always
   does, to be tried there and then. Next, Back and Close are on every card, and Escape
   closes the tour too. Where less motion is asked for, everything is simply put in its place.

   Boxes are {x, y, w, h}, on the page unless they're said to be in the window. */
(function() {
    "use strict";

    // ── Where things go (birds/tests/test_guide.py) ──────────────────────────

    var GAP = 16;                  // between a part and its card
    var EDGE = 12;                 // inside the window's edges
    var BIRD = { w: 54, h: 47 };
    var PERCH = BIRD.h + 10;       // the room LeBird needs over what it stands on

    function clamp(n, low, high) { return Math.max(low, Math.min(high, n)); }
    // Whether LeBird fits over a part whose top is this far down the window (scrolling rounds a little)
    function fitsOver(y) { return y >= PERCH - 2; }

    // Where to scroll to and put the card, to show one part of the page.
    //   card: its size. view: the window, {w, h, y: how far it's scrolled, most: how far it can
    //   be, top: what the header covers, sheet: whether the card stays along the bottom}.
    //   stay: leave the page where it is.
    // Answers {scroll, side, x, y}: the card's corner in the window, once it has scrolled.
    function place(part, card, view, stay) {
        var side = view.sheet ? "sheet"
            : view.w - EDGE - (part.x + part.w) >= card.w + GAP ? "right"
            : part.x - EDGE >= card.w + GAP ? "left" : "below";
        var beside = side === "right" || side === "left";
        var top = view.top + PERCH, bottom = view.h - EDGE - (beside ? 0 : card.h + GAP);
        var tall = beside ? Math.max(part.h, card.h) : part.h;
        var at = part.y - view.y;   // the part's top in the window
        // Already in sight: the page stays still. Otherwise a little above the middle, or its top
        // under the header when there's more of it than fits
        if (!stay && (at < top || at + tall > bottom)) {
            at = top + Math.max(0, (bottom - top - tall) * .3);
            at = part.y - clamp(part.y - at, 0, Math.max(0, view.most));
        }
        var x, y;
        if (side === "sheet") { x = EDGE; y = view.h - EDGE - card.h; }
        else if (beside) {
            x = side === "right" ? part.x + part.w + GAP : part.x - GAP - card.w;
            y = clamp(at, fitsOver(at) ? EDGE : PERCH, view.h - EDGE - card.h);   // LeBird stands on one or the other
        } else {
            x = clamp(part.x, EDGE, view.w - EDGE - card.w);
            y = at + part.h + GAP;
            if (y + card.h > view.h - EDGE) {
                if (at - GAP - card.h >= EDGE) { side = "above"; y = at - GAP - card.h; }
                // Over the part, in the window's corner
                else { side = "over"; x = view.w - EDGE - card.w; y = view.h - EDGE - card.h; }
            }
        }
        return { scroll: part.y - at, side: side, x: x, y: y };
    }

    // Where LeBird stands, in the window: on the lit part's top edge, or on the card where nothing's
    // lit, there's no room over the part, or the card is in the way
    function stand(part, card, side) {
        if (part.w && side !== "above" && fitsOver(part.y)) {
            return { x: part.x + Math.min(18, (part.w - BIRD.w) / 2), y: part.y - BIRD.h + 1, face: 1 };
        }
        return { x: card.x + card.w - BIRD.w - 24, y: card.y - BIRD.h + 2, face: side === "left" ? 1 : -1 };
    }

    // ── The tour ─────────────────────────────────────────────────────────────

    var root = document.documentElement;
    var help = document.getElementById("nav-help");
    var page = help.dataset.page;   // this page, as the stops name it
    var words;           // every tour (birds/guide.py)
    var stops;           // the one under way
    var now;             // how far it has got: {tour, i, went} (js/help.js)
    var box, ring, bird, card, title, text, note, count, links, back, next, own;   // its own elements
    var lit = null;      // the part being shown: {el, also, round, fixed}
    var ringAt, birdAt, cardAt;   // where they're drawn; the card's is in the window along the bottom
    var last;            // the lit part's box, and the scrolling, when they were last put in place
    var moving = null;   // the move being made
    var turn = 0;        // which stop is being shown, so a late answer for another is ignored
    var typed = "";      // what was in its box when it was shown, for a stop with one
    var width = root.clientWidth;

    function still() { return !box.animate || window.matchMedia("(prefers-reduced-motion: reduce)").matches; }
    function mix(a, b, t) {
        var out = {};
        Object.keys(b).forEach(function(k) { out[k] = a[k] + (b[k] - a[k]) * t; });
        return out;
    }
    function lower(b, by) { return Object.assign({}, b, { y: b.y + by }); }

    // What's inside a closed menu can have a size too
    function shows(el) {
        var r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && (!el.checkVisibility || el.checkVisibility());
    }
    function first(selector) {
        return (selector && [].filter.call(document.querySelectorAll(selector), shows)[0]) || null;
    }
    function find(stop) {
        var el = stop.page === page && (!stop.after || first(stop.after)) && first(stop.at);
        return el ? { el: el, also: stop.also, round: parseFloat(getComputedStyle(el).borderTopLeftRadius) || 0 } : null;
    }
    // A part's box on the page, with a little room round it
    function boxOf(part) {
        var r = part.el.getBoundingClientRect(), also = first(part.also), PAD = 8;
        var left = r.left, top = r.top, right = r.right, bottom = r.bottom;
        if (also) {
            r = also.getBoundingClientRect();
            left = Math.min(left, r.left); top = Math.min(top, r.top);
            right = Math.max(right, r.right); bottom = Math.max(bottom, r.bottom);
        }
        left = Math.max(left - PAD, 4);
        right = Math.min(right + PAD, root.clientWidth - 4);
        var out = { x: left + window.scrollX, y: top - PAD + window.scrollY, w: right - left, h: bottom - top + 2 * PAD };
        out.r = Math.min(also ? 24 : Math.max(16, part.round + PAD), out.h / 2, out.w / 2);
        return out;
    }
    function view() {
        var w = root.clientWidth, h = window.innerHeight, sheet = w < 700;
        return {
            w: w, h: h, y: window.scrollY, most: root.scrollHeight - h, sheet: sheet,
            // Where there's little room, the header isn't there meanwhile (tour.css)
            top: sheet || h <= 520 ? 0 : document.querySelector(".site-nav-inner").offsetHeight + 12
        };
    }
    // The card's size: along the bottom, or by its part
    function size(sheet) {
        card.classList.toggle("is-sheet", sheet);
        return { w: card.offsetWidth, h: card.offsetHeight };
    }

    // ── Drawing ──────────────────────────────────────────────────────────────

    // At rest, on the screen's own dots, so edges stay sharp
    function spot(b) {
        var dots = window.devicePixelRatio || 1;
        function at(n) { return (moving ? n : Math.round(n * dots) / dots) + "px"; }
        return "translate(" + at(b.x) + ", " + at(b.y) + ")";
    }
    function drawRing(b) {
        ringAt = b;
        ring.style.transform = spot(b);
        ring.style.width = b.w + "px";
        ring.style.height = b.h + "px";
        ring.style.borderRadius = b.r + "px";
        ring.classList.toggle("is-shut", !b.w);
    }
    // tilt: its nose up or down, in degrees; big: its size, from 0 to 1
    function drawBird(b, tilt) {
        birdAt = b;
        bird.style.transform = spot(b) + " scale(" + b.big + ")";
        bird.firstChild.style.transform = "scaleX(" + (b.face < 0 ? -1 : 1) + ") rotate(" + (tilt || 0) + "deg)";
    }
    function drawCard(b, sheet) {
        cardAt = b;
        card.style.transform = sheet ? "" : spot(b);
    }

    // One move at a time: each(t) hears every frame, with t from 0 to 1, and then done
    function move(ms, each, done) {
        if (moving) cancelAnimationFrame(moving.frame);
        var began = null, m = { frame: 0 };
        function end() { moving = null; each(1); done(); }
        if (!ms) return end();
        moving = m;
        m.frame = requestAnimationFrame(function step(at) {
            if (began === null) began = at;
            var t = Math.min(1, (at - began) / ms);
            if (t >= 1) return end();
            m.frame = requestAnimationFrame(step);
            each(t);
        });
    }
    function eased(t) { return t < .5 ? 4 * t * t * t : 1 - Math.pow(2 - 2 * t, 3) / 2; }

    // Take the light, LeBird and the card to a part, or to nothing while it's still loading.
    // easing: they only follow it, without a flight: "size" as it changes, leaving the page
    // where it is, or "place" when it has ended up somewhere else
    function travel(part, easing) {
        lit = part;
        [].forEach.call(document.querySelectorAll(".tour-lit"), function(el) { el.classList.remove("tour-lit"); });
        if (part) [part.el].concat([].slice.call(part.also ? document.querySelectorAll(part.also) : []))
            .forEach(function(el) { el.classList.add("tour-lit"); });

        var v = view(), from = window.scrollY, mine = turn;
        var middle = { x: v.w / 2, y: v.y + v.h * .42, w: 0, h: 0, r: 0 };
        var target = part ? boxOf(part) : middle, its = size(v.sheet);
        var to = place(target, its, v, easing === "size" || !part || part.fixed);
        if (!part && !v.sheet) { to.x = (v.w - its.w) / 2; to.y = v.h * .42; to.side = "over"; }
        // Along the bottom the card is always in place: only its words change
        var cardTo = { x: to.x, y: to.y, w: its.w, h: its.h };
        var ringFrom = lower(ringAt, -from), birdFrom = lower(birdAt, -from), cardFrom = cardAt && !v.sheet ? lower(cardAt, -from) : cardTo;
        // Where the part will be in the window, wherever it is on the page by then
        function goal() {
            if (!part) return lower(middle, -v.y);
            return lower(boxOf(part), -(part.fixed ? window.scrollY : to.scroll));
        }
        var there = stand(goal(), cardTo, to.side), far = Math.hypot(there.x - birdFrom.x, there.y - birdFrom.y);
        var up = clamp(far * .3, 24, 130), over = { x: (there.x + birdFrom.x) / 2, y: Math.min(there.y, birdFrom.y) - up };
        var flies = !easing && far > 6, revealed = easing;
        bird.classList.toggle("is-flying", flies && !still());

        move(still() ? 0 : easing ? 220 : clamp(480 + far * .4 + Math.abs(to.scroll - from) * .12, 560, 1100), function(t) {
            var e = eased(t), y = from + (to.scroll - from) * e;
            if (to.scroll !== from) window.scrollTo(0, y);
            drawRing(lower(mix(ringFrom, goal(), e), y));
            there = stand(goal(), cardTo, to.side);
            var b = mix(birdFrom, { x: there.x, y: there.y, big: 1 }, e), tilt = 0;
            if (flies && t < 1) {
                var p = mix({ x: birdFrom.x, y: birdFrom.y }, over, e), q = mix(over, { x: there.x, y: there.y }, e);
                Object.assign(b, mix(p, q, e));
                b.big = mix({ n: birdFrom.big }, { n: 1 }, Math.min(1, e * 3)).n;
                tilt = clamp(Math.atan2(q.y - p.y, Math.abs(q.x - p.x)) * 40, -22, 16);
            }
            b.face = t < 1 && flies ? (there.x < birdFrom.x ? -1 : 1) : there.face;
            drawBird(lower(b, y), tilt);
            if (!revealed && !v.sheet && t < .5) return;   // along the bottom it's there to be read straight away
            drawCard(v.sheet ? cardTo : lower(easing ? mix(cardFrom, cardTo, e) : cardTo, y), v.sheet);
            if (!revealed) { revealed = true; if (mine === turn) reveal(); }
        }, function() {
            bird.classList.remove("is-flying");
            if (flies) again(bird, "is-landing");
            if (part && !easing) again(ring, "is-new");
            last = { box: part && boxOf(part), scroll: window.scrollY };
            // The page changed on the way, and the part isn't where it was going to be
            if (part && !easing && !part.fixed && Math.abs(place(last.box, size(v.sheet), view()).scroll - window.scrollY) > 2) travel(part, "place");
        });
    }
    // Run a one-off CSS animation, from the start if it's still running
    function again(el, name) {
        el.classList.remove(name);
        void el.offsetWidth;
        el.classList.add(name);
    }

    // Everything where it belongs, at once
    function settle() {
        var v = view(), its = size(v.sheet), b = boxOf(lit), to = place(b, its, v, true);
        drawRing(b);
        drawCard(v.sheet ? { x: to.x, y: to.y, w: its.w, h: its.h } : { x: to.x, y: to.y + v.y, w: its.w, h: its.h }, v.sheet);
        var there = stand(lower(b, -v.y), { x: to.x, y: to.y, w: its.w, h: its.h }, to.side);
        drawBird({ x: there.x, y: there.y + v.y, face: there.face, big: 1 });
        last = { box: b, scroll: v.y };
    }
    // The page can move under it: a list opens, a chart arrives, something above loads
    function follow() {
        if (!box.isConnected) return;
        requestAnimationFrame(follow);
        if (moving || !lit || !last || !last.box) return;
        if (!shows(lit.el)) {   // gone: perhaps drawn afresh
            var part = stops[now.i] && find(stops[now.i]);
            if (part) travel(part, "size");
            return;
        }
        var b = boxOf(lit), was = last.box, y = window.scrollY;
        if (Math.abs(b.w - was.w) > 1 || Math.abs(b.h - was.h) > 1) travel(lit, "size");
        else if (Math.abs(b.y - was.y) > .5 || Math.abs(b.x - was.x) > .5) {
            // Kept where it was in the window. Most browsers have done that already
            if (!lit.fixed && y === last.scroll) window.scrollBy(0, b.y - was.y);
            settle();
        }
        last.scroll = window.scrollY;
    }

    // ── The card ─────────────────────────────────────────────────────────────

    function build() {
        box = LeBird.el("div", "tour");
        box.id = "tour";
        box.innerHTML = '<div class="tour-ring" aria-hidden="true"></div>' +
            '<div class="tour-bird" aria-hidden="true"><div></div></div>' +
            '<div class="tour-card is-away" role="dialog" aria-labelledby="tour-title" aria-describedby="tour-words" tabindex="-1">' +
            '<div class="tour-in"><p class="tour-count"></p><h2 class="tour-title" id="tour-title"></h2>' +
            '<p class="tour-words" id="tour-words"></p><p class="tour-note" role="status"></p><ul class="tour-links"></ul>' +
            '<div class="tour-buttons"><button type="button" class="btn btn-quiet tour-back">Back</button>' +
            '<button type="button" class="btn btn-primary tour-next"></button></div></div>' +
            '<button type="button" class="tour-close" aria-label="Close the tour"></button></div>';
        function part(name) { return box.querySelector(".tour-" + name); }
        ring = part("ring"); bird = part("bird"); card = part("card"); title = part("title"); text = part("words");
        note = part("note"); count = part("count"); links = part("links"); back = part("back"); next = part("next");

        // LeBird from the page loader, with its wing apart, and legs to stand on
        var drawing = document.querySelector(".loader-bird svg").cloneNode(true);
        var legs = document.createElementNS("http://www.w3.org/2000/svg", "path");
        legs.setAttribute("class", "tour-legs");
        legs.setAttribute("d", "M52 95 50 107M64 95V107");
        drawing.prepend(legs);
        bird.firstChild.append(drawing);
        document.body.append(box);

        next.addEventListener("click", goOn);
        back.addEventListener("click", goBack);
        part("close").addEventListener("click", shut);
        // Leaving by the last card's links: that was the tour
        card.addEventListener("click", function(e) { if (e.target.closest("a")) LeBirdHelp.forget(true); });
        document.addEventListener("keydown", keys, true);
        document.addEventListener("focusin", keepFocus);
        document.addEventListener("click", elsewhere);
        document.addEventListener("input", label);
        window.addEventListener("resize", resized);

        // It takes off from the ? it lives behind
        var at = help.getBoundingClientRect(), y = window.scrollY;
        drawRing({ x: at.left + at.width / 2, y: at.top + at.height / 2 + y, w: 0, h: 0, r: 0 });
        drawBird({ x: at.left + (at.width - BIRD.w) / 2, y: at.top + (at.height - BIRD.h) / 2 + y, big: .35, face: 1 });
        cardAt = null;
        requestAnimationFrame(follow);
    }

    // The words go, and come back once they've changed
    function change(then) {
        var mine = ++turn;
        card.classList.add("is-away");
        setTimeout(function() { if (mine === turn && box.isConnected) then(); }, still() ? 0 : 110);
    }
    function reveal() {
        card.classList.remove("is-away");
        card.focus({ preventScroll: true });   // so a screen reader reads it
    }

    function earlier(i) { return stops.some(function(s, n) { return n < i && (s.page !== page || find(s)); }); }
    function later(i) { return now.tour === "outing" || stops.some(function(s, n) { return n > i && (s.wait || find(s)); }); }
    // The box a stop would type its example place in, if it has one
    function example() {
        var stop = stops[now.i];
        return stop && stop.example && lit ? lit.el.querySelector("input") || lit.el : null;
    }
    function label() {
        var stop = stops[now.i], input = example();
        if (!stop) return;
        next.textContent = !later(now.i) ? "Done" : stop.next && !(input && input.value.trim()) ? stop.next : "Next";
    }
    function say(stop, i, said) {
        // "3 of 8", counting only the stops there are on this page just now
        var all = stops.map(function(s, n) { return n; });
        if (now.tour !== "outing") all = all.filter(function(n) { return n === i || stops[n].wait || find(stops[n]); });
        count.textContent = all.length > 1 ? all.indexOf(i) + 1 + " of " + all.length : "";
        title.textContent = stop.title;
        text.textContent = stop.words;
        tell(said);
        links.replaceChildren();
        if (own) { own.remove(); own = null; }
        next.hidden = false;
        LeBird.busy(next, false);
        LeBird.busy(back, false);
        back.hidden = !earlier(i);
    }
    function tell(said, waiting) {
        note.textContent = said || "";
        note.classList.toggle("waiting", !!waiting);
    }

    // ── From stop to stop ────────────────────────────────────────────────────

    // step: 1 going on, -1 going back. said: something to add to its words
    function show(i, step, said) {
        var stop = stops[i], part = stop && find(stop), mine = ++turn;
        if (i < 0) return show(0, 1);
        if (!stop) return finish();
        if (stop.page !== page) return leave(i);
        if (!part && !stop.wait) return show(i + step, step, said);   // not on the page just now
        root.classList.remove("is-tour-end");
        now.i = i;
        now.went[page] = location.pathname + location.search;
        LeBirdHelp.keep(now);
        say(stop, i, said);
        if (part) {
            lit = part;
            typed = (example() || part.el).value || "";
            label();
            travel(part);
            return;
        }

        // It's on its way: the card says what it's for meanwhile. The map says when there's no
        // such place, or no hotspots to show, and its box is where to try another
        var until = performance.now() + stop.wait * 1000;
        tell("This part is still loading…", true);
        lit = null;
        label();
        travel(null);
        (function look() {
            if (mine !== turn || !box.isConnected) return;
            part = find(stop);
            if (part) return change(function() { tell(); lit = part; label(); travel(part); });
            var trouble = page === "map" && first("#map-status");
            if (trouble) return change(function() { show(0, 1, trouble.textContent); });
            if (performance.now() > until || first(".error-box")) return change(function() { show(i + step, step); });
            setTimeout(look, 150);
        }());
    }

    function goOn() {
        var input = example();
        if (input && !input.value.trim()) document.dispatchEvent(new CustomEvent("lebird:example", { detail: words.example }));
        // The map's later stops are about the place in its box
        if (input && page === "map" && (input.value !== typed || !first("#map-below"))) document.getElementById("search-btn").click();
        step(now.i + 1, 1);
    }
    // From the last card, back to this page's last stop
    function goBack() { step(now.i < stops.length ? now.i - 1 : here(now.i), -1); }
    function step(i, by) {
        if (stops[i] && stops[i].page !== page) leave(i);   // the card stays while the next page comes
        else change(function() { show(i, by); });
    }

    // On to a stop on another page, the way a visitor would get there; or back to one
    function leave(i) {
        var to = stops[i].page, on = i > now.i, link;
        function going() {
            now.i = i;
            LeBirdHelp.keep(now);
            LeBird.busy(on ? next : back, true);
            card.classList.remove("is-away");
        }
        if (!on) {
            going();
            var q = new URLSearchParams(location.search);
            location.href = to !== "home" && now.went[to] || words.home + "?" + new URLSearchParams({
                place: q.get("display_name") || "", lat: q.get("lat"), lon: q.get("lon"), radius: q.get("radius"), target_date: q.get("target_date")
            });
        } else if (page === "home") {
            // Its own search. If there's no such place it says so, and the box is where to try another
            var status = document.getElementById("location-status");
            status.textContent = "";
            var watch = new MutationObserver(function() {
                if (!status.textContent) return;
                watch.disconnect();
                change(function() { show(0, 1, status.textContent); });
            });
            watch.observe(status, { childList: true, characterData: true, subtree: true });
            going();
            document.getElementById("find-btn").click();
        } else {
            link = first("#species-grid > .tile .tile-link");
            if (!link) return change(function() { finish(words.no_birds); });
            going();
            link.click();
        }
    }

    // Past the last stop: the outing ends at the ? it can be taken from again
    function finish(said) {
        if (now.tour !== "outing") {
            shut();
            // None of its parts are on the page: the guide has the rest
            if (!title.textContent) location.href = help.querySelector("a:not([data-tour])").href;
            return;
        }
        var end = words.end;
        now.i = stops.length;
        LeBirdHelp.keep(now);
        say({ title: said ? "That's all for now" : end.title, words: said || end.words }, now.i);
        count.textContent = "";
        next.hidden = true;
        end.links.forEach(function(link, n) {
            var a = LeBird.el("a", n ? "chip" : "btn btn-primary tour-own", link[0]);
            a.href = link[1];
            if (!n) { own = a; next.after(a); return; }
            var li = LeBird.el("li");
            li.append(a);
            links.append(li);
        });
        root.classList.add("is-tour-end");
        document.querySelector(".site-nav").classList.remove("is-away");
        travel({ el: help.querySelector("summary"), round: 40, fixed: true });
    }

    // Over: the page is itself again at once, and LeBird goes home to the ?
    function shut() {
        var toured = now && now.tour === "outing", old = box;
        LeBirdHelp.forget(toured);
        if (!old || !old.isConnected) return;
        turn++;
        document.removeEventListener("keydown", keys, true);
        document.removeEventListener("focusin", keepFocus);
        document.removeEventListener("click", elsewhere);
        document.removeEventListener("input", label);
        window.removeEventListener("resize", resized);
        root.classList.remove("is-touring", "is-tour-end");
        [].forEach.call(document.querySelectorAll(".tour-lit"), function(el) { el.classList.remove("tour-lit"); });
        lit = null;
        old.classList.add("is-over");
        document.querySelector(".site-nav").classList.remove("is-away");
        help.querySelector("summary").focus({ preventScroll: true });

        var from = lower(birdAt, -window.scrollY);
        function home() {
            var at = help.getBoundingClientRect();
            return { x: at.left + (at.width - BIRD.w) / 2, y: at.top + (at.height - BIRD.h) / 2, big: .3 };
        }
        var to = home(), over = { x: (from.x + to.x) / 2, y: Math.min(from.y, to.y) - 20 };
        bird.classList.add("is-flying");
        move(still() ? 0 : clamp(420 + Math.hypot(to.x - from.x, to.y - from.y) * .4, 500, 900), function(t) {
            var e = eased(t), end = home();
            var b = mix(mix({ x: from.x, y: from.y }, over, e), mix(over, { x: end.x, y: end.y }, e), e);
            b.big = 1 + (end.big - 1) * e * e;
            b.face = to.x < from.x ? -1 : 1;
            drawBird(lower(b, window.scrollY), -10 * (1 - e));
            bird.style.opacity = Math.min(1, (1 - t) * 6);
        }, function() {
            old.remove();
            if (!still()) again(help, "is-home");
        });
    }

    // ── Keys, presses and the window ─────────────────────────────────────────

    function inside(el) { return card.contains(el) || !!(el && el.closest && el.closest(".tour-lit")); }
    function stopsFor(el) {
        return [].filter.call(el.querySelectorAll("a[href], button, input, select, textarea, summary, [tabindex='0']"), function(one) {
            return !one.disabled && shows(one) && one.type !== "hidden";
        });
    }
    function keys(e) {
        if (e.key === "Escape") {
            // An open list of places closes first, by the page's own doing
            if (document.activeElement && document.activeElement.closest(".tour-lit") && lit && first(lit.also)) return;
            e.preventDefault();
            e.stopPropagation();
            shut();
        } else if (e.key === "Enter" && e.target === card) {
            e.preventDefault();
            (next.hidden ? own : next).click();
        } else if (e.key === "Tab") {
            // Round the lit part and the card, and nowhere else
            var part = lit && !lit.fixed ? (lit.el.matches("input, select, button, a[href]") ? [lit.el] : stopsFor(lit.el)) : [];
            var all = part.concat(stopsFor(card)), i = all.indexOf(document.activeElement);
            if (!all.length) return;
            if (i < 0) i = e.shiftKey ? part.length : part.length - 1;
            e.preventDefault();
            all[(i + (e.shiftKey ? -1 : 1) + all.length) % all.length].focus();
        }
    }
    function keepFocus(e) { if (!inside(e.target)) card.focus({ preventScroll: true }); }
    // A press on the dimmed page: the card shows where to go
    function elsewhere(e) {
        if (!e.isTrusted || inside(e.target) || still()) return;
        again(card, "is-here");
        again(bird, "is-landing");
    }
    // Turned on its side, say: the part comes back into sight, with the card by it. Not when only the
    // height changes, as it does on a phone each time its address bar comes or goes while they scroll
    function resized() {
        if (!lit) return;
        if (width !== root.clientWidth) {
            width = root.clientWidth;
            travel(lit, card.classList.contains("is-away") ? "" : lit.fixed ? "size" : "place");
        } else if (!moving) settle();
    }

    // ── Beginning, or going on from the page before ──────────────────────────

    // The stop to show here: the one it had got to or, after a link or the Back button, this
    // page's nearest to it
    function here(i) {
        if (stops[i] && stops[i].page === page) return i;
        var mine = stops.map(function(s, n) { return n; }).filter(function(n) { return stops[n].page === page; });
        return !mine.length ? -1 : mine[0] > i ? mine[0] : mine[mine.length - 1];
    }
    // Once the page's loading screen has gone
    function ready(then) {
        var loader = document.getElementById("page-loader");
        if (!loader.classList.contains("visible")) return then();
        var watch = new MutationObserver(function() {
            if (loader.classList.contains("visible")) return;
            watch.disconnect();
            then();
        });
        watch.observe(loader, { attributes: true, attributeFilter: ["class"] });
    }
    function go(all) {
        words = all;
        now = LeBirdHelp.read();
        stops = now && words.tours[now.tour];
        var i = stops ? here(now.i) : -1;
        if (i < 0) return shut();
        ready(function() {
            var open = box && box.isConnected && !box.classList.contains("is-over");
            if (!open) { if (box) box.remove(); build(); }
            root.classList.add("is-touring");
            show(i, 1);
        });
    }

    window.LeBirdTour = { go: go, place: place, stand: stand };
})();
