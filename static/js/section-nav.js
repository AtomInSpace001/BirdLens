/* "On this page": a row of links to a long page's sections, kept under the
   header (or at the top while the header is out of the way).

   A page opts in with <nav class="section-nav" data-sections="CSS selector"
   aria-label="..." hidden>. Each matching section that's showing becomes a
   link, named by its data-nav or else its first heading, and the row shows
   once there are MIN_SECTIONS of them (or the nav's data-min). Sections that turn up or hide later
   (a plan loaded after the page, a card with nothing to show) are followed.
   The link to the section being read is marked, and kept in view when the
   row scrolls sideways on a phone. */
(function() {
    var MIN_SECTIONS = 4;
    // A section is being read once its top comes this far under the row: a jump
    // stops short of the row by the header's height too, and the header then
    // slides away going down the page
    var LINE = 120;

    function shown(el) { return !el.hidden && el.getClientRects().length > 0; }

    // The sections worth a link: showing, with an id to go to. [{id, label}]
    function pick(sections) {
        var out = [];
        sections.forEach(function(s) {
            if (!s.id || !shown(s)) return;
            var heading = s.querySelector("h2, h3");
            var label = (s.getAttribute("data-nav") || (heading ? heading.textContent : "")).replace(/\s+/g, " ").trim();
            if (label) out.push({ id: s.id, label: label });
        });
        return out;
    }

    // The section being read: the last whose top has passed the line, or the
    // last of all once the page can't scroll further
    function current(tops, line, atEnd) {
        if (atEnd) return tops.length - 1;
        var at = 0;
        tops.forEach(function(top, i) { if (top <= line) at = i; });
        return at;
    }

    window.LeBirdSections = { pick: pick, current: current, MIN_SECTIONS: MIN_SECTIONS };

    var nav = document.querySelector(".section-nav[data-sections]");
    if (!nav) return;
    var root = document.documentElement;
    var header = document.querySelector(".site-nav");
    var bar = header && header.querySelector(".site-nav-inner");
    var list = document.createElement("ol");
    nav.appendChild(list);
    var picked = [], links = [], lit = -1;
    var still = window.matchMedia("(prefers-reduced-motion: reduce)");

    function build() {
        var found = pick(Array.prototype.slice.call(document.querySelectorAll(nav.getAttribute("data-sections"))));
        var same = found.length === picked.length && found.every(function(s, i) {
            return s.id === picked[i].id && s.label === picked[i].label;
        });
        if (same) return;
        picked = found;
        nav.hidden = found.length < (parseInt(nav.getAttribute("data-min"), 10) || MIN_SECTIONS);
        root.classList.toggle("has-section-nav", !nav.hidden);
        list.textContent = "";
        links = found.map(function(s) {
            var li = document.createElement("li"), a = document.createElement("a");
            a.href = "#" + s.id;
            a.textContent = s.label;
            li.appendChild(a);
            list.appendChild(li);
            return a;
        });
        lit = -1;
        measure();
        spy();
    }

    // Where the row sticks, and how far a jump to a section stops short of it
    function measure() {
        // The header's bar ends this far down while it's showing (the header sticks a
        // little above the top on wide screens, at it on phones)
        if (bar) {
            var stuck = parseFloat(window.getComputedStyle(header).top) || 0;
            root.style.setProperty("--head-h", Math.max(0, bar.offsetTop + bar.offsetHeight + stuck) + "px");
        }
        root.style.setProperty("--section-nav-h", (nav.hidden ? 0 : nav.offsetHeight) + "px");
    }

    function spy() {
        if (nav.hidden || !links.length) return;
        var line = nav.getBoundingClientRect().bottom + LINE;
        var tops = picked.map(function(s) {
            var el = document.getElementById(s.id);
            return el ? el.getBoundingClientRect().top : Infinity;
        });
        var atEnd = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2;
        var at = current(tops, line, atEnd && window.scrollY > 0);
        if (at === lit) return;
        if (lit >= 0 && links[lit]) links[lit].removeAttribute("aria-current");
        lit = at;
        var a = links[at];
        a.setAttribute("aria-current", "true");
        // Keep it in view along the row, without moving the page
        var left = a.offsetLeft - (list.clientWidth - a.offsetWidth) / 2;
        if (list.scrollWidth > list.clientWidth) list.scrollTo({ left: Math.max(0, left), behavior: still.matches ? "auto" : "smooth" });
    }

    var queued = false;
    function soon(fn) {
        if (queued) return;
        queued = true;
        window.requestAnimationFrame(function() { queued = false; fn(); });
    }
    window.addEventListener("scroll", function() { soon(spy); }, { passive: true });
    window.addEventListener("resize", function() { soon(function() { measure(); spy(); }); });

    // Sections shown, hidden or loaded later
    var waiting = null;
    new MutationObserver(function() {
        clearTimeout(waiting);
        waiting = setTimeout(build, 150);
    }).observe(document.getElementById("main") || document.body,
               { childList: true, subtree: true, attributes: true, attributeFilter: ["hidden", "style"] });
    if (window.ResizeObserver && header) new ResizeObserver(measure).observe(header);

    build();
}());
