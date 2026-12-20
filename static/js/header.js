/* LeBird's header: it turns to frosted glass once the page scrolls under it,
   slides away going down and comes back going up, and one amber pill glides
   between its links. On narrow screens its links are in a full-screen menu.
   Its looks are in birdlens.css ("The header"). Loaded straight after the
   header, so it's in place before the page paints. */
(function() {
    "use strict";
    var header = document.querySelector(".site-nav");
    if (!header) return;
    var bar = header.querySelector(".site-nav-inner");

    // ── The pill: rests on this page's link, and goes to the one pointed at ──

    var pill = bar.querySelector(".nav-pill");
    var links = Array.prototype.slice.call(bar.querySelectorAll(".site-links a, .nav-account"));
    var here = links.filter(function(a) { return a.getAttribute("aria-current") === "page"; })[0] || null;
    var lit = null;

    // On some pages none of the links is this page: then the pill fades in where
    // it's wanted, rather than sliding from where it was last
    function light(link, atOnce) {
        if (link && link.offsetWidth) {
            var jump = atOnce || !lit;
            if (jump) pill.style.transition = "none";
            pill.style.width = link.offsetWidth + "px";
            pill.style.height = link.offsetHeight + "px";
            pill.style.transform = "translate(" + link.offsetLeft + "px, " + link.offsetTop + "px)";
            if (jump) { void pill.offsetWidth; pill.style.transition = ""; }
        } else link = null;
        pill.style.opacity = link ? "1" : "0";
        links.forEach(function(a) { a.classList.toggle("is-lit", a === link); });
        lit = link;
    }
    function rest() { light(here); }
    function linkAt(e) { return e.target.closest ? e.target.closest(".site-links a, .nav-account") : null; }

    header.classList.add("is-live");
    light(here, true);
    bar.addEventListener("pointerover", function(e) {
        if (e.pointerType !== "mouse") return;
        var link = linkAt(e);
        if (link) light(link);
        else if (e.target.closest(".wordmark")) rest();   // but not for the gaps between links
    });
    bar.addEventListener("pointerleave", rest);
    bar.addEventListener("focusin", function(e) {
        show();
        var link = linkAt(e);
        if (link && link.matches(":focus-visible")) light(link);
    });
    bar.addEventListener("focusout", function(e) { if (!bar.contains(e.relatedTarget)) rest(); });
    bar.addEventListener("click", function(e) { var link = linkAt(e); if (link) light(link); });   // a tap, as the page loads

    // Account's menu opens on hover or focus (birdlens.css); Escape sends it away
    // until the pointer or the keyboard leaves it
    var accountBox = bar.querySelector(".nav-account-box");
    if (accountBox) {
        accountBox.addEventListener("keydown", function(e) {
            if (e.key !== "Escape" || accountBox.classList.contains("is-shut")) return;
            accountBox.classList.add("is-shut");
            accountBox.querySelector(".nav-account").focus();
        });
        accountBox.addEventListener("pointerleave", function() { accountBox.classList.remove("is-shut"); });
        accountBox.addEventListener("focusout", function(e) {
            if (!accountBox.contains(e.relatedTarget)) accountBox.classList.remove("is-shut");
        });
    }
    // The next page fades in over a picture of this one, so the pill finishes its move first
    window.addEventListener("pageswap", function() { header.classList.add("is-leaving"); light(lit, true); });
    // Measured again whenever anything in the bar changes size: the window, or the fonts arriving
    if (window.ResizeObserver) {
        var sizes = new ResizeObserver(function() { light(lit || here, true); });
        [bar, bar.querySelector(".wordmark")].concat(links).forEach(function(el) { sizes.observe(el); });
    }

    // ── Glass, and out of the way while reading down the page ────────────────

    var NEAR_TOP = 120;    // it never leaves the top of a page
    var MEANT = 8;         // shorter moves are a resting finger, not a change of mind
    var last = null;       // where the page was; unknown until it first scrolls

    function show() { header.classList.remove("is-away"); }
    function scrolled() {
        var y = Math.min(Math.max(window.scrollY, 0), document.documentElement.scrollHeight - window.innerHeight);
        header.classList.toggle("is-glass", y > 8);
        // The first scroll may be the browser going back to where you were, which isn't reading on
        if (last === null || y <= NEAR_TOP) show();
        else if (Math.abs(y - last) < MEANT) return;
        else header.classList.toggle("is-away", y > last && !bar.querySelector(":focus-visible"));
        last = y;
    }
    window.addEventListener("scroll", scrolled, { passive: true });
    header.classList.toggle("is-glass", window.scrollY > 8);

    // ── The menu on narrow screens ───────────────────────────────────────────

    var menu = document.getElementById("nav-menu"), opener = document.getElementById("nav-open");

    function finish() {
        menu.classList.remove("is-closing");
        if (menu.open) menu.close();
    }
    function closeMenu() {
        if (!menu.open || menu.classList.contains("is-closing")) return;
        menu.classList.add("is-closing");
        // Closed when its circle has, or at once where nothing moves
        var moving = menu.getAnimations ? menu.getAnimations() : [];
        if (!moving.length) return finish();
        Promise.all(moving.map(function(a) { return a.finished; })).then(finish, finish);
    }
    opener.addEventListener("click", function() { menu.showModal(); opener.setAttribute("aria-expanded", "true"); });
    document.getElementById("nav-close").addEventListener("click", closeMenu);
    menu.addEventListener("cancel", function(e) { e.preventDefault(); closeMenu(); });   // Escape
    menu.addEventListener("close", function() {
        opener.setAttribute("aria-expanded", "false");
        opener.focus({ preventScroll: true });   // Safari doesn't focus a tapped button, so it has nowhere to go back to
    });
    // Widened until the links show again, or brought back by the Back button
    window.addEventListener("resize", function() { if (menu.open && !opener.offsetWidth) finish(); });
    window.addEventListener("pageshow", function(e) { if (e.persisted) { header.classList.remove("is-leaving"); finish(); rest(); } });
})();
