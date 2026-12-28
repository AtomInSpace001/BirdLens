/* A trip's recap. First LeBirdRecap, which the trip page and the folder sort
   share: each photo's code, the shoot a photo was taken at, and saving photos
   to the recap. Then, on a trip's page, the recap's map and taking photos off it.

   A photo's code is made from its name, size and date, so the same photo added
   again counts once, and LeBird never gets the name itself. */
(function() {
    "use strict";
    var AT_ONCE = 500;   // photos a request (users.views.RECAP_AT_ONCE)
    var KM_PER_MILE = 1.609344;

    // ── SHA-256, for when crypto.subtle isn't there (a page over plain http) ──
    var K = [
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
        0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
        0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
        0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
        0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
        0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
        0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2
    ];
    function ror(x, n) { return (x >>> n) | (x << (32 - n)); }
    function sha256Bytes(bytes) {
        var h = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
        var padded = new Uint8Array(((bytes.length + 9 + 63) >> 6) << 6), view = new DataView(padded.buffer);
        padded.set(bytes);
        padded[bytes.length] = 0x80;
        view.setUint32(padded.length - 8, Math.floor(bytes.length / 0x20000000));   // the length in bits, as 64 bits
        view.setUint32(padded.length - 4, (bytes.length * 8) >>> 0);
        var w = new Array(64);
        for (var at = 0; at < padded.length; at += 64) {
            var i;
            for (i = 0; i < 16; i++) w[i] = view.getUint32(at + i * 4);
            for (i = 16; i < 64; i++) {
                var s0 = ror(w[i - 15], 7) ^ ror(w[i - 15], 18) ^ (w[i - 15] >>> 3);
                var s1 = ror(w[i - 2], 17) ^ ror(w[i - 2], 19) ^ (w[i - 2] >>> 10);
                w[i] = (w[i - 16] + s0 + w[i - 7] + s1) | 0;
            }
            var a = h[0], b = h[1], c = h[2], d = h[3], e = h[4], f = h[5], g = h[6], k = h[7];
            for (i = 0; i < 64; i++) {
                var t1 = (k + (ror(e, 6) ^ ror(e, 11) ^ ror(e, 25)) + ((e & f) ^ (~e & g)) + K[i] + w[i]) | 0;
                var t2 = ((ror(a, 2) ^ ror(a, 13) ^ ror(a, 22)) + ((a & b) ^ (a & c) ^ (b & c))) | 0;
                k = g; g = f; f = e; e = (d + t1) | 0; d = c; c = b; b = a; a = (t1 + t2) | 0;
            }
            h = [h[0] + a, h[1] + b, h[2] + c, h[3] + d, h[4] + e, h[5] + f, h[6] + g, h[7] + k].map(function(x) { return x | 0; });
        }
        var out = new DataView(new ArrayBuffer(32));
        h.forEach(function(x, n) { out.setUint32(n * 4, x >>> 0); });
        return out.buffer;
    }
    function hex(buffer) {
        return Array.prototype.map.call(new Uint8Array(buffer), function(b) { return (b < 16 ? "0" : "") + b.toString(16); }).join("");
    }
    function sha256(text) {
        var bytes = new TextEncoder().encode(text);
        var subtle = window.crypto && window.crypto.subtle;   // only over https, and on this computer
        return subtle ? subtle.digest("SHA-256", bytes).then(hex) : Promise.resolve(hex(sha256Bytes(bytes)));
    }
    // A photo's code: its name, size in bytes and day taken ("" when it doesn't say)
    function code(name, size, day) { return sha256(name + "\n" + size + "\n" + (day || "")); }

    // ── Which shoot ──────────────────────────────────────────────────────────

    // "2026-12-19" moved by some days
    function shift(day, by) {
        return new Date(Date.parse(day + "T00:00:00Z") + by * 24 * 60 * 60 * 1000).toISOString().slice(0, 10);
    }

    // Kilometres between two places, near enough over a trip's few miles
    function km(lat1, lon1, lat2, lon2) {
        var rad = Math.PI / 180, x = (lon2 - lon1) * rad * Math.cos((lat1 + lat2) / 2 * rad), y = (lat2 - lat1) * rad;
        return Math.sqrt(x * x + y * y) * 6371;
    }

    // The shoot a photo was taken at (its id), or null for elsewhere on the trip.
    // photo: {day: "" when it doesn't say, lat and lon: null when it doesn't say}.
    // shoots: [{id, first, last, at: [lat, lon], miles}]. With a place: the shoot
    // that day whose circle holds it, the nearest if several, else the nearest
    // within twice its radius (any day's, for a photo from a day without one).
    // Without: the shoot on its day, the first if several.
    function shootFor(photo, shoots) {
        var that = photo.day ? shoots.filter(function(s) { return photo.day >= s.first && photo.day <= s.last; }) : [];
        if (photo.lat === null || photo.lat === undefined) {
            if (that.length) return that[0].id;
            return shoots.length === 1 ? shoots[0].id : null;   // a trip to one place
        }
        var near = (that.length ? that : shoots).map(function(s) {
            return { id: s.id, km: km(photo.lat, photo.lon, s.at[0], s.at[1]), reach: s.miles * KM_PER_MILE };
        }).sort(function(a, b) { return a.km - b.km; });
        var inside = near.filter(function(n) { return n.km <= n.reach; })[0] ||
                     near.filter(function(n) { return n.km <= 2 * n.reach; })[0];
        return inside ? inside.id : null;
    }

    // ── Saving ───────────────────────────────────────────────────────────────

    // Saves photos ([{code, sci, day, shoot, lat, lon}]) to a trip's recap, 500
    // at a time, marking the birds in photographed (scientific names) as
    // photographed too. Resolves with the totals and the last answer's html;
    // rejects with the server's reason, or with .offline when there's no signal.
    function save(url, photos, photographed, csrf, onProgress) {
        var totals = { added: 0, changed: 0, same: 0, over: 0, skipped: 0, newly_found: 0, newly_photographed: 0,
                       found_on: {}, photographed: [], html: "" };
        var start = 0;
        function next() {
            if (start >= photos.length) return Promise.resolve(totals);
            var part = photos.slice(start, start + AT_ONCE);
            return fetch(url, {
                method: "POST", credentials: "same-origin", body: JSON.stringify({ photos: part, photographed: photographed }),
                headers: { "Content-Type": "application/json", "Accept": "application/json", "X-CSRFToken": csrf }
            }).catch(function() {
                var offline = new Error("No signal, so nothing more was saved. Try again when it's back.");
                offline.offline = true;
                throw offline;
            }).then(function(r) {
                return r.json().catch(function() { return {}; }).then(function(data) {
                    if (!r.ok) throw new Error(data.error || "LeBird couldn't save the photos. Try again.");
                    ["added", "changed", "same", "over", "skipped", "newly_found", "newly_photographed"].forEach(function(k) { totals[k] += data[k] || 0; });
                    Object.keys(data.found_on || {}).forEach(function(sci) {
                        var day = data.found_on[sci];
                        if (!totals.found_on[sci] || day < totals.found_on[sci]) totals.found_on[sci] = day;
                    });
                    (data.photographed || []).forEach(function(sci) { if (totals.photographed.indexOf(sci) < 0) totals.photographed.push(sci); });
                    totals.html = data.html;
                    start += part.length;
                    if (onProgress) onProgress(start, photos.length);
                    return next();
                });
            });
        }
        return next();
    }

    // What a save did, in words
    function saidOfSave(t) {
        function n(count, one, many) { return count.toLocaleString() + " " + (count === 1 ? one : many); }
        var lines = [];
        if (t.added) lines.push("Added " + n(t.added, "photo", "photos") + " to your recap.");
        if (t.changed) lines.push(n(t.changed, "photo was", "photos were") + " already in it, now with the bird you picked.");
        if (t.same) lines.push(n(t.same, "photo was", "photos were") + " already in it.");
        if (t.over) lines.push("A recap holds 5,000 photos, so " + n(t.over, "photo wasn't", "photos weren't") + " added.");
        if (t.newly_found) lines.push(n(t.newly_found, "bird is", "birds are") + " new on your found list.");
        if (t.newly_photographed) lines.push(n(t.newly_photographed, "bird is", "birds are") + " new on your photographed list.");
        return lines.join(" ");
    }

    window.LeBirdRecap = { sha256: sha256, sha256Bytes: sha256Bytes, hex: hex, code: code, km: km, shift: shift, shootFor: shootFor,
                           save: save, saidOfSave: saidOfSave, AT_ONCE: AT_ONCE };

    // ── On a trip's page: the map, and taking photos off ─────────────────────

    var body = document.getElementById("recap-photos");
    if (!body || !window.LeBirdTrip) return;
    var TRIP = window.LeBirdTrip, el = LeBird.el;
    var status = document.getElementById("recap-status");
    var heading = document.getElementById("trip-recap-h");
    var map = null;
    var SHOOT_INK = "#3d5a99", SPOT_FILL = "#e3a13b";   // dusk blue circles, golden spots, on the light basemap

    function drawMap() {
        if (map) { map.remove(); map = null; }
        var box = document.getElementById("recap-map"), data = document.getElementById("recap-map-data");
        if (!box || !data) return;
        if (!window.L) { box.hidden = true; return; }
        var d = JSON.parse(data.textContent);
        map = L.map(box, { scrollWheelZoom: false, zoomSnap: 0.25 });
        map.on("focus", function() { map.scrollWheelZoom.enable(); });
        map.on("blur", function() { map.scrollWheelZoom.disable(); });
        L.tileLayer("https://tiles.stadiamaps.com/tiles/alidade_smooth/{z}/{x}/{y}{r}.png", {
            attribution: LeBirdMap.ATTRIBUTION, maxZoom: 18, referrerPolicy: "strict-origin-when-cross-origin"
        }).addTo(map);
        var bounds = L.latLngBounds([]);
        map.createPane("recap-spots").style.zIndex = 650;   // over the shoots' pins, which often sit on them
        d.shoots.forEach(function(s) {
            var metres = s.miles * KM_PER_MILE * 1000;
            L.circle([s.lat, s.lon], {
                radius: metres, color: SHOOT_INK, weight: 2, fillColor: SHOOT_INK, fillOpacity: 0.08, interactive: false
            }).addTo(map);
            bounds.extend(L.latLng(s.lat, s.lon).toBounds(metres * 2));   // a circle measures itself only once the map has a view
            var words = s.name + ": " + s.birds + (s.birds === 1 ? " bird" : " birds") + " photographed";
            var pin = el("span", "", String(s.birds));
            pin.setAttribute("aria-hidden", "true");
            // On the circle's top edge, leaving its middle to the spots
            L.marker([s.lat + metres / 111320, s.lon], {
                icon: L.divIcon({ className: "recap-pin", html: pin, iconSize: [36, 36] }), title: words, alt: words, keyboard: false
            }).bindTooltip(el("span", "", words)).addTo(map);
        });
        d.spots.forEach(function(p) {
            L.circleMarker([p.lat, p.lon], { radius: 6, color: "#ffffff", weight: 1.5, fillColor: SPOT_FILL, fillOpacity: 1, pane: "recap-spots" })
                .bindPopup(el("span", "", p.common + (p.day ? ", " + p.day : ""))).addTo(map);
            bounds.extend([p.lat, p.lon]);
        });
        map.fitBounds(bounds, { padding: [28, 28], maxZoom: 13 });   // room for the badges on the circles' tops
    }

    // The recap's new HTML, after photos are added or taken off
    function replace(html) {
        body.innerHTML = html;
        drawMap();
        TRIP.show();
        TRIP.refreshCopy();
    }
    window.LeBirdRecap.replace = replace;

    body.addEventListener("submit", function(e) {
        var form = e.target.closest(".recap-remove");
        if (!form) return;
        e.preventDefault();
        var button = form.querySelector("button[type=submit]");
        if (button.getAttribute("aria-disabled") === "true") return;
        button.setAttribute("aria-disabled", "true");
        LeBird.busy(button, true);
        status.textContent = "";
        fetch(form.action, {
            method: "POST", body: new FormData(form), credentials: "same-origin",
            headers: { "Accept": "application/json", "X-CSRFToken": LeBirdMarks.csrf() }
        }).then(LeBird.json).then(function(d) {
            replace(d.html);
            status.textContent = d.removed ? "Took " + d.removed.toLocaleString() + (d.removed === 1 ? " photo" : " photos") + " off the recap." : "";
            heading.focus({ preventScroll: true });
        }).catch(function() {
            button.removeAttribute("aria-disabled");
            LeBird.busy(button, false);
            status.textContent = "No signal, so nothing was taken off. Try again when it's back.";
        });
    });

    drawMap();
}());
