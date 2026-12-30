/* LeBird effects: the motion and the bird photos every page shares.

   Motion here moves only what CSS can't do alone (see "Motion and effects" in
   birdlens.css). Nothing waits on an animation before it can be used, and each
   piece does its job at once, without moving, when the device asks for less
   motion or the browser can't animate.

   For a page's own scripts, window.LeBirdFx has:
     fold(list, button, keep, words)  a list that starts short, with its button
     unfold(box, open)                opens or closes one part of a page
     swap(box, change, done)          changes what's in a box, easing its height
     appear(el)                       fades in something new
     turn(box, img, by)               slides another photo in over the one in a box */
(function() {
    "use strict";
    var root = document.documentElement;
    var EASE = "cubic-bezier(.2, 1, .3, 1)";          // --ease-out: arriving, quick then settling
    var EASE_FOLD = "cubic-bezier(.3, .55, .2, 1)";   // a box growing or shrinking

    // No motion: the device asks for less, or the browser can't
    function still() {
        return !root.animate || window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    }
    function heightOf(el) { return el.getBoundingClientRect().height; }

    // ── Boxes that change size ───────────────────────────────────────────────

    // Ease a box from one height to another, then call done. A box on the move
    // is picked up where it is, so quick clicks never make it jump.
    function glide(box, from, to, done) {
        halt(box);
        function settle() {
            box.style.overflow = "";
            box.fxGlide = null;
            if (done) done();
        }
        // A very long change would only race past: make it at once
        if (still() || Math.abs(to - from) < 2 || Math.abs(to - from) > window.innerHeight * 1.5) { settle(); return; }
        box.style.overflow = "clip";
        box.fxGlide = box.animate([{ height: from + "px" }, { height: to + "px" }],
                                  { duration: to > from ? 420 : 320, easing: EASE_FOLD });
        box.fxGlide.onfinish = settle;
    }
    function halt(box) {
        if (!box.fxGlide) return;
        box.fxGlide.onfinish = null;
        box.fxGlide.cancel();
        box.fxGlide = null;
        box.style.overflow = "";
    }

    // Change what's in a box (a function that does it); the box eases to its new
    // height, and done is called once it's there
    function swap(box, change, done) {
        var from = heightOf(box);
        halt(box);
        change();
        glide(box, from, heightOf(box), done);
    }

    // Fade in something new, or something that has just changed
    function appear(el) {
        if (!el || still()) return;
        el.animate([{ opacity: 0, transform: "translateY(8px)" }, { opacity: 1, transform: "none" }],
                   { duration: 380, easing: EASE });
    }

    // Put another photo in a box: next, an <img> that has loaded, slides in from
    // the right (by: 1) or the left (-1), over the old one, which gives way more
    // slowly behind it. translate, not transform, as a card's photo is also scaled
    // while the pointer is on it.
    function turn(box, next, by) {
        if (box.fxTurn) box.fxTurn();   // pressed again on its way: land the last one now
        var was = box.querySelector("img"), run = null;
        function settle() {
            if (run) { run.onfinish = null; run.cancel(); }
            was.remove();
            box.fxTurn = null;
        }
        next.classList.add("fx-shown");   // it has loaded already, so it needn't fade in
        was.after(next);
        if (still()) { settle(); return; }
        var timing = { duration: 560, easing: EASE_FOLD };
        // From as bright as it is: one kept waiting has been dimmed (.busy-zone)
        was.animate([{ translate: "0", opacity: getComputedStyle(was).opacity }, { translate: by * -30 + "%", opacity: .45 }], timing);
        run = next.animate([{ translate: by * 100 + "%" }, { translate: "0" }], timing);
        run.onfinish = settle;
        box.fxTurn = settle;
    }

    // Open or close one part of a page. It's hidden only once it has closed, so
    // read whether it's open from its button's aria-expanded, not from hidden.
    function unfold(box, open) {
        if (box.fxUnfold) {   // clicked again on its way: turn round
            if (box.fxUnfold.fxOpen !== open) { box.fxUnfold.fxOpen = open; box.fxUnfold.reverse(); }
            return;
        }
        if (box.hidden === !open) return;
        box.hidden = false;
        if (still()) { box.hidden = !open; return; }
        var s = getComputedStyle(box);
        var run = box.animate([
            { height: 0, marginTop: 0, marginBottom: 0, paddingTop: 0, paddingBottom: 0, opacity: 0 },
            { height: s.height, marginTop: s.marginTop, marginBottom: s.marginBottom,
              paddingTop: s.paddingTop, paddingBottom: s.paddingBottom, opacity: 1 }
        ], { duration: 360, easing: EASE_FOLD, direction: open ? "normal" : "reverse" });
        run.fxOpen = open;
        box.fxUnfold = run;
        box.style.overflow = "clip";
        run.onfinish = function() {
            box.hidden = !run.fxOpen;
            box.style.overflow = "";
            box.fxUnfold = null;
        };
    }

    // A list that starts with its first `keep` rows. Its button shows the rest,
    // which arrive one after another, and folds them away again.
    // words: what the button says, {more: "Show more", less: "Show less"}
    function fold(list, button, keep, words) {
        var rows = Array.prototype.slice.call(list.children), extra = rows.slice(keep), open = false;
        words = words || { more: "Show more", less: "Show less" };
        rows.forEach(function(row, i) {
            row.style.setProperty("--fx-i", i < keep ? i : i - keep);   // its turn to arrive
        });
        function show(on) { extra.forEach(function(row) { row.hidden = !on; }); }
        function label() {
            button.textContent = open ? words.less : words.more;
            button.setAttribute("aria-expanded", open ? "true" : "false");
        }
        // The list's height with only its first rows, read while the others still show
        function shortHeight() {
            var s = getComputedStyle(list), first = rows[0].offsetTop, end = first;
            rows.slice(0, keep).forEach(function(row) { end = Math.max(end, row.offsetTop + row.offsetHeight); });
            return end - first + parseFloat(s.paddingTop) + parseFloat(s.paddingBottom) +
                parseFloat(s.borderTopWidth) + parseFloat(s.borderBottomWidth);
        }
        show(false);
        label();
        button.hidden = !extra.length;
        button.addEventListener("click", function() {
            open = !open;
            label();
            var from = heightOf(list);
            halt(list);
            if (open) {
                show(true);
                glide(list, from, heightOf(list));
            } else {
                glide(list, from, shortHeight(), function() {
                    show(false);
                    // Folding a long list can leave the button above the window
                    if (button.getBoundingClientRect().top < 0) button.scrollIntoView({ block: "center" });
                });
            }
        });
    }

    // ── Links to a place on the same page ────────────────────────────────────

    // Call then() once the page has stopped scrolling, or at once if it never starts
    function whenScrolled(then) {
        var timer;
        function moving() { clearTimeout(timer); timer = setTimeout(arrived, 140); }
        function arrived() { window.removeEventListener("scroll", moving); then(); }
        window.addEventListener("scroll", moving, { passive: true });
        moving();
    }

    // A ring of amber light round the card a link led to, or round each card of
    // a section that isn't one itself
    function welcome(target) {
        if (still()) return;
        var card = target.closest(".card");
        (card ? [card] : target.querySelectorAll(".card, .news-panel")).forEach(function(box) {
            box.animate([
                { boxShadow: "0 0 0 0 rgba(245, 204, 114, 0)" },
                { boxShadow: "0 0 0 3px rgba(245, 204, 114, .8)", offset: .25 },
                { boxShadow: "0 0 0 12px rgba(245, 204, 114, 0)" }
            ], { duration: 1200, easing: "ease-out" });
        });
    }
    function targetOf(hash) {
        var id = (hash || "").slice(1);
        try { id = decodeURIComponent(id); } catch (err) { /* as it is */ }
        return id ? document.getElementById(id) : null;
    }

    document.addEventListener("click", function(e) {
        if (e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        var link = e.target.closest ? e.target.closest("a[href]") : null;
        if (!link || !link.hash || (link.target && link.target !== "_self")) return;
        if (link.origin + link.pathname + link.search !== location.origin + location.pathname + location.search) return;
        // "Skip to content" is for getting there at once
        var target = link.classList.contains("skip-link") ? null : targetOf(link.hash);
        if (!target || still()) return;
        // The browser follows the link itself, so the address, Back and the
        // keyboard's place all stay right; it only glides there instead of jumping
        // A section still rising into place would be aimed at where it is for now
        var section = target.closest(".page > *");
        if (section) section.getAnimations().forEach(function(a) { a.finish(); });
        root.style.scrollBehavior = "smooth";
        whenScrolled(function() {
            root.style.scrollBehavior = "";
            welcome(target);
        });
    });

    // Arriving from another page at one of this page's sections
    window.addEventListener("load", function() {
        var visit = performance.getEntriesByType ? performance.getEntriesByType("navigation")[0] : null;
        var target = targetOf(location.hash);
        if (target && target.id !== "main" && (!visit || visit.type === "navigate")) {
            setTimeout(function() { welcome(target); }, 600);
        }
    });

    // ── Sections rise as they're first scrolled to ───────────────────────────

    // They're never hidden beforehand, so nothing is lost if this doesn't run
    document.addEventListener("DOMContentLoaded", function() {
        if (!window.IntersectionObserver || still()) return;
        var seen = new IntersectionObserver(function(entries) {
            entries.forEach(function(entry) {
                if (!entry.isIntersecting) return;
                seen.unobserve(entry.target);
                // Jumped to, so it's already in full view: leave it be
                if (entry.boundingClientRect.top < window.innerHeight * .7) return;
                // Leaflet measures its box, so a section with a map only fades
                var map = entry.target.querySelector("#map, #nearby-map, #mig-map");
                entry.target.animate([
                    { opacity: 0, transform: map ? "none" : "translateY(26px)" },
                    { opacity: 1, transform: "none" }
                ], { duration: 700, easing: EASE });
            });
        }, { rootMargin: "0px 0px 40px 0px" });
        document.querySelectorAll(".page > *").forEach(function(section) {
            if (section.getBoundingClientRect().top > window.innerHeight) seen.observe(section);
        });
    });

    // ── A bird's photo carries over from page to page ────────────────────────

    // Opening a bird from a list, its photo grows into the big one at the top of
    // its page, and shrinks back when Back finds the list as it was. Browsers
    // without transitions between pages just open the page.
    function carryPhoto(e, other) {
        if (!e.viewTransition || !other || document.getElementById("page-loader").classList.contains("visible")) return;
        var box = null;
        if (birdAt(location.pathname)) {
            if (/\/(results|species\/[^/]+)\/$/.test(new URL(other).pathname)) box = document.querySelector(".species-photo");
        } else {
            document.querySelectorAll("a.tile-link, a.unusual-item").forEach(function(link) {
                if (!box && link.href === other) box = link.querySelector(".tile-photo") || link.querySelector("img");
            });
        }
        if (!box) return;
        var r = box.getBoundingClientRect();
        if (!r.width || r.bottom <= 0 || r.top >= window.innerHeight) return;
        box.style.viewTransitionName = "fx-photo";
        function drop() { box.style.viewTransitionName = ""; }
        e.viewTransition.finished.then(drop, drop);
    }
    window.addEventListener("pageswap", function(e) {
        carryPhoto(e, e.activation && e.activation.entry && e.activation.entry.url);
    });
    window.addEventListener("pagereveal", function(e) {
        var came = window.navigation && navigation.activation;
        carryPhoto(e, came && came.from && came.from.url);
    });

    // ── A look at the bird: rest the pointer on a bird's link ────────────────

    var SHOW_AFTER = 500;    // how long the pointer rests before the photo shows
    var ASK_AFTER = 150;     // and before it's fetched, so it's ready by then
    var photos = {};         // what's been fetched, by bird
    var resting = null;      // the link the pointer (or the keyboard) is on
    var dismissed = null;    // a link whose photo was sent away, until the pointer leaves it
    var timers = [], peek = null, at = { x: 0, y: 0 };
    var mouse = null, focused = null;    // where the pointer is; a link the keyboard is on, until the pointer moves
    var scrolled = null;                 // a timer for when scrolling stops

    function birdAt(path) {
        var found = /^(.*\/species\/[^/]+\/)(?:migration\/)?$/.exec(path);
        return found ? found[1] : "";
    }
    // The address of a link's bird, or "" when there's nothing to show: it isn't
    // a bird's link, it has a photo already (in it, or beside it: data-photos-shown),
    // or the bird is the one this page is about. A bird's name without a link of its own has its address in data-bird
    // (birds/bird_names.py).
    var BIRDS = "a[href], [data-bird]";
    function birdOf(link) {
        if (!link || link.closest("[data-photos-shown]")) return "";
        var bird = link.dataset && link.dataset.bird ? birdAt(link.dataset.bird)
            : link.origin === location.origin && !link.querySelector("img") ? birdAt(link.pathname) : "";
        return bird && bird !== birdAt(location.pathname) ? bird : "";
    }

    // The bird's {name, photo, credit} once its photo has loaded; null without one
    function fetchPhoto(bird) {
        if (!photos[bird]) {
            photos[bird] = fetch(bird + "photo/")
                .then(function(r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
                .then(function(found) {
                    if (!found.photo) return null;
                    return new Promise(function(resolve, reject) {
                        var img = new Image();
                        img.onload = function() { resolve(found); };
                        img.onerror = reject;
                        img.src = found.photo;
                    });
                })
                .catch(function() { delete photos[bird]; return null; });   // ask again next time
        }
        return photos[bird];
    }

    function rest(link, bird) {
        var ready = null, waited = false;
        resting = link;
        function show() {
            if (ready && waited && resting === link && link.isConnected) openPeek(link, ready);
        }
        timers = [
            setTimeout(function() { fetchPhoto(bird).then(function(found) { ready = found; show(); }); }, ASK_AFTER),
            setTimeout(function() { waited = true; show(); }, SHOW_AFTER)
        ];
    }
    function leave() {
        timers.forEach(clearTimeout);
        timers = [];
        resting = null;
        if (peek) { peek.remove(); peek = null; }
    }

    function openPeek(link, bird) {
        if (peek) peek.remove();
        peek = document.createElement("div");
        peek.className = "bird-peek";
        peek.setAttribute("aria-hidden", "true");   // the link already names the bird
        var img = document.createElement("img"), words = document.createElement("div");
        img.src = bird.photo;
        img.alt = "";
        words.className = "bird-peek-words";
        [["bird-peek-name", bird.name], ["bird-peek-credit", bird.credit]].forEach(function(line) {
            if (!line[1]) return;
            var p = document.createElement("p");
            p.className = line[0];
            p.textContent = line[1];
            words.appendChild(p);
        });
        peek.appendChild(img);
        peek.appendChild(words);
        document.body.appendChild(peek);

        // Under the line of the link that's pointed at, or above it when there's
        // no room below; always inside the window
        var lines = link.getClientRects(), line = lines[0] || link.getBoundingClientRect();
        for (var i = 0; i < lines.length; i++) if (at.y >= lines[i].top && at.y <= lines[i].bottom) line = lines[i];
        // A card on the results page has grown to show its buttons: clear of those too
        var more = link.parentNode && link.parentNode.querySelector(".tile-more");
        if (more) line = { left: line.left, right: line.right, top: line.top, bottom: more.getBoundingClientRect().bottom + 8 };
        var w = peek.offsetWidth, h = peek.offsetHeight, gap = 10, edge = 8;
        var above = line.bottom + gap + h > window.innerHeight - edge && line.top - gap - h >= edge;
        var left = Math.max(line.left, Math.min(at.x, line.right) - w / 2);
        peek.style.left = Math.max(edge, Math.min(left, window.innerWidth - w - edge)) + "px";
        peek.style.top = Math.max(edge, above ? line.top - gap - h
                                              : Math.min(line.bottom + gap, window.innerHeight - h - edge)) + "px";
        if (above) peek.classList.add("is-above");
    }

    // Phones have no pointer to rest, so there a tap just opens the bird
    function look(e) {
        if (e.pointerType !== "mouse") return;
        // The page can scroll under a pointer that hasn't moved: the keyboard keeps its turn
        if (focused && mouse && mouse.x === e.clientX && mouse.y === e.clientY) return;
        focused = null;
        mouse = { x: e.clientX, y: e.clientY };
        pointAt(e.target);
    }
    function pointAt(target) {
        at.x = mouse.x;
        at.y = mouse.y;
        var link = target && target.closest ? target.closest(BIRDS) : null;
        if (link !== dismissed) dismissed = null;
        if (link === resting || (link && link === dismissed)) return;
        leave();
        var bird = birdOf(link);
        if (bird) rest(link, bird);
    }
    document.addEventListener("pointerover", look, { passive: true });
    document.addEventListener("pointermove", look, { passive: true });
    root.addEventListener("pointerleave", function() { mouse = null; leave(); });
    function dismiss() { dismissed = resting; leave(); }
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("keydown", function(e) { if (e.key === "Escape" || e.key === "Enter") dismiss(); });
    // Scrolling moves links under a pointer that's holding still: once it stops,
    // start again with whatever is there now, or with the link the keyboard is on
    window.addEventListener("scroll", function() {
        leave();
        clearTimeout(scrolled);
        scrolled = setTimeout(function() {
            if (focused) { if (focused !== dismissed) focusOn(focused); }
            else if (mouse) pointAt(document.elementFromPoint(mouse.x, mouse.y));
        }, 120);
    }, { passive: true, capture: true });
    window.addEventListener("blur", leave);
    window.addEventListener("pagehide", leave);

    // The keyboard: the same wait while a bird's link has focus
    document.addEventListener("focusin", function(e) {
        var link = e.target.closest ? e.target.closest("a[href]") : null;
        if (!link || !link.matches(":focus-visible")) return;
        focused = link;
        dismissed = null;
        focusOn(link);
    });
    function focusOn(link) {
        leave();
        var box = link.getBoundingClientRect(), bird = birdOf(link);
        at.x = box.left;
        at.y = box.top;
        if (bird) rest(link, bird);
    }
    document.addEventListener("focusout", function() { focused = null; leave(); });

    window.LeBirdFx = { fold: fold, unfold: unfold, swap: swap, appear: appear, turn: turn };
}());
