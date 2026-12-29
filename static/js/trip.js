/* LeBird's trip page: it loads the plan, marks birds as found, and keeps a copy
   of the trip in this browser, which js/trip-worker.js shows when there's no
   signal. Birds marked as found without one wait in js/trip-marks.js. */
(function() {
    "use strict";
    var KEPT = "lebird-trips";          // also named in js/trip-worker.js, base.html and the account page
    var STAMP = "X-LeBird-Kept";        // when a kept copy was saved

    // A copy of the trip page that starts from this config (its "found" list, above all)
    function withFound(html, config) {
        var json = JSON.stringify(config).replace(/[<>&]/g, function(c) { return "\\u00" + c.charCodeAt(0).toString(16); });
        return html.replace(/(<script id="trip-config"[^>]*>)[^<]*/, function(all, open) { return open + json; });
    }
    window.LeBirdTripCopy = withFound;

    var config = document.getElementById("trip-config");
    if (!config) return;
    var CFG = JSON.parse(config.textContent);
    var el = LeBird.el;
    var plan = document.getElementById("trip-plan");
    var said = document.getElementById("trip-said");
    var copyLine = document.getElementById("trip-copy");
    var waitLine = document.getElementById("trip-waiting");

    // Tell the worker to ask LeBird again, not show kept copies
    function signalBack() {
        var worker = navigator.serviceWorker && navigator.serviceWorker.controller;
        if (worker) worker.postMessage("signal");
    }
    function birdUrl(sci) { return CFG.birdUrl.replace("SCI", encodeURIComponent(sci)); }

    // ── Found on this trip ───────────────────────────────────────────────────

    var found = CFG.found;   // {scientific name: {common, day}}
    // Photographed, which takes a signal to mark: the bird's page and Photo ID do it
    var photographed = {};
    (CFG.photographed || []).forEach(function(sci) { photographed[sci] = true; });

    var marks = LeBirdMarks.waiting(CFG.user, CFG.markUrl, signalBack);
    marks.waiting().forEach(apply);

    function apply(mark) {
        if (mark.action === "found") found[mark.sci] = { common: mark.common, day: mark.day };
        else {
            delete found[mark.sci];
            delete photographed[mark.sci];   // off the found list, off the photographed one too
        }
    }

    // Found today, or on the trip's last day when it's marked after the trip
    function dayFound() {
        var today = LeBird.today();
        return today > CFG.last ? CFG.last : today;
    }
    // Birds can be marked from the first morning on: this page may have been open, or kept, since before
    function begun() { return LeBird.today() >= CFG.first; }

    function mark(sci, common, on, day) {
        var m = { sci: sci, common: common, action: on ? "found" : "not-found", day: day || dayFound() };
        marks.add(m);
        apply(m);
        show();
        keepFound();
        send();
    }

    function send() {
        if (!marks.waiting().length) return;
        var slow = setTimeout(function() { tell("slow"); }, 2500);
        marks.send().then(function(how) { clearTimeout(slow); tell(how); });
    }

    // How the marks still to be sent are doing
    function tell(how) {
        var n = marks.waiting().length, birds = n + (n === 1 ? " bird" : " birds");
        waitLine.hidden = !n;
        waitLine.textContent = !n ? "" : how === "slow" ? "Saving " + birds + " you marked…" :
            "No signal: " + birds + " you marked will be saved when it's back.";
        if (n && how === "sign in") {
            waitLine.replaceChildren("You've been signed out. ", Object.assign(el("a", "", "Sign in"), { href: CFG.signInUrl }),
                                     " and LeBird will save the " + birds + " you marked.");
        }
    }

    var recap = document.getElementById("trip-recap");
    var recapTitle = document.getElementById("trip-recap-h");
    var recapPhotos = document.getElementById("recap-photos");
    var foundPart = document.getElementById("recap-found");
    var foundHead = document.getElementById("trip-found-h");
    var foundList = document.getElementById("trip-found-list");
    var foundNone = document.getElementById("trip-found-none");
    var foundCount = document.getElementById("trip-found-count");
    var photos = document.getElementById("trip-photos");
    var MISSED_SHOWN = 9;

    function dayWords(day) {
        var parts = day.split("-");
        return LeBird.MONTHS[parts[1] - 1] + " " + Number(parts[2]);
    }

    function onTrip(day) { return day >= CFG.first && day <= CFG.last; }

    // A list of birds' names, each linking to its page, with a word on the right
    function birdItems(names, words) {
        return names.map(function(b) {
            var item = el("li", "trip-found-bird"), link = el("a", "", b.common);
            link.href = birdUrl(b.sci);
            item.append(link, el("span", "trip-found-day", words(b)));
            return item;
        });
    }

    function show() {
        plan.classList.toggle("is-before", !begun());
        // The birds in the recap's photos, each day's rows marked as found and photographed
        var inRecap = {};
        recapPhotos.querySelectorAll(".recap-bird").forEach(function(row) {
            var sci = row.dataset.sci, on = !!found[sci], shot = !!photographed[sci];
            inRecap[sci] = true;
            pressed(row.querySelector(".recap-found"), on, "is-found", on ? "Found" : "Mark as found");
            pressed(row.querySelector(".recap-shot"), shot, "is-photographed", shot ? "Photographed" : "Mark as photographed");
            row.classList.toggle("is-new", on && onTrip(found[sci].day));
        });
        var newCount = recapPhotos.querySelector("#recap-new-count");
        if (newCount) {
            var fresh = Object.keys(inRecap).filter(function(sci) { return found[sci] && onTrip(found[sci].day); }).length;
            newCount.textContent = fresh;
            newCount.parentNode.hidden = !fresh;
        }
        var anyPhotos = Object.keys(inRecap).length > 0;
        recapTitle.textContent = begun() ? "Trip recap" : "Found on this trip";
        recapPhotos.hidden = !begun();
        // Found on this trip, its own days, and not in the recap already. A bird
        // marked before it is found all the same, and its card says so
        var names = Object.keys(found).filter(function(sci) { return !inRecap[sci] && onTrip(found[sci].day); })
            .sort(function(a, b) { return found[a].common.localeCompare(found[b].common); });
        foundList.replaceChildren.apply(foundList, birdItems(names.map(function(sci) { return { sci: sci, common: found[sci].common }; }),
                                                             function(b) { return dayWords(found[b.sci].day); }));
        foundPart.hidden = anyPhotos && !names.length;
        foundHead.hidden = !begun();
        foundHead.firstChild.textContent = anyPhotos ? "Also found, no photos added " : "Found on this trip ";
        foundNone.hidden = names.length > 0;
        foundNone.textContent = !begun() ? "Birds you mark as found from " + dayWords(CFG.first) + " are listed here." :
            "None yet. Press “Mark as found” on a bird here, or on any bird's page.";
        if (photos) photos.hidden = !begun();
        foundCount.textContent = names.length ? names.length : "";
        showMissed(inRecap);
        plan.querySelectorAll(".trip-mark").forEach(function(button) {
            var on = !!found[button.dataset.sci];
            button.classList.toggle("is-found", on);
            button.setAttribute("aria-pressed", on ? "true" : "false");
            button.querySelector(".trip-mark-words").textContent = on ? "Found" : "Mark as found";
            var card = button.closest(".trip-bird");
            card.classList.toggle("is-found", on);
            card.classList.toggle("is-photographed", !!photographed[button.dataset.sci]);
        });
    }

    function pressed(button, on, cls, words) {
        if (!button) return;
        button.classList.toggle(cls, on);
        button.setAttribute("aria-pressed", on ? "true" : "false");
        button.querySelector(".recap-words").textContent = words;
    }

    // The plan's birds with no photo in the recap, nor one they're happy with:
    // still to photograph on the trip, missed once it's over
    var missedPart = document.getElementById("recap-missed");
    function showMissed(inRecap) {
        var seen = {}, birds = [];
        plan.querySelectorAll(".trip-bird[data-sci]").forEach(function(card) {
            var sci = card.dataset.sci;
            if (seen[sci] || inRecap[sci] || photographed[sci]) return;
            seen[sci] = true;
            birds.push({ sci: sci, common: card.dataset.common, wanted: card.classList.contains("is-wanted") });
        });
        missedPart.hidden = !begun() || !birds.length;
        if (missedPart.hidden) return;
        var over = LeBird.today() > CFG.last;
        document.getElementById("recap-missed-h").textContent = over ? "Planned, no photos this time" : "Still to photograph";
        document.getElementById("recap-missed-about").textContent = over ?
            "The birds in your plan that aren't in your photos." : "The birds in your plan with no photo yet, the ones you want to see first.";
        birds.sort(function(a, b) { return b.wanted - a.wanted; });
        function words(b) { return b.wanted ? "Want to see" : ""; }
        var list = document.getElementById("recap-missed-list"), rest = document.getElementById("recap-missed-rest");
        var fold = document.getElementById("recap-missed-fold");
        list.replaceChildren.apply(list, birdItems(birds.slice(0, MISSED_SHOWN), words));
        rest.replaceChildren.apply(rest, birdItems(birds.slice(MISSED_SHOWN), words));
        fold.hidden = birds.length <= MISSED_SHOWN;
        document.getElementById("recap-missed-count").textContent = birds.length;
    }

    // The recap's buttons: Found works without a signal, as on the plan's cards;
    // Photographed needs one, as on a bird's page
    recap.addEventListener("click", function(e) {
        var button = e.target.closest(".recap-found, .recap-shot");
        if (!button) return;
        var row = button.closest(".recap-bird"), sci = row.dataset.sci, common = row.dataset.common;
        var day = firstPhoto(sci);
        if (button.classList.contains("recap-found")) {
            var on = !found[sci];
            mark(sci, common, on, day);
            said.textContent = common + (on ? " found on this trip." : " taken off the birds you've found.");
        } else {
            togglePhotographed(button, sci, common, day);
        }
    });

    // The day of a bird's first photo in the recap, or the day it'd be marked found
    function firstPhoto(sci) {
        var days = Array.prototype.map.call(recapPhotos.querySelectorAll(".recap-bird"), function(row) {
            return row.dataset.sci === sci ? row.dataset.day : "";
        }).filter(Boolean).sort();
        return days.length ? (days[0] < CFG.first ? CFG.first : days[0] > CFG.last ? CFG.last : days[0]) : dayFound();
    }

    function togglePhotographed(button, sci, common, day) {
        if (button.getAttribute("aria-disabled") === "true") return;
        var on = !photographed[sci], data = new FormData(), note = document.getElementById("recap-status");
        data.append("action", on ? "photographed" : "not-photographed");
        data.append("common_name", common);
        data.append("photographed_on", day);
        data.append("keep_earliest", "1");
        button.setAttribute("aria-disabled", "true");   // not disabled, which would drop the keyboard's focus
        LeBird.busy(button, true);
        note.textContent = "";
        fetch(CFG.markUrl.replace("SCI", encodeURIComponent(sci)), {
            method: "POST", body: data, credentials: "same-origin",
            headers: { "Accept": "application/json", "X-CSRFToken": LeBirdMarks.csrf() }
        }).then(LeBird.json).then(function(state) {
            if (state.photographed) photographed[sci] = true; else delete photographed[sci];
            if (state.found) found[sci] = { common: common, day: state.found_on };
            show();
            keepFound();
            said.textContent = common + (state.photographed ? " added to the birds you've photographed." : " taken off the birds you've photographed.");
        }).catch(function() {
            note.textContent = "Couldn't save that. Check your connection and try again.";
        }).then(function() { button.removeAttribute("aria-disabled"); LeBird.busy(button, false); });
    }

    plan.addEventListener("click", function(e) {
        var want = e.target.closest(".trip-want");
        if (want) return toggleWant(want);
        var button = e.target.closest(".trip-mark");
        if (!button) return;
        var on = !found[button.dataset.sci];
        mark(button.dataset.sci, button.dataset.common, on);
        said.textContent = button.dataset.common + (!on ? " taken off the birds you've found." :
            begun() ? " found on this trip." : " added to the birds you've found.");
    });

    // Want to see, as on the results page: it needs a signal, unlike Found
    function toggleWant(button) {
        if (button.getAttribute("aria-disabled") === "true") return;
        var sci = button.dataset.sci, common = button.dataset.common, on = button.getAttribute("aria-pressed") !== "true";
        var lists = button.closest(".tile-lists"), note = lists.querySelector(".tile-lists-note");
        var data = new FormData();
        data.append("action", on ? "save" : "unsave");
        data.append("common_name", common);
        button.setAttribute("aria-disabled", "true");   // not disabled, which would drop the keyboard's focus
        LeBird.busy(button, true);
        fetch(CFG.markUrl.replace("SCI", encodeURIComponent(sci)), {
            method: "POST", body: data, credentials: "same-origin",
            headers: { "Accept": "application/json", "X-CSRFToken": LeBirdMarks.csrf() }
        }).then(LeBird.json).then(function(state) {
            if (note) note.remove();
            plan.querySelectorAll(".trip-want").forEach(function(b) {
                if (b.dataset.sci !== sci) return;
                b.classList.toggle("is-saved", !!state.saved);
                b.setAttribute("aria-pressed", state.saved ? "true" : "false");
                b.closest(".trip-bird").classList.toggle("is-wanted", !!state.saved);
            });
            said.textContent = common + (state.saved ? " added to the birds you want to see." : " taken off the birds you want to see.");
        }).catch(function() {
            if (!note) note = lists.appendChild(el("p", "tile-lists-note is-error"));
            said.textContent = note.textContent = "Couldn't save that. Check your connection and try again.";
        }).then(function() { button.removeAttribute("aria-disabled"); LeBird.busy(button, false); });
    }

    window.addEventListener("online", send);
    setInterval(send, 60 * 1000);   // a browser doesn't notice a weak signal getting better

    // ── The plan ─────────────────────────────────────────────────────────────

    function when(stamp) {
        var t = new Date(stamp), h = t.getHours();
        var clock = (h % 12 || 12) + ":" + LeBird.two(t.getMinutes()) + (h < 12 ? " AM" : " PM");
        return LeBird.day(t) === LeBird.today() ? "at " + clock : "on " + dayWords(LeBird.day(t)) + " at " + clock;
    }

    function load() {
        plan.setAttribute("aria-busy", "true");
        return fetch(CFG.planUrl, { credentials: "same-origin" }).then(function(r) {
            if (r.redirected) { location.href = CFG.signInUrl; throw new Error("signed out"); }
            if (!r.ok) throw new Error("HTTP " + r.status);
            var stamp = r.headers.get(STAMP), copy = stamp ? null : r.clone();
            return r.text().then(function(html) {
                plan.innerHTML = html;
                plan.setAttribute("aria-busy", "false");
                markToday();
                fillRows(plan);
                show();   // the recap's missed list comes from the plan
                if (stamp) {
                    copyLine.hidden = false;
                    var again = el("button", "link-btn", "Try again");
                    again.type = "button";
                    again.addEventListener("click", function() { signalBack(); location.reload(); });
                    copyLine.replaceChildren("Couldn't reach LeBird, so this is the copy saved " + when(stamp) +
                        ". Birds you mark are sent when there's a signal. ", again);
                } else keep(copy);
            });
        }).catch(function() {
            plan.setAttribute("aria-busy", "false");
            plan.replaceChildren(el("p", "error-box", "The plan couldn't be loaded. Check your connection, then reload the page."));
        });
    }

    // On the trip itself, the days come first, today's before the rest and those already over last
    function markToday() {
        var today = LeBird.today(), day = plan.querySelector('[data-day="' + today + '"]');
        if (!day) return;
        day.classList.add("is-today");
        day.querySelector(".trip-day-name").textContent = "Today";
        plan.querySelectorAll("[data-day]").forEach(function(d) { if (d.dataset.day < today) d.parentNode.append(d); });
        plan.prepend(day.closest(".trip-sec"));
    }

    // ── The copy for when there's no signal ──────────────────────────────────

    function stamped(response) {
        return response.blob().then(function(body) {
            return new Response(body, { headers: {
                "Content-Type": response.headers.get("Content-Type") || "text/html", "X-LeBird-Kept": new Date().toISOString(),
                "Content-Security-Policy": response.headers.get("Content-Security-Policy") || ""
            } });
        });
    }

    function keepPage(cache) {
        return fetch(location.pathname, { credentials: "same-origin" }).then(function(r) {
            if (r.ok && !r.redirected && !r.headers.get(STAMP)) return stamped(r).then(function(c) { return cache.put(location.pathname, c); });
        });
    }

    // Everything this page has loaded from LeBird, the fonts its styles name, and the plan's photos
    function files() {
        var urls = performance.getEntriesByType("resource").map(function(e) { return e.name; });
        document.querySelectorAll("link[rel~=stylesheet], link[rel=preload], link[rel~=icon], script[src], .site-nav img").forEach(function(part) {
            urls.push(part.href || part.src);
        });
        Array.prototype.forEach.call(document.styleSheets, function(sheet) {
            if (!sheet.href || sheet.href.indexOf(location.origin) !== 0) return;
            Array.prototype.forEach.call(sheet.cssRules, function(rule) {
                var font = rule instanceof CSSFontFaceRule && /url\(["']?([^"')]+)/.exec(rule.cssText);
                if (font) urls.push(new URL(font[1], sheet.href).href);
            });
        });
        urls = urls.filter(function(url) { return url.indexOf(location.origin + CFG.staticUrl) === 0; });
        plan.querySelectorAll(".tile-photo img").forEach(function(img) { urls.push(img.src); });
        return urls.filter(function(url, i) { return urls.indexOf(url) === i; });
    }

    function keep(planCopy) {
        if (CFG.last < LeBird.today()) return Promise.resolve();   // over: nobody needs it in the field
        if (!navigator.serviceWorker || !window.caches) return Promise.resolve();   // only over https, and not in every private window
        return navigator.serviceWorker.register(CFG.workerUrl).then(function() { return caches.open(KEPT); }).then(function(cache) {
            return Promise.all([
                keepPage(cache),
                stamped(planCopy).then(function(c) { return cache.put(CFG.planUrl, c); })
            ].concat(files().map(function(url) {
                var ours = url.indexOf(location.origin) === 0;
                return Promise.resolve(ours ? null : cache.match(url)).then(function(have) {
                    if (have) return;
                    return fetch(url, { mode: ours ? "same-origin" : "cors" }).then(function(r) { if (r.ok) return cache.put(url, r); });
                }).catch(function() { /* one photo short is still a copy */ });
            })));
        }).then(function() {
            keepFound();   // birds marked while it was being saved
            copyLine.hidden = false;
            copyLine.textContent = "Saved in this browser " + when(new Date()) + ", so this page opens without a signal. Bookmark it or leave it open: the rest of LeBird needs one." +
                (begun() ? "" : " Open it again the day before you go, for the latest forecast.");
        }).catch(function() { /* storage blocked or full: the page just needs a signal */ });
    }

    // Write the birds found (and photographed) into the kept copy of this page, so it never shows fewer than this one
    var writing = Promise.resolve();
    function keepFound() {
        if (!navigator.serviceWorker || !window.caches) return;
        CFG.photographed = Object.keys(photographed).sort();
        writing = writing.then(function() { return caches.open(KEPT); }).then(function(cache) {
            return cache.match(location.pathname, { ignoreVary: true }).then(function(copy) {
                return copy && copy.text().then(function(html) {
                    return cache.put(location.pathname, new Response(withFound(html, CFG), { headers: copy.headers }));
                });
            });
        }).catch(function() { /* storage blocked: no copy to keep up to date */ });
    }

    // After the recap changes: a new copy of the page, if one is kept
    function refreshCopy() {
        if (CFG.last < LeBird.today() || !navigator.serviceWorker || !window.caches) return;
        caches.open(KEPT).then(function(cache) {
            return cache.match(location.pathname, { ignoreVary: true }).then(function(had) { if (had) return keepPage(cache); });
        }).then(keepFound).catch(function() { /* the old copy stays */ });
    }

    window.LeBirdTrip = { config: CFG, found: found, photographed: photographed, show: show, dayFound: dayFound,
                          keepFound: keepFound, refreshCopy: refreshCopy };
    show();
    send();
    load();
}());

// A list of birds whose last row has room takes birds from the ones folded away
// under it ("Show 2 more on your list"), rather than hide them beside an empty
// space, and a fold that would hide just one bird shows it instead. The fold
// goes once it's empty. How many fit in a row is the grid's.
function fillRows(root) {
    root.querySelectorAll(".trip-birds + .more-birds").forEach(function(fold) {
        var list = fold.previousElementSibling, more = fold.querySelector(".trip-birds");
        if (!more) return;
        var columns = getComputedStyle(list).gridTemplateColumns.split(" ").filter(Boolean).length || 1;
        var room = (columns - list.children.length % columns) % columns;
        for (; room > 0 && more.firstElementChild; room--) list.append(more.firstElementChild);
        if (more.children.length === 1) list.append(more.firstElementChild);
        if (!more.children.length) return fold.remove();
        var words = fold.querySelector(".when-closed");
        words.textContent = words.textContent.replace(/\d+/, more.children.length);
    });
}

// Add to calendar: open after making or stopping its link, which comes back to it
(function() {
    var fold = document.getElementById && document.getElementById("trip-calendar");
    if (!fold) return;
    if (location.hash === "#trip-calendar") fold.open = true;
    var button = fold.querySelector("[data-copy]"), link = fold.querySelector("[data-copy-from]");
    if (!button || !navigator.clipboard) return;
    var words = button.textContent, timer;
    button.hidden = false;
    link.addEventListener("focus", function() { link.select(); });
    button.addEventListener("click", function() {
        navigator.clipboard.writeText(link.value).then(function() {
            button.textContent = "Copied";
            var said = document.getElementById("trip-said");
            if (said) said.textContent = "Copied the calendar link";
            clearTimeout(timer);
            timer = setTimeout(function() { button.textContent = words; }, 2000);
        }, function() { link.focus(); });   // not allowed: the link is selected, to copy by hand
    });
}());

// Changing the days: the last day never comes before the first, so moving the
// first past it moves the last day along with it
(function() {
    if (!document.querySelectorAll) return;   // a kept copy being read, not a page
    document.querySelectorAll(".trip-dates").forEach(function(form) {
        var first = form.querySelector("[name=first]"), last = form.querySelector("[name=last]");
        if (!first || !last) return;
        function keepInOrder() {
            last.min = first.value;
            if (first.value && last.value < first.value) last.value = first.value;
        }
        first.addEventListener("change", keepInOrder);
        keepInOrder();
    });
}());
