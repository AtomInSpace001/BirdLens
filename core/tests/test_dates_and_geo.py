"""Days and directions in words."""
from datetime import date

from django.test import SimpleTestCase

from core.dates import date_range
from core.geo import compass_name, compass_words


class DateRangeTests(SimpleTestCase):
    def test_says_each_part_once(self):
        for first, last, words in (
            (date(2026, 12, 19), date(2026, 12, 19), "December 19, 2026"),
            (date(2026, 12, 19), date(2026, 12, 21), "December 19 to 21, 2026"),
            (date(2026, 4, 29), date(2026, 5, 2), "April 29 to May 2, 2026"),
            (date(2026, 12, 30), date(2027, 1, 2), "December 30, 2026 to January 2, 2027"),
        ):
            with self.subTest(words):
                self.assertEqual(date_range(first, last), words)


class CompassWordsTests(SimpleTestCase):
    def test_which_way_a_place_is(self):
        for lat, lon, words in ((48, -122, "north"), (48, -120.6, "northeast"), (47, -121, "east"),
                                (46, -122, "south"), (46, -123.5, "southwest"), (47, -123, "west")):
            with self.subTest(words):
                self.assertEqual(compass_words(47, -122, lat, lon), words)

    def test_degrees_in_words(self):
        self.assertEqual([compass_name(d) for d in (0, 22, 23, 180, 338, 360, 495)],
                         ["north", "north", "northeast", "south", "north", "north", "southeast"])
