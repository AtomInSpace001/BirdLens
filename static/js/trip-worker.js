/* LeBird's service worker for trips: it shows the copy of a trip this browser
   kept (js/trip.js keeps it) when there's no signal, or only a weak one.

   It looks after pages under accounts/trips/ and what they load, and nothing
   else. With a signal, everything comes from LeBird as usual. */
"use strict";
var KEPT = "lebird-trips";
var PATIENCE = 4000;        // how long a weak signal gets before the kept copy is shown
var PLAN_PATIENCE = 20000;  // a plan takes LeBird several seconds to work out, however good the signal
var GIVEN_UP = 30 * 1000;   // and after that, how long to show kept copies straight away
var weakUntil = 0;

self.addEventListener("install", function() { self.skipWaiting(); });
self.addEventListener("activate", function(e) { e.waitUntil(self.clients.claim()); });
// The page got something through to LeBird, or the person asked to try again
self.addEventListener("message", function(e) { if (e.data === "signal") weakUntil = 0; });

self.addEventListener("fetch", function(e) {
    // After a form is sent, the page it leads to must be the new one
    if (e.request.method !== "GET") weakUntil = 0;
    else if (/^http/.test(e.request.url)) e.respondWith(answer(e.request));
});

function kept(request) {
    return caches.open(KEPT).then(function(cache) {
        // The address is enough to go by: what else a request varies by is the same person's
        return cache.match(request, { ignoreVary: true });
    }).catch(function() { return undefined; });
}

function answer(request) {
    return kept(request).then(function(copy) {
        if (!copy) return fetch(request);
        var url = new URL(request.url), isPlan = /\/plan\/$/.test(url.pathname);
        // Bird photos and other sites' files never change at the same address
        if (url.origin !== self.location.origin) return copy;
        if (Date.now() < weakUntil) return copy;
        return new Promise(function(resolve) {
            var timer = setTimeout(function() {
                if (!isPlan) weakUntil = Date.now() + GIVEN_UP;
                resolve(copy);
            }, isPlan ? PLAN_PATIENCE : PATIENCE);
            fetch(request).then(function(fresh) {
                clearTimeout(timer);
                resolve(fresh.status >= 500 || fresh.status === 429 ? copy : fresh);
            }, function() {
                clearTimeout(timer);
                resolve(copy);
            });
        });
    });
}
