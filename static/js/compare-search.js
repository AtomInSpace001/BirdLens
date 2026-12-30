/* The search for any bird to compare with this one (partials/compare_search.html).
   Birds that match drop down while a name is typed, each a link to its Compare page;
   the list comes from birds.views.compare_find_view. The Compare button, or Enter,
   opens the best match, and does so without this script too. */
(function() {
    "use strict";
    var form = document.getElementById("compare-search");
    if (!form || !window.fetch) return;
    var WAIT = 150;   // after the last key, as the place boxes do
    var input = form.elements.q, list = document.getElementById("compare-matches"), said = form.querySelector('[role="status"]');
    var timer = null, asked = 0;
    var nothing = null;   // what was typed, once no bird is found to match it

    function links() { return Array.from(list.querySelectorAll("a")); }
    function typed() { return input.value.trim(); }
    function isOpen() { return input.getAttribute("aria-expanded") === "true"; }
    // Low in the window, or over a phone's keyboard, the list opens out of sight: scroll
    // until it's all there, but never so far that the page's header covers the box
    function reveal() {
        var view = window.visualViewport, foot = view ? view.offsetTop + view.height : window.innerHeight;
        var over = list.getBoundingClientRect().bottom + 16 - foot;
        var room = form.getBoundingClientRect().top - 140;
        if (over <= 0 || room <= 0) return;
        var calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        window.scrollBy({ top: Math.min(over, room), behavior: calm ? "auto" : "smooth" });
    }
    function show(open) {
        list.style.display = open ? "block" : "none";
        input.setAttribute("aria-expanded", String(open));
        if (open) reveal();
    }
    function close() {
        clearTimeout(timer);
        asked++;   // a list still on its way is ignored
        show(false);
    }

    function find() {
        var mine = ++asked, what = typed(), ask = new URLSearchParams(new FormData(form));
        ask.set("partial", "1");
        fetch(form.action + "?" + ask, { credentials: "same-origin" })
            .then(function(r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.text(); })
            .then(function(html) {
                if (mine !== asked) return;   // typed on meanwhile
                list.innerHTML = html;
                var n = links().length;
                nothing = n ? null : what;
                said.textContent = n ? n + (n === 1 ? " bird" : " birds") + " listed below" : list.textContent.trim();
                show(true);
            })
            .catch(function() { if (mine === asked) show(false); });   // the button still works
    }

    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-controls", list.id);
    input.setAttribute("aria-expanded", "false");

    input.addEventListener("input", function() {
        if (!typed()) { close(); return; }
        clearTimeout(timer);   // the last list stays until the next one comes
        asked++;
        timer = setTimeout(find, WAIT);
    });
    function open() { if (typed() && !isOpen()) find(); }
    input.addEventListener("focus", open);
    input.addEventListener("click", open);
    form.addEventListener("keydown", function(e) {
        var all = links(), at = all.indexOf(document.activeElement);
        if (e.key === "Escape") { if (at >= 0) input.focus(); close(); }
        if (e.key === "ArrowDown") {
            e.preventDefault();
            if (!isOpen()) open(); else if (all[at + 1]) all[at + 1].focus();
        }
        if (e.key === "ArrowUp" && at >= 0) { e.preventDefault(); (all[at - 1] || input).focus(); }
    });
    form.addEventListener("submit", function(e) {
        // Nothing typed, or no bird has that name, which the list says
        if (typed() && typed() !== nothing) return;
        e.preventDefault();
        input.focus();
        open();
    });

    form.addEventListener("focusout", function(e) { if (!form.contains(e.relatedTarget)) close(); });
    // A press on the list leaves the focus in the box, so the list stays for the click
    list.addEventListener("mousedown", function(e) { e.preventDefault(); });
    document.addEventListener("click", function(e) { if (!form.contains(e.target)) close(); });
    window.addEventListener("pagehide", close);   // for a page come back to
}());
