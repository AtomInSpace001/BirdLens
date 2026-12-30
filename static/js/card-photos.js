/* More photos of a bird: arrows over its photo step through up to four of the
   bird's photos on iNaturalist, each with its own credit. They come from
   /species/<name>/photos/ (birds.views.species_photos_view). The arrows show
   only for a bird with more than one photo.
   On a bird's card, on the results page and a trip's, the photos are asked for
   once the pointer rests on it, so a pointer only passing over asks for
   nothing, and a phone, with no pointer to rest, has no arrows: a tap opens
   the bird. The photos on the bird's own page and on Compare open nothing, so
   theirs are always there, on phones too. */
(function() {
    "use strict";
    var me = document.currentScript, address = me && me.dataset.url;
    if (!address || !document.addEventListener) return;

    var ALWAYS = ".compare-bird[data-sci], .species-figure[data-sci]";
    var CARDS = ".species-card[data-sci], .trip-bird[data-sci], " + ALWAYS;
    var PHOTO = ".tile-photo, .species-photo";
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
        var box = card.querySelector(PHOTO), img = box && box.querySelector("img");
        card.photoNav = null;
        if (!img) return null;
        var name = card.dataset.common || card.dataset.sci;
        var over = box.querySelector(".tile-credit"), below = card.querySelector(".photo-credit");
        var nav = document.createElement("div");
        nav.className = "card-photo-nav";
        nav.append(button("card-photo-prev", "Previous photo of " + name, "M10 3.5L5.5 8l4.5 4.5"),
                   button("card-photo-next", "Next photo of " + name, "M6 3.5l4.5 4.5L6 12.5"));
        var count = document.createElement("span");
        count.className = "card-photo-count";
        count.setAttribute("aria-live", "polite");
        nav.append(count);
        card.append(nav);
        box.classList.add("busy-zone");
        card.photoNav = nav;
        card.photos = [{ src: img.getAttribute("src"), srcset: img.getAttribute("srcset"),
                         credit: over ? over.textContent : "", below: below && Array.from(below.childNodes) }];
        card.photoAt = card.photoShown = 0;
        card.photoSizes = img.getAttribute("sizes");
        return nav;
    }

    // Over the photo, wherever the card's layout put it
    function place(card) {
        var nav = card.photoNav, box = card.querySelector(PHOTO);
        nav.style.left = box.offsetLeft + "px";
        nav.style.top = box.offsetTop + "px";
        nav.style.width = box.offsetWidth + "px";
        nav.style.height = box.offsetHeight + "px";
    }

    function count(card) {
        card.classList.toggle("has-photos", card.photos.length > 1);
        card.photoNav.querySelector(".card-photo-count").textContent = (card.photoAt + 1) + " of " + card.photos.length;
    }

    // The card's own photo first, then the bird's others, up to MOST
    function learn(card) {
        return ask(card.dataset.sci).then(function(found) {
            if (!found || card.photosKnown) return;
            card.photosKnown = true;
            var have = card.photos.map(function(p) { return photoNumber(p.src); });
            var big = !!card.querySelector(".species-photo");   // the bird's own page: as large as the screen can use
            found.forEach(function(p) {
                if (card.photos.length >= MOST || !p.url || have.indexOf(photoNumber(p.url)) >= 0) return;
                have.push(photoNumber(p.url));
                card.photos.push({ src: big && p.large || p.url, credit: p.credit, page: p.page,
                                   srcset: big && p.large ? p.url + " 500w, " + p.large + " 1024w" : "" });
            });
            count(card);
        });
    }

    // The place in the card's photos of the one after this (by: 1) or before it (-1)
    function beside(card, by) { return (card.photoAt + by + card.photos.length) % card.photos.length; }

    // A photo as an <img> of its own, which starts loading
    function picture(card, photo) {
        var showing = card.querySelector(PHOTO).querySelector("img"), img = new Image();
        img.alt = showing.alt;
        if (photo.srcset) { img.sizes = card.photoSizes || ""; img.srcset = photo.srcset; }
        img.src = photo.src;
        photo.asked = true;
        return img;
    }
    // Have the next one loaded before it's asked for
    function ready(card, by) {
        var photo = card.photosKnown && card.photos[beside(card, by)];
        if (photo && !photo.asked) picture(card, photo);
    }

    // Whose photo it is: along its foot on a card, and below it, with a link to
    // its page on iNaturalist, on the bird's own page
    function sayWhose(card, photo) {
        var box = card.querySelector(PHOTO), below = card.querySelector(".photo-credit"), over = box.querySelector(".tile-credit");
        if (below) {
            if (!photo.below) {
                var who = document.createElement(photo.page ? "a" : "span");
                who.textContent = photo.credit;
                if (photo.page) { who.href = photo.page; who.target = "_blank"; who.rel = "noopener"; }
                photo.below = photo.credit ? ["Photo: ", who, ", iNaturalist"] : ["Photo: iNaturalist"];
            }
            below.replaceChildren.apply(below, photo.below);
            return;
        }
        if (!over && photo.credit) {
            over = document.createElement("span");
            over.className = "tile-credit";
            box.append(over);   // last, so it's drawn over the photo
        }
        if (over) over.textContent = photo.credit;
    }

    function show(card, at, by) {
        var photo = card.photos[at], box = card.querySelector(PHOTO), showing = box.querySelector("img");
        var img = picture(card, photo), mine = card.photoTurn = {};
        card.photoAt = at;
        count(card);
        // Behind the bird page's first photo is a small copy, for until it has loaded
        if (showing.complete && showing.naturalWidth) box.style.backgroundImage = "none";
        box.setAttribute("aria-busy", "true");   // a photo that takes long says so (.busy-zone)
        function here(then) {
            return function() {
                if (card.photoTurn !== mine) return;   // pressed again meanwhile
                then();
                box.removeAttribute("aria-busy");
            };
        }
        img.onload = here(function() {
            card.photoShown = card.photos.indexOf(photo);
            LeBirdFx.turn(box, img, by);
            sayWhose(card, photo);
            ready(card, by);
        });
        // One that's gone is left out, and the photo that's showing stays
        img.onerror = here(function() {
            var kept = card.photos[card.photoShown];
            card.photos.splice(card.photos.indexOf(photo), 1);
            card.photoAt = card.photoShown = card.photos.indexOf(kept);
            count(card);
        });
    }

    function step(card, by) {
        learn(card).then(function() {
            if (card.photos.length > 1) show(card, beside(card, by), by);
        });
    }
    // The card an arrow is on, and which way it goes
    function arrow(target) {
        var pressed = target.closest ? target.closest(".card-photo-btn") : null, card = pressed && pressed.closest(CARDS);
        return card && card.photoNav ? { card: card, by: pressed.classList.contains("card-photo-prev") ? -1 : 1 } : null;
    }

    function rest(card) {
        if (card === resting) return;
        clearTimeout(timer);
        resting = card;
        if (!card || !setUp(card)) return;
        place(card);
        if (!card.photosKnown) timer = setTimeout(function() { learn(card); }, ASK_AFTER);
    }

    document.addEventListener("pointerover", function(e) {
        var on = arrow(e.target);
        if (on) ready(on.card, on.by);
        if (e.pointerType !== "mouse") return;
        rest(e.target.closest ? e.target.closest(CARDS) : null);
    }, { passive: true });
    document.addEventListener("focusin", function(e) {
        var card = e.target.closest ? e.target.closest(CARDS) : null;
        if (card && e.target.matches(":focus-visible")) rest(card);
    });
    document.addEventListener("click", function(e) {
        var on = arrow(e.target);
        if (on) step(on.card, on.by);
    });

    document.querySelectorAll(ALWAYS).forEach(function(card) {
        if (!setUp(card)) return;
        new ResizeObserver(function() { place(card); }).observe(card.querySelector(PHOTO));
        learn(card);
    });
}());
