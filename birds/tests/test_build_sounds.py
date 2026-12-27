"""scripts/build_sounds.py's parts that need neither BirdNET nor PyAV: the candidates it takes from
iNaturalist and xeno-canto, how it scores and picks recordings, where it cuts a clip, and how it
draws a spectrogram."""
import importlib.util
import tempfile
from pathlib import Path

import numpy as np
from django.test import SimpleTestCase

from birds.directory import all_birds

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "build_sounds.py"
spec = importlib.util.spec_from_file_location("build_sounds", SCRIPT)
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)

LABEL = "Turdus migratorius_American Robin"


def obs(id, licence="cc-by-nc", url="https://static.inaturalist.org/sounds/1.m4a", **more):
    return {"id": id, "uri": f"https://www.inaturalist.org/observations/{id}", "place_guess": "Duvall, WA",
            "user": {"login": "someone", "name": "A Recordist"},
            "sounds": [{"file_url": url, "license_code": licence}], **more}


def window(start, target=0.0, other=0.0, noise=0.0):
    return {"start": start, "target": target, "other": other, "noise": noise}


def candidate(score, recordist, confirmed=True):
    return {"score": score, "recordist": recordist, "confirmed": confirmed}


class CandidateTests(SimpleTestCase):
    def test_every_bird_on_the_us_list(self):
        birds = build.us_birds()
        self.assertEqual({b["sci"] for b in birds}, {b.scientific_name for b in all_birds()})
        self.assertIn({"sci": "Turdus migratorius", "common": "American Robin", "family": "Turdidae"}, birds)

    def test_an_inaturalist_sound_keeps_its_credit_and_licence(self):
        [c] = build.from_inaturalist([obs(5)])
        self.assertEqual(c["key"], "inat-5")
        self.assertEqual((c["recordist"], c["place"], c["catalogue"]), ("A Recordist", "Duvall, WA", "iNaturalist 5"))
        self.assertEqual((c["licence"], c["licence_url"]),
                         ("CC BY-NC 4.0", "https://creativecommons.org/licenses/by-nc/4.0/"))
        self.assertEqual(build.inat_licence("cc0"), ("CC0", "https://creativecommons.org/publicdomain/zero/1.0/"))

    def test_sounds_without_a_cc_licence_or_a_file_are_passed_over(self):
        self.assertEqual(build.from_inaturalist([obs(1, licence=None), obs(2, url=None), obs(3, sounds=[])]), [])

    def test_a_xeno_canto_recording_says_song_or_call(self):
        [c] = build.from_xeno_canto([{"id": "9", "file": "https://xeno-canto.org/9/download", "rec": "B. Birder",
                                      "loc": "Cape May", "cnt": "United States", "type": "song",
                                      "lic": "//creativecommons.org/licenses/by-nc-sa/4.0/"}])
        self.assertEqual((c["key"], c["label"], c["catalogue"], c["place"]),
                         ("xc-9", "Song", "XC9", "Cape May, United States"))
        self.assertEqual(c["licence"], "CC BY-NC-SA 4.0")

    def test_no_derivatives_licences_are_kept_whole(self):
        self.assertTrue(build.no_changes("CC BY-NC-ND 4.0"))
        self.assertTrue(build.no_changes("CC BY-ND 4.0"))
        self.assertFalse(build.no_changes("CC BY-NC-SA 4.0"))
        self.assertFalse(build.no_changes("CC0"))


class ScoringTests(SimpleTestCase):
    def test_birdnets_windows_split_this_bird_others_and_noise(self):
        [first, second] = build.segments([(0.0, LABEL, 0.9), (0.0, "Melospiza melodia_Song Sparrow", 0.4),
                                          (3.0, "Engine_Engine", 0.6), (3.0, LABEL, 0.2)], LABEL)
        self.assertEqual((first["target"], first["other"], first["noise"]), (0.9, 0.4, 0.0))
        self.assertEqual((second["target"], second["noise"]), (0.2, 0.6))

    def test_a_clear_recording_beats_a_noisy_one_birdnet_is_as_sure_of(self):
        windows = [window(s, target=0.9) for s in (0, 3, 6, 9)]
        clear, confirmed = build.score(windows, 12, clarity=50)
        noisy, _ = build.score(windows, 12, clarity=22)
        self.assertTrue(confirmed)
        self.assertGreater(clear, 2 * noisy)

    def test_louder_other_birds_and_engines_count_against_it(self):
        alone, _ = build.score([window(s, target=0.9) for s in (0, 3, 6, 9)], 12, clarity=45)
        crowded, _ = build.score([window(s, target=0.6, other=0.9) for s in (0, 3, 6, 9)], 12, clarity=45)
        noisy, _ = build.score([window(s, target=0.9, noise=0.8) for s in (0, 3, 6, 9)], 12, clarity=45)
        self.assertLess(crowded, alone)
        self.assertLess(noisy, alone)

    def test_a_few_seconds_counts_for_less(self):
        short, _ = build.score([window(0, target=0.9)], 2, clarity=45)
        longer, _ = build.score([window(s, target=0.9) for s in (0, 3, 6)], 9, clarity=45)
        self.assertLess(short, longer)

    def test_unheard_by_birdnet_it_is_unconfirmed_and_judged_on_its_background(self):
        value, confirmed = build.score([window(0, target=0.2)], 10, clarity=50)
        self.assertFalse(confirmed)
        self.assertGreater(value, 0)
        self.assertEqual(build.score([], 10, clarity=50)[1], False)

    def test_three_confirmed_first_from_different_recordists(self):
        picked = build.pick([candidate(0.9, "A"), candidate(0.8, "A"), candidate(0.7, "B"),
                             candidate(0.95, "C", confirmed=False), candidate(0.6, "D")])
        self.assertEqual([(c["score"], c["recordist"]) for c in picked], [(0.9, "A"), (0.7, "B"), (0.6, "D")])

    def test_a_bird_birdnet_knows_keeps_only_recordings_it_was_heard_in(self):
        scored = [candidate(0.9, "A", confirmed=False), candidate(0.4, "B"), candidate(0.8, "C", confirmed=False)]
        self.assertEqual([c["recordist"] for c in build.pick(scored, heard=True)], ["B"])
        self.assertEqual(build.pick([candidate(0.9, "A", confirmed=False)], heard=True), [])
        # One BirdNET doesn't know can't be checked, so the clearest still count
        self.assertEqual([c["recordist"] for c in build.pick(scored)], ["B", "A", "C"])

    def test_recheck_takes_birds_with_unheard_recordings_or_none(self):
        heard, unheard = candidate(0.5, "A"), candidate(0.5, "B", confirmed=False)
        self.assertTrue(build.needs_recheck([heard, unheard], known=True))
        self.assertFalse(build.needs_recheck([heard, unheard], known=False))
        self.assertFalse(build.needs_recheck([heard], known=True))
        self.assertTrue(build.needs_recheck([], known=False))
        self.assertTrue(build.needs_recheck(None, known=True))
        self.assertFalse(build.needs_recheck([], known=True, rechecked=True))   # an earlier recheck found none

    def test_poor_ones_are_left_out_unless_nothing_is_better(self):
        self.assertEqual(len(build.pick([candidate(0.6, "A"), candidate(0.1, "B")])), 1)
        self.assertEqual([c["score"] for c in build.pick([candidate(0.1, "A"), candidate(0.05, "B")])], [0.1])
        self.assertEqual(build.pick([candidate(0, "A")]), [])

    def test_the_clip_starts_where_the_bird_is_clearest(self):
        windows = [window(s, target=0.9 if 30 <= s < 50 else 0.1) for s in range(0, 90, 3)]
        start = build.clearest_window(windows, 90)
        self.assertTrue(28 <= start <= 31, start)
        self.assertEqual(build.clearest_window(windows, 15), 0.0)   # shorter than a clip: from the start

    def test_lengths_read_as_minutes_and_seconds(self):
        self.assertEqual((build.length_text(9.6), build.length_text(84)), ("0:10", "1:24"))


class BudgetTests(SimpleTestCase):
    """Downloads stay well inside iNaturalist's limits on media (5 GB an hour, 24 GB a day)."""

    def setUp(self):
        self.now, self.slept = 0.0, []
        self.fetcher = build.Fetcher(clock=lambda: self.now, sleep=self.sleep)

    def sleep(self, seconds):
        self.slept.append(round(seconds))
        self.now += seconds

    def test_an_hours_share_then_a_wait(self):
        gb = 1 << 30
        self.fetcher.within_budget(gb)
        self.fetcher.counted(gb)
        self.now = 600
        self.fetcher.within_budget(gb)   # 2 GB in the hour: still room
        self.fetcher.counted(gb)
        self.assertEqual(self.slept, [])
        self.now = 1200
        self.fetcher.within_budget(gb)   # a third would pass 2 GB: wait until the first is an hour old
        self.assertEqual(self.slept, [2401])
        self.assertLessEqual(build.HOURLY_BYTES, 5 << 30)

    def test_a_run_stops_at_its_share(self):
        self.fetcher.total = build.RUN_BYTES - 10
        with self.assertRaises(build.OutOfBudget):
            self.fetcher.within_budget(build.MAX_DOWNLOAD)
        self.assertLess(build.RUN_BYTES, 24 << 30)


def row(hz):
    """The image row a pitch is drawn on, counting down from the top."""
    return int(round((1 - hz / build.SPEC_TOP_HZ) * (build.SPEC_ROWS - 1)))


class SpectrogramTests(SimpleTestCase):
    def test_a_whistle_shows_as_a_dark_line_at_its_pitch(self):   # black on light, as printed
        rate = 44100
        t = np.arange(rate * 2) / rate
        # Whistled for a third of each half second, as a song comes and goes (one held all through
        # would count as hum)
        on = (t % 0.5) < 0.17
        audio = 0.5 * np.sin(2 * np.pi * 4000 * t) * on + 0.001 * np.random.default_rng(1).standard_normal(len(t))
        image = build.spectrogram_image(audio.astype(np.float32), rate)
        self.assertEqual(image.size, (2 * build.SPEC_PX_PER_S, build.SPEC_ROWS))   # seconds across, at a set scale
        column = np.asarray(image.convert("L"))[:, 8]   # during the first whistle
        darkest = int(column.argmin())   # rows count down from the top
        self.assertLess(abs(darkest - row(4000)), 3)
        self.assertGreater(np.median(column), 200)   # the rest stays light

    def test_a_tone_all_the_way_through_is_hum_and_turned_down(self):
        rate = 44100
        t = np.arange(rate * 2) / rate
        whistles = 0.3 * np.sin(2 * np.pi * 3000 * t) * ((t % 0.5) < 0.17)
        hum = 0.3 * np.sin(2 * np.pi * 6000 * t)
        image = np.asarray(build.spectrogram_image((whistles + hum).astype(np.float32), rate).convert("L"))
        self.assertLess(image[row(3000), 8], image[row(6000), 8] - 60)

    def test_gaps_an_encoder_left_fill_with_the_background_around_them(self):
        db = np.full((50, 40), -60.0)          # a steady background
        db[:, 20] = 0.0                        # a loud note at one pitch
        db[10:20, 5:15] = -180.0               # dropped by the encoder: no sound at all
        filled = build.with_background(db, np.ones(40, bool))
        # As the background around it, which is lifted 3 dB by adding it to itself
        self.assertLess(abs(filled[15, 10] - filled[30, 10]), 3.1)
        self.assertGreater(filled[0, 20], -1)                      # the note itself unchanged

    def test_a_file_goes_only_when_no_bird_still_names_it(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            for name in ("shared.m4a", "dropped.m4a", "old.webp"):
                (out / name).write_bytes(b"x")
            manifest = {"birds": {"Split one": [{"file": "shared.m4a", "spectrogram": "new.webp"}]}}
            build.remove_unnamed(out, manifest, ["shared.m4a", "dropped.m4a", "old.webp"])
            self.assertEqual(sorted(p.name for p in out.iterdir()), ["shared.m4a"])

    def test_drawings_get_a_new_name_with_each_style(self):
        self.assertEqual(build.spectrogram_name("inat-1"), f"inat-1-s{build.SPEC_VERSION}.webp")
        self.assertEqual(build.spectrogram_name("inat-1", clean=True), f"inat-1-s{build.SPEC_VERSION}c.webp")

    def test_cleaning_up_takes_the_hiss_away_and_keeps_the_whistle(self):
        rate = 44100
        t = np.arange(rate * 2) / rate
        whistle = 0.5 * np.sin(2 * np.pi * 4000 * t) * ((t % 0.5) < 0.17)
        hiss = 0.3 * np.random.default_rng(2).standard_normal(len(t))
        made, clean, _ = build.drawings((whistle + hiss).astype(np.float32), rate)
        made, clean = np.asarray(made.convert("L")), np.asarray(clean.convert("L"))
        self.assertGreater(np.median(clean), 250)                     # the background gone
        self.assertLess(np.median(made), np.median(clean) - 15)       # where as made it's a haze
        self.assertLess(clean[row(4000), 8], 100)                     # the whistle still dark

    def test_a_recording_knows_the_lowest_pitch_it_shows(self):
        rate = 44100
        t = np.arange(rate * 3) / rate
        phase = (t % 1.0) / 0.3   # a hoot each second, swelling and fading as an owl's does
        hoot = 0.5 * np.sin(2 * np.pi * 400 * t) * np.where(phase < 1, np.sin(np.pi * phase) ** 2, 0)
        audio = hoot + 0.02 * np.random.default_rng(3).standard_normal(len(t))
        low = build.drawings(audio.astype(np.float32), rate)[2]
        self.assertTrue(200 <= low < 400, low)
        self.assertLess(build.rumble_cut(low), 400)     # the hoot is kept
        self.assertEqual(build.rumble_cut(4000), 1500)  # a songbird's cut goes no higher
        self.assertEqual(build.rumble_cut(0), 100)      # nor any lower

    def test_a_bird_has_one_cut_under_its_lowest_recording(self):
        sounds = [{"low_hz": 2400}, {"low_hz": 900}, {"low_hz": 3000}]
        self.assertTrue(build.set_cuts(sounds, "Passerellidae"))
        self.assertEqual({s["cut_hz"] for s in sounds}, {720})
        self.assertFalse(build.set_cuts(sounds, "Passerellidae"))   # nothing new to save
        build.set_cuts(sounds, "Strigidae")   # an owl's quiet hoot may hide under other birds: no cut
        self.assertEqual({s["cut_hz"] for s in sounds}, {0})

    def test_both_drawings_are_saved_and_counted_as_the_recordings(self):
        rate = 44100
        audio = (0.3 * np.sin(2 * np.pi * 3000 * np.arange(rate) / rate)).astype(np.float32)
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            low = build.save_spectrograms(audio, rate, out, "xc-1")
            self.assertEqual(sorted(p.name for p in out.iterdir()), ["xc-1-s3.webp", "xc-1-s3c.webp"])
            self.assertTrue(2500 <= low <= 3000, low)   # the 3 kHz tone, less what spills under it
        entry = {"file": "xc-1.m4a", "spectrogram": "xc-1-s3.webp", "spectrogram_clean": "xc-1-s3c.webp"}
        self.assertEqual(build.named_files({"birds": {"A b": [entry]}}), {"xc-1.m4a", "xc-1-s3.webp", "xc-1-s3c.webp"})

    def test_a_noisy_recording_has_less_clarity(self):
        rate = 44100
        rng = np.random.default_rng(2)
        t = np.arange(rate * 3) / rate
        song = np.sin(2 * np.pi * 3000 * t) * (np.sin(2 * np.pi * 2 * t) > 0)
        clean = build.clarity_db((song + 0.001 * rng.standard_normal(len(t))).astype(np.float32), rate)
        noisy = build.clarity_db((song + 0.3 * rng.standard_normal(len(t))).astype(np.float32), rate)
        self.assertGreater(clean, 45)
        self.assertLess(noisy, 30)
