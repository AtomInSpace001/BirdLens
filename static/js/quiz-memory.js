/* What a quiz remembers of each bird, in this browser, and which bird it asks
   about next: the ones missed come back sooner, the ones known come up less.
   Sound ID and Sight ID (learn/quiz.html) each keep their own. */
(function() {
    "use strict";

    // How well a bird is known, 0 to TOP: a miss is 0, and each right answer adds one.
    // Right the first time starts at 2, as they knew it already.
    var TOP = 5, KNOWN_ALREADY = 2;
    // How often each level is asked about, against the others
    var WEIGHTS = [6, 3, 1.5, .75, .4, .4], NEVER_ASKED = 3;
    // The likeliest birds of a place come up twice as often as others seen there
    var POOLS = { likely: 1, seen: .5, missed: 1 };
    // Below this level they're still learning it
    var LEARNT = 2;
    var FADES = 14 * 24 * 3600 * 1000;   // a bird they know drops a level for every two weeks unasked
    var KEPT = 300;   // birds remembered, the latest asked
    var APART = 3;    // birds asked about before one can come again

    // memory: {scientific name: [level, when last answered]}
    function level(entry, now) {
        if (!entry) return null;
        if (entry[0] < LEARNT) return entry[0];
        // Down to 1, not 0: forgetting isn't a miss
        return Math.max(entry[0] - Math.max(Math.floor((now - entry[1]) / FADES), 0), 1);
    }
    function after(entry, ok, now) {
        if (!ok) return [0, now];
        var was = level(entry, now);
        return [was === null ? KNOWN_ALREADY : Math.min(was + 1, TOP), now];
    }
    function isLearning(entry, now) {
        var at = level(entry, now);
        return at !== null && at < LEARNT;
    }
    function weight(bird, memory, now) {
        var entry = memory[bird.scientific_name], at = level(entry, now);
        if (at === null) return NEVER_ASKED * POOLS[bird.pool];
        return WEIGHTS[at] * (at < LEARNT ? 1 : POOLS[bird.pool]);
    }

    // The next question's bird. asked: this round's questions so far, each with its bird, and
    // ok (right or not) and back (it was a bird missed earlier in the round) once answered.
    // Answers {bird, back}.
    function pick(birds, memory, asked, now, random) {
        function waited(bird) {   // the questions asked since this bird's last
            for (var i = asked.length - 1; i >= 0; i--) if (asked[i].bird === bird) return asked.length - 1 - i;
            return Infinity;
        }
        // One missed this round comes back after three others, until they get it right. Not twice
        // running, so a round with many misses still has new birds in it.
        var last = asked[asked.length - 1];
        if (!last || !last.back) {
            for (var i = 0; i < asked.length - APART; i++) {
                if (asked[i].ok === false && waited(asked[i].bird) === asked.length - 1 - i) {
                    return { bird: asked[i].bird, back: true };
                }
            }
        }
        // Any other: by weight, those just asked about left out as far as there are birds for it
        var open = [];
        for (var apart = APART; !open.length && apart >= 0; apart--) {
            open = birds.filter(function(b) { return waited(b) >= apart; });
        }
        var weights = open.map(function(b) { return weight(b, memory, now); });
        var roll = random() * weights.reduce(function(sum, w) { return sum + w; }, 0);
        for (var j = 0; j < open.length - 1; j++) {
            roll -= weights[j];
            if (roll < 0) break;
        }
        return { bird: open[j], back: false };
    }

    // Which of a bird's photos or recordings to ask with: the easier half for a bird they're
    // learning, the harder half for one they know. ease: the share of people who named it
    // right, null until enough have tried; those are always in, or they'd never be rated.
    function clue(clues, level, random) {
        var rated = clues.filter(function(c) { return typeof c.ease === "number"; })
            .sort(function(a, b) { return b.ease - a.ease; });
        var half = Math.ceil(rated.length / 2), easy = level === null || level < LEARNT;
        var open = clues.filter(function(c) { return rated.indexOf(c) < 0; })
            .concat(easy ? rated.slice(0, half) : rated.slice(-half));
        return open[Math.floor(random() * open.length)];
    }

    // Whether this browser is answering a question for the first time: only that says how
    // hard it is. Remembers the last COUNTED, by the start of their keys.
    var COUNTED = 1000, SHORT = 10;
    function firstTime(storage, key, clueKey) {
        var short = clueKey.slice(0, SHORT), seen = [];
        try { seen = JSON.parse(storage.getItem(key)) || []; } catch (e) {}
        if (!Array.isArray(seen)) seen = [];
        if (seen.indexOf(short) >= 0) return false;
        try { storage.setItem(key, JSON.stringify(seen.concat(short).slice(-COUNTED))); } catch (e) { return false; }
        return true;
    }

    // storage: localStorage. key: this quiz's. oldKey: where the sound quiz kept the birds
    // missed ({name: when}) before it had levels; they carry over as missed.
    function Memory(storage, key, oldKey) {
        function read(k) {
            try {
                var kept = JSON.parse(storage.getItem(k));
                return kept && typeof kept === "object" && !Array.isArray(kept) ? kept : null;
            } catch (e) { return null; }   // storage refused, or an old or damaged value
        }
        // Only entries of the right shape count
        function sound(kept) {
            var ok = {};
            Object.keys(kept).forEach(function(name) {
                var e = kept[name];
                if (Array.isArray(e) && Number.isInteger(e[0]) && e[0] >= 0 && e[0] <= TOP && Number.isFinite(e[1])) ok[name] = e;
            });
            return ok;
        }
        function all() {
            var kept = read(key), old = !kept && oldKey ? read(oldKey) : null;
            if (kept) return sound(kept);
            Object.keys(old || {}).forEach(function(name) { old[name] = [0, old[name]]; });
            return sound(old || {});
        }
        return {
            all: all,
            answered: function(name, ok, now) {
                var birds = all(), kept = {};
                birds[name] = after(birds[name], ok, now);
                Object.keys(birds).sort(function(a, b) { return birds[b][1] - birds[a][1]; })
                    .slice(0, KEPT).forEach(function(n) { kept[n] = birds[n]; });
                try {
                    storage.setItem(key, JSON.stringify(kept));
                    if (oldKey) storage.removeItem(oldKey);
                } catch (e) { /* not remembered, then */ }
            },
            // The birds still being learned, those most in need first: the lowest
            // level, then the latest asked
            learning: function(most, now) {
                var birds = all();
                return Object.keys(birds).filter(function(n) { return isLearning(birds[n], now); })
                    .sort(function(a, b) { return level(birds[a], now) - level(birds[b], now) || birds[b][1] - birds[a][1]; })
                    .slice(0, most);
            }
        };
    }

    window.LeBirdQuiz = { Memory: Memory, pick: pick, clue: clue, firstTime: firstTime, weight: weight, after: after, level: level, isLearning: isLearning };
}());
