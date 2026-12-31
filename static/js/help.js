/* Help: the header's ? menu, and starting LeBird's tours (birds/guide.py).

   A tour's own files (js/tour.js and css/tour.css) load only when one is asked for, by a
   link or button with data-tour or by ?tour= in the address, or is under way. While one is,
   this browser tab remembers how far it has got, so it can go on from page to page.
   Loaded with defer, so the page is there. */
(function() {
    "use strict";
    var help = document.getElementById("nav-help");
    if (!help) return;

    // ── The menu: closed by Escape, a press elsewhere, or the keyboard moving on ──

    help.addEventListener("keydown", function(e) {
        if (e.key !== "Escape" || !help.open) return;
        help.open = false;
        help.querySelector("summary").focus();
    });
    help.addEventListener("focusout", function(e) {
        if (e.relatedTarget && !help.contains(e.relatedTarget)) help.open = false;
    });
    document.addEventListener("click", function(e) { if (!help.contains(e.target)) help.open = false; });
    help.querySelectorAll("li[hidden]").forEach(function(li) { li.hidden = false; });   // it needs scripts, and here they are

    // ── How far a tour has got: {tour, i: its stop, went: the pages it's been to} ──

    var KEY = "lebird-tour", TOURED = "lebird-toured";
    var STALE = 30 * 60 * 1000;   // left alone this long, it's over
    var now = null;               // for this page, where the browser won't store it

    window.LeBirdHelp = {
        read: function() {
            try { now = JSON.parse(sessionStorage.getItem(KEY)); } catch (e) { /* storage blocked */ }
            return now && Date.now() - now.at < STALE ? now : null;
        },
        keep: function(state) {
            now = state;
            now.at = Date.now();
            try { sessionStorage.setItem(KEY, JSON.stringify(now)); } catch (e) { /* storage blocked */ }
        },
        // Over: and the home page needn't offer the outing again
        forget: function(toured) {
            now = null;
            try {
                sessionStorage.removeItem(KEY);
                if (toured) localStorage.setItem(TOURED, "1");
            } catch (e) { /* storage blocked */ }
            var invite = document.getElementById("tour-invite");
            if (toured && invite) invite.hidden = true;
        }
    };

    // ── Starting one ─────────────────────────────────────────────────────────

    var files = null;   // the tour's files, once asked for
    function add(tag, attrs) {
        return new Promise(function(done, failed) {
            var el = document.createElement(tag);
            Object.keys(attrs).forEach(function(k) { el[k] = attrs[k]; });
            el.onload = done;
            el.onerror = failed;
            document.head.append(el);
        });
    }
    function load() {
        if (!files) {
            files = Promise.all([
                fetch(help.dataset.tours).then(LeBird.json),
                add("link", { rel: "stylesheet", href: help.dataset.style }),
                add("script", { src: help.dataset.script })
            ]).then(function(got) { return got[0]; });
            files.catch(function() { files = null; });   // so another press tries again
        }
        return files;
    }
    function go() { return load().then(function(words) { LeBirdTour.go(words); }); }

    // Caught before the page hears it, so its "still loading" screen doesn't think the link was followed
    document.addEventListener("click", function(e) {
        var asks = e.target.closest && e.target.closest("[data-tour]");
        if (!asks || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        var name = asks.dataset.tour;
        if (name === "outing" && help.dataset.page !== "home") return;   // it begins there: the link leads to it
        e.preventDefault();
        var before = now;
        LeBirdHelp.keep({ tour: name, i: 0, went: {} });
        LeBird.busy(asks, true);
        go().then(function() { help.open = false; }, function() {
            if (before) LeBirdHelp.keep(before); else LeBirdHelp.forget();
            asks.textContent = "It didn't load. Try again?";
        }).then(function() { LeBird.busy(asks, false); });
    }, true);

    var address = new URL(location.href), named = address.searchParams.get("tour");
    if (named) {
        // Out of the address, so going back or sharing the page doesn't start it again
        address.searchParams.delete("tour");
        history.replaceState(history.state, "", address);
        LeBirdHelp.keep({ tour: named, i: 0, went: {} });
    }
    if (LeBirdHelp.read()) go().catch(function() { /* no signal: the page is still the page */ });
    // Brought back by the Back button, as it was left
    window.addEventListener("pageshow", function(e) { if (e.persisted && window.LeBirdTour) go(); });
})();
