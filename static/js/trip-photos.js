/* A trip's photos: LeBird finds the bird in each one, the same way Photo ID
   does, and lists the birds so the person can check them and mark them found.

   Each photo is sent as two small copies, used once and not kept. Photos taken
   outside the trip's days are left out: the camera's date says which those are. */
(function() {
    "use strict";
    var MOST = 40;   // photos at a time
    var DAY = 24 * 60 * 60 * 1000;

    // "2026-12-19" moved by some days
    function shift(day, by) {
        return new Date(Date.parse(day + "T00:00:00Z") + by * DAY).toISOString().slice(0, 10);
    }
    // Taken on the trip, give or take a day for a camera set to another time
    // zone. A photo that doesn't say when counts: the person chose it.
    function onTrip(day, first, last) {
        return !day || (day >= shift(first, -1) && day <= shift(last, 1));
    }
    // The day to mark the bird found: the photo's, kept within the trip
    function within(day, first, last) {
        return day < first ? first : day > last ? last : day;
    }
    // Where a photo without a place was taken: the shoot on its day, or the first
    function shootOn(day, shoots) {
        return shoots.filter(function(s) { return day >= s.first && day <= s.last; })[0] || shoots[0];
    }
    // What the photos show, as one row for each bird, the surest first.
    // photos: [{day, thumb, sure, guesses: [{sci, common, score}]}]
    function rows(photos) {
        var bySci = {};
        photos.forEach(function(p) {
            var top = p.guesses[0], row = bySci[top.sci];
            if (!row) row = bySci[top.sci] = { sci: top.sci, common: top.common, sure: false, score: 0, photos: 0, day: p.day, guesses: p.guesses };
            row.photos++;
            row.sure = row.sure || p.sure;
            if (p.day < row.day) row.day = p.day;          // the first of its photos
            if (top.score > row.score) { row.score = top.score; row.thumb = p.thumb; row.guesses = p.guesses; }
        });
        return Object.keys(bySci).map(function(sci) { return bySci[sci]; }).sort(function(a, b) {
            return (b.sure - a.sure) || (b.score - a.score);
        });
    }
    window.LeBirdTripPhotos = { onTrip: onTrip, within: within, shootOn: shootOn, rows: rows, shift: shift };

    var input = document.getElementById("trip-photos-input");
    if (!input) return;
    var PID = BirdLensPhotoId, TRIP = LeBirdTrip, CFG = TRIP.config, el = LeBird.el;
    var status = document.getElementById("trip-photos-status");
    var answers = document.getElementById("trip-photos-answers");
    var pick = input.closest("label");

    function say() { status.replaceChildren.apply(status, arguments); }
    function count(n, word) { return n + " " + word + (n === 1 ? "" : "s"); }

    function post(url, body, type) {
        return fetch(url, { method: "POST", body: body, credentials: "same-origin",
                            headers: { "Content-Type": type, "Accept": "application/json", "X-CSRFToken": LeBirdMarks.csrf() } }).then(function(r) {
            return r.json().catch(function() { return {}; }).then(function(data) {
                if (r.ok) return data;
                var problem = new Error(data.error || "LeBird couldn't read these photos. Try again.");
                problem.stop = true;   // the next photo would meet the same
                throw problem;
            });
        });
    }

    // One photo's answer: {day, thumb, sure, guesses}, or {skip: "why"}
    async function look(file) {
        var exif = {}, bitmap;
        try { exif = PID.readExif(await file.slice(0, 256 * 1024).arrayBuffer()) || {}; } catch (e) { /* no date in it */ }
        if (!onTrip(exif.date, CFG.first, CFG.last)) return { skip: "day" };
        try { bitmap = await createImageBitmap(file, { imageOrientation: "from-image" }); } catch (e) { return { skip: "unreadable" }; }
        try {
            var w = bitmap.width, h = bitmap.height;
            var copy = PID.finderCopy(bitmap, w, h);
            var found = await post(CFG.findUrl + PID.sizeQuery(copy), PID.rawPixels(copy), PID.RAW_TYPE);
            var bird = PID.pickBird((found.birds || []).map(function(b) { return { score: b.score, box: PID.photoBox(b.box, w, h) }; }));
            var square = PID.frameSquare(bitmap, bird ? bird.box : null, w, h);
            var day = within(exif.date || TRIP.dayFound(), CFG.first, CFG.last);
            var here = exif.lat !== null && exif.lat !== undefined ? PID.roundPlace(exif.lat, exif.lon) : shootOn(day, CFG.shoots);
            var q = { date: day, lat: here.lat, lon: here.lon, refs: 0 };
            if (bird) q.box = Math.min(bird.score, 1);
            var said = await post(CFG.identifyUrl + "?" + new URLSearchParams(q), PID.rawPixels(square), PID.RAW_TYPE);
            if (said.verdict === "none") return { skip: "bird" };
            return { day: day, thumb: square.toDataURL("image/jpeg", 0.85), sure: said.verdict === "sure", guesses: said.guesses };
        } finally { bitmap.close(); }
    }

    input.addEventListener("change", async function() {
        var files = Array.from(input.files);
        input.value = "";
        if (!files.length) return;
        var over = files.length - MOST, seen = [], skipped = { day: 0, unreadable: 0, bird: 0 }, problem = null;
        files = files.slice(0, MOST);
        pick.classList.add("is-busy");
        LeBird.busy(pick, true);
        input.disabled = true;
        answers.replaceChildren();
        for (var i = 0; i < files.length && !problem; i++) {
            say("Looking at photo " + (i + 1) + " of " + files.length + "…");
            try {
                var answer = await look(files[i]);
                if (answer.skip) skipped[answer.skip]++; else seen.push(answer);
            } catch (e) {
                problem = e.stop ? e.message : "The connection dropped. Try the rest again when you have a signal.";
            }
        }
        input.disabled = false;
        pick.classList.remove("is-busy");
        LeBird.busy(pick, false);
        var notes = [];
        if (problem) notes.push(problem);
        if (skipped.day) notes.push(count(skipped.day, "photo") + " not taken on these days left out.");
        if (skipped.bird) notes.push("No bird found in " + count(skipped.bird, "photo") + ".");
        if (skipped.unreadable) notes.push(count(skipped.unreadable, "photo") + " couldn't be opened here: try a JPEG.");
        if (over > 0) notes.push("These are the first " + MOST + ". Choose the other " + over + " next.");
        say(notes.join(" "));
        if (seen.length) ask(rows(seen));
        else if (!notes.length) say("No birds found in these photos.");
    });

    // The birds found, to check: a tick for each, and its name as a menu, for when LeBird's first guess is wrong
    function ask(birds) {
        var list = el("ul", "trip-checks"), go = el("button", "btn btn-primary"), items;
        go.type = "button";
        items = birds.map(function(bird, i) {
            var item = el("li", "trip-check"), tick = el("input"), photo = el("img"), words = el("div");
            var label = el("label"), menu = el("select");
            function named(common) { tick.setAttribute("aria-label", "Mark " + common + " as found"); }
            tick.type = "checkbox";
            tick.id = "trip-check-" + i;
            tick.checked = bird.sure;
            label.htmlFor = tick.id;
            photo.src = bird.thumb;
            photo.alt = "";
            named(bird.common);
            bird.guesses.forEach(function(g) {
                var option = el("option", "", g.common);
                option.value = g.sci;
                menu.append(option);
            });
            menu.setAttribute("aria-label", "Which bird this is");
            menu.addEventListener("change", function() {
                named(bird.guesses[menu.selectedIndex].common);
                tick.checked = true;   // they've just said what it is
                total();
            });
            tick.addEventListener("change", total);
            label.append(photo);   // a tap on the photo ticks it too
            words.append(menu, el("p", "muted small", (bird.sure ? "" : "Not sure. ") + count(bird.photos, "photo") + ", " + LeBird.MONTHS[bird.day.slice(5, 7) - 1] + " " + Number(bird.day.slice(8))));
            item.append(tick, label, words);
            list.append(item);
            return { tick: tick, menu: menu, bird: bird };
        });
        function chosen() {
            return items.filter(function(i) { return i.tick.checked; }).map(function(i) {
                var g = i.bird.guesses[i.menu.selectedIndex];
                return { sci: g.sci, common: g.common, found_on: i.bird.day };
            });
        }
        function total() {
            var n = chosen().length;
            go.disabled = !n;
            go.textContent = n ? "Mark " + count(n, "bird") + " as found" : "Tick the birds that are right";
        }
        go.addEventListener("click", function() {
            var birds = chosen();
            go.disabled = true;
            post(CFG.foundUrl, JSON.stringify({ birds: birds }), "application/json").then(function(d) {
                birds.forEach(function(b) {
                    var day = d.found_on[b.sci];
                    if (day >= CFG.first && day <= CFG.last) TRIP.found[b.sci] = { common: b.common, day: day };
                });
                TRIP.show();
                TRIP.keepFound();
                answers.replaceChildren();
                say((d.added || d.earlier ? "Marked " + count(d.added + d.earlier, "bird") + " as found. " : "") +
                    (d.kept ? "You'd already found " + count(d.kept, "bird") + ", which keep" + (d.kept === 1 ? "s its" : " their") + " first day." : ""));
            }).catch(function(e) {
                total();
                say(e.stop ? e.message : "No signal, so nothing was saved. Try again when it's back.");
            });
        });
        total();
        answers.replaceChildren(el("p", "trip-checks-ask", "Are these right? Untick any that aren't, or pick another bird."), list, go);
        LeBirdFx.appear(answers);
    }
}());
