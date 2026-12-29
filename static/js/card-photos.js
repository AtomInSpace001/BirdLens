/* More photos of a card's bird: arrows over the photo of a bird's card, on the
   results page and a trip's, step through up to four of the bird's photos on
   iNaturalist, each with its own credit. They come from
   /species/<name>/photos/ (birds.views.species_photos_view), asked for once the
   pointer rests on a card, so a pointer only passing over asks for nothing.
   The arrows show only for a bird with more than one photo, and only where
   there's a pointer to rest (birdlens.css, "More photos of a card's bird"):
   on a phone a tap opens the bird, whose page has its photos. The Compare
   page's two photos open nothing, so theirs are always there, on phones too. */
(function() {
    "use strict";
    var me = document.currentScript, address = me && me.dataset.url;
    if (!address || !document.addEventListener) return;

    var ALWAYS = ".compare-bird[data-sci]";
    var CARDS = ".species-card[data-sci], .trip-bird[data-sci], " + ALWAYS;
    var MOST = 4;          // as PHOTOS_PER_BIRD in sightings/services/inaturalist.py
    var ASK_AFTER = 400;   // how long the pointer rests on a card before its photos are asked for
    var lists = {};        // each bird's photos once asked for, by scientific name
    var resting = null, timer = null;

    function ask(sci) {
        if (!lists[sci]) {
            lists[sci] = fetch(address.replace("SCI", encodeURIComponent(sci)), { credentials: "same-origin" })
                .then(function(r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
                .then(function(found) { return found.photos || []; })
                .catch(function() { delete lists[sci]; return null; });   // ask again next time
        }
        return lists[sci];
    }

    // iNaturalist's photos are .../photos/<number>/<size>.jpg: the same photo at any size
    function photoNumber(url) {
        var found = /\/photos\/(\d+)\//.exec(url || "");
        return found ? found[1] : url;
    }

    function button(cls, words, path) {
        var b = document.createElement("button");
        b.type = "button";
        b.className = "card-photo-btn " + cls;
        b.setAttribute("aria-label", words);
        b.innerHTML = '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="' + path +
            '" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
        return b;
    }

    // The arrows and the count, over the card's photo; null for a card without one
    function setUp(card) {
        if (card.photoNav !== undefined) return card.photoNav;
        var box = card.querySelector(".tile-photo"), img = box && box.querySelector("img");
        card.photoNav = null;
        if (!img) return null;
        var name = card.dataset.common || card.dataset.sci, credit = box.querySelector(".tile-credit");
        var nav = document.createElement("div");
        nav.className = "card-photo-nav";
        nav.append(button("card-photo-prev", "Previous photo of " + name, "M10 3.5L5.5 8l4.5 4.5"),
                   button("card-photo-next", "Next photo of " + name, "M6 3.5l4.5 4.5L6 12.5"));
        var count = document.createElement("span");
        count.className = "card-photo-count";
        count.setAttribute("aria-live", "polite");
        nav.append(count);
        card.append(nav);
        card.photoNav = nav;
        card.photos = [{ url: img.getAttribute("src"), credit: credit ? credit.textContent : "" }];
        card.photoAt = 0;
        return nav;
    }

    // Over the photo, wherever the card's layout put it
    function place(card) {
        var nav = card.photoNav, box = card.querySelector(".tile-photo");
        nav.style.left = box.offsetLeft + "px";
        nav.style.top = box.offsetTop + "px";
        nav.style.width = box.offsetWidth + "px";
        nav.style.height = box.offsetHeight + "px";
    }

    // The card's own photo first, then the bird's others, up to MOST
    function learn(card) {
        return ask(card.dataset.sci).then(function(found) {
            if (!found) return;
            var have = card.photos.map(function(p) { return photoNumber(p.url); });
            found.forEach(function(p) {
                if (card.photos.length < MOST && p.url && have.indexOf(photoNumber(p.url)) < 0) {
                    card.photos.push(p);
                    have.push(photoNumber(p.url));
                }
            });
            card.classList.toggle("has-photos", card.photos.length > 1);
            card.photoNav.querySelector(".card-photo-count").textContent = (card.photoAt + 1) + " of " + card.photos.length;
        });
    }

    function show(card, at) {
        var photo = card.photos[at], box = card.querySelector(".tile-photo"), img = box.querySelector("img");
        var next = new Image();
        card.photoAt = at;
        card.photoNav.querySelector(".card-photo-count").textContent = (at + 1) + " of " + card.photos.length;
        next.onload = next.onerror = function() {
            if (card.photoAt !== at) return;   // pressed again meanwhile
            img.src = photo.url;
            var credit = box.querySelector(".tile-credit");
            if (!credit && photo.credit) {
                credit = document.createElement("span");
                credit.className = "tile-credit";
                img.after(credit);
            }
            if (credit) credit.textContent = photo.credit;
            // Ready for the next press
            var after = card.photos[(at + 1) % card.photos.length];
            if (after) new Image().src = after.url;
        };
        next.src = photo.url;
    }

    function step(card, by) {
        learn(card).then(function() {
            if (card.photos.length > 1) show(card, (card.photoAt + by + card.photos.length) % card.photos.length);
        });
    }

    function rest(card) {
        if (card === resting) return;
        clearTimeout(timer);
        resting = card;
        if (!card || !setUp(card)) return;
        place(card);
        if (!card.classList.contains("has-photos")) timer = setTimeout(function() { learn(card); }, ASK_AFTER);
    }

    document.addEventListener("pointerover", function(e) {
        if (e.pointerType !== "mouse") return;
        rest(e.target.closest ? e.target.closest(CARDS) : null);
    }, { passive: true });
    document.addEventListener("focusin", function(e) {
        var card = e.target.closest ? e.target.closest(CARDS) : null;
        if (card && e.target.matches(":focus-visible")) rest(card);
    });
    document.addEventListener("click", function(e) {
        var pressed = e.target.closest ? e.target.closest(".card-photo-btn") : null;
        if (!pressed) return;
        var card = pressed.closest(CARDS);
        if (card && card.photoNav) step(card, pressed.classList.contains("card-photo-prev") ? -1 : 1);
    });

    document.querySelectorAll(ALWAYS).forEach(function(card) {
        if (!setUp(card)) return;
        new ResizeObserver(function() { place(card); }).observe(card.querySelector(".tile-photo"));
        learn(card);
    });
}());
