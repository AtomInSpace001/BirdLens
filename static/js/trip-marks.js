/* Birds marked as found on a trip's page, perhaps without a signal: they wait in
   this browser until LeBird has them. The trip's page (js/trip.js) adds to them
   and sends them; any other page opened first with a signal sends them too
   (base.html loads this when some are waiting). */
(function() {
    "use strict";

    // A list that outlives the page. post(mark) answers "sent", "later" (no signal,
    // or LeBird is busy), "sign in", or "refused" (never going to work)
    function Marks(storage, key, post) {
        var list = [], sending = null;
        try { list = JSON.parse(storage.getItem(key)) || []; } catch (e) { /* none, or storage blocked */ }
        function save() {
            try { list.length ? storage.setItem(key, JSON.stringify(list)) : storage.removeItem(key); } catch (e) { /* this page only */ }
        }
        function next() {
            if (!list.length) return Promise.resolve("sent");
            var mark = list[0];
            return post(mark).then(function(how) {
                if (how === "later" || how === "sign in") return how;
                list = list.filter(function(m) { return m !== mark; });   // pressed again meanwhile? That one is still to go
                save();
                return next();
            });
        }
        return {
            waiting: function() { return list.slice(); },
            add: function(mark) {
                // Only a bird's latest mark counts. One already on its way stays first
                list = list.filter(function(m) { return m.sci !== mark.sci || (sending && m === list[0]); }).concat([mark]);
                save();
            },
            send: function() {
                if (!sending) sending = next().then(function(how) { sending = null; return how; });
                return sending;
            }
        };
    }

    function csrf() {
        // The cookie is always the current one; a kept page's own may not be
        var cookie = /(?:^|; )csrftoken=([^;]+)/.exec(document.cookie);
        var meta = document.querySelector('meta[name="csrf-token"]');
        return cookie ? decodeURIComponent(cookie[1]) : meta ? meta.content : "";
    }

    // One person's marks. heard is called when LeBird answers, whatever it says
    function waiting(user, markUrl, heard) {
        var storage = null;
        try { storage = window.localStorage; } catch (e) { /* blocked: marks last as long as the page */ }
        return Marks(storage, "lebird_trip_marks_" + user, function(mark) {
            var data = new FormData();
            data.append("action", mark.action);
            data.append("common_name", mark.common);
            data.append("found_on", mark.day);
            return fetch(markUrl.replace("SCI", encodeURIComponent(mark.sci)), {
                method: "POST", body: data, credentials: "same-origin",
                headers: { "Accept": "application/json", "X-CSRFToken": csrf() },
                signal: window.AbortSignal && AbortSignal.timeout ? AbortSignal.timeout(20000) : undefined   // too weak a signal
            }).then(function(r) {
                if (heard) heard();
                if (r.ok) return "sent";
                if (r.status === 401 || r.status === 403) return "sign in";
                return r.status >= 500 || r.status === 429 ? "later" : "refused";
            }, function() { return "later"; });
        });
    }

    window.LeBirdMarks = { list: Marks, waiting: waiting, csrf: csrf };
}());
