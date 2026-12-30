"""Sun and weather: light times, photo conditions and suggested shooting windows."""
import math
import os
from datetime import date, datetime, time, timedelta, timezone
from unittest import mock

import requests
from django.test import SimpleTestCase

from birds.services import solar, weather
from birds.services.weather import (
    _photo_quality,
    _wind_compass,
    generate_insights,
    get_light_suggestions,
    get_shoot_suggestions,
    get_weather,
    get_week,
)
from core import dates, geo
from core.testing import fake_response

CAPE_MAY = (38.935, -74.906)


def today_there():
    return solar.now_at(*CAPE_MAY).date()
SVALBARD = (78.22, 15.65)
PHOENIX = (33.45, -112.07)
ORDER = ("civil_dawn", "sunrise", "golden_morning_end", "solar_noon",
         "golden_evening_start", "sunset", "civil_dusk")


def sun(lat_lon, day, offset):
    with mock.patch.object(solar, "_utc_offset_hours", return_value=offset):
        return solar.get_sun_times(*lat_lon, day)


class SunTimesTests(SimpleTestCase):
    def test_matches_published_times_for_cape_may_on_the_solstice(self):
        # Open-Meteo: sunrise 5:34 AM, sunset 8:28 PM EDT on 21 June 2026
        times = sun(CAPE_MAY, date(2026, 6, 21), offset=-4)
        self.assertAlmostEqual(times["_mins"]["sunrise"], 5 * 60 + 34, delta=1.5)
        self.assertAlmostEqual(times["_mins"]["sunset"], 20 * 60 + 28, delta=1.5)
        self.assertEqual(times["utc_offset"], "UTC-4")

    def test_matches_open_meteo_when_the_days_change_fastest(self):
        # Its sunrise and sunset in standard time, near Cape May, Duvall and Fairbanks
        for lat, lon, offset, day, sunrise, sunset in (
            (38.910366, -74.856384, -5, "2026-03-08", "06:21", "17:59"),
            (38.910366, -74.856384, -5, "2026-10-13", "06:06", "17:23"),
            (47.768013, -121.98346, -8, "2026-03-08", "06:34", "18:03"),
            (47.768013, -121.98346, -8, "2026-10-13", "06:24", "17:23"),
            (64.85062, -147.67957, -9, "2026-03-08", "07:33", "18:30"),
            (64.85062, -147.67957, -9, "2026-10-13", "07:37", "17:34"),
        ):
            mins = sun((lat, lon), date.fromisoformat(day), offset)["_mins"]
            for name, published in (("sunrise", sunrise), ("sunset", sunset)):
                with self.subTest(lat=lat, day=day, name=name):
                    hour, minute = map(int, published.split(":"))
                    self.assertAlmostEqual(mins[name], hour * 60 + minute, delta=1.5)

    def test_light_phases_are_in_order(self):
        for day in (date(2026, 3, 20), date(2026, 6, 21), date(2026, 12, 6)):
            mins = sun(CAPE_MAY, day, offset=-5)["_mins"]
            values = [mins[k] for k in ORDER]
            self.assertEqual(values, sorted(values), f"out of order on {day}")

    def test_times_are_formatted_for_people(self):
        times = sun(CAPE_MAY, date(2026, 12, 6), offset=-5)
        self.assertRegex(times["golden_morning"], r"^\d{1,2}:\d{2} AM – \d{1,2}:\d{2} AM$")
        self.assertRegex(times["golden_evening"], r"^\d{1,2}:\d{2} PM – \d{1,2}:\d{2} PM$")

    def test_the_low_suns_direction(self):
        # On a flat horizon it rises where cos(direction) = sin(declination) / cos(latitude), and by the middle of
        # golden hour it has moved a few degrees south
        for day, declination in ((date(2026, 12, 21), -23.44), (date(2026, 6, 21), 23.44)):
            rises = math.degrees(math.acos(math.sin(math.radians(declination)) / math.cos(math.radians(47.6))))
            morning, evening = solar.get_sun_directions(47.6, day)
            self.assertTrue(rises < morning < rises + 8, (day, morning))
            self.assertAlmostEqual(morning + evening, 360)
        # At an equinox it rises due east everywhere
        self.assertAlmostEqual(solar.get_sun_directions(0, date(2026, 3, 22))[0], 90, delta=1)
        self.assertAlmostEqual(solar.get_sun_directions(38.9, date(2026, 3, 22))[0], 92.4, delta=1)
        # Polar night, and a sun that never gets low
        for day in (date(2026, 12, 21), date(2026, 6, 21)):
            self.assertIsNone(solar.get_sun_directions(SVALBARD[0], day))

    def test_winter_days_are_shorter(self):
        winter = sun(CAPE_MAY, date(2026, 12, 21), offset=-5)["_mins"]
        summer = sun(CAPE_MAY, date(2026, 6, 21), offset=-5)["_mins"]
        self.assertLess(winter["sunset"] - winter["sunrise"], summer["sunset"] - summer["sunrise"])

    def test_polar_night_and_midnight_sun_have_no_sunrise(self):
        for day in (date(2026, 12, 21), date(2026, 6, 21)):
            times = sun(SVALBARD, day, offset=1)
            self.assertEqual(times["golden_morning"], "— – —")
            self.assertIsNone(times["_mins"]["sunrise"])

    def test_offset_falls_back_to_longitude_without_timezonefinder(self):
        with mock.patch.object(solar, "_tf", None):
            self.assertEqual(solar._utc_offset_hours(*CAPE_MAY, date(2026, 6, 21)), -5)
            self.assertEqual(solar._utc_offset_hours(51.5, -0.1, date(2026, 6, 21)), 0)
            self.assertFalse(solar.get_sun_times(*CAPE_MAY, date(2026, 6, 21))["tz_known"])


class TimeZoneTests(SimpleTestCase):
    """Sun times in the place's real local time, including daylight saving."""

    def setUp(self):
        if solar._tf is None:
            if os.environ.get("CI"):
                self.fail("timezonefinder must be installed in CI (it's in requirements.txt).")
            self.skipTest("timezonefinder isn't installed.")

    def test_offsets_follow_daylight_saving(self):
        self.assertEqual(solar._utc_offset_hours(*CAPE_MAY, date(2027, 7, 4)), -4)
        self.assertEqual(solar._utc_offset_hours(*CAPE_MAY, date(2026, 12, 13)), -5)

    def test_places_without_daylight_saving_keep_one_offset(self):
        self.assertEqual(solar._utc_offset_hours(*PHOENIX, date(2027, 7, 4)), -7)
        self.assertEqual(solar._utc_offset_hours(*PHOENIX, date(2026, 12, 13)), -7)

    def test_summer_times_match_published_daylight_time(self):
        # Open-Meteo for Cape May on 4 July: sunrise 5:39 AM, sunset 8:28 PM EDT
        times = solar.get_sun_times(*CAPE_MAY, date(2027, 7, 4))
        self.assertTrue(times["tz_known"])
        self.assertEqual(times["utc_offset"], "UTC-4")
        self.assertAlmostEqual(times["_mins"]["sunrise"], 5 * 60 + 39, delta=1.5)
        self.assertAlmostEqual(times["_mins"]["sunset"], 20 * 60 + 28, delta=1.5)


class PhotoQualityTests(SimpleTestCase):
    def label(self, **kw):
        args = {"cloud_cover": 50, "wind_mph": 5, "weather_code": 2, "rain_prob": 0, "visibility_m": 10000}
        return _photo_quality(**{**args, **kw})

    def test_soft_light_and_calm_air_is_excellent(self):
        self.assertEqual(self.label(), "Excellent")

    def test_storms_rain_fog_and_wind_are_poor(self):
        self.assertEqual(self.label(weather_code=95), "Poor")
        self.assertEqual(self.label(weather_code=63), "Poor")
        self.assertEqual(self.label(visibility_m=1000), "Poor")
        self.assertEqual(self.label(wind_mph=18), "Poor")

    def test_middling_conditions(self):
        self.assertEqual(self.label(cloud_cover=95, wind_mph=10, rain_prob=20), "Good")
        self.assertEqual(self.label(wind_mph=15), "Fair")
        self.assertEqual(self.label(rain_prob=40), "Fair")

    def test_tips_are_short_and_leave_the_light_and_numbers_to_others(self):
        tips = generate_insights(10, 20, 2, 60, visibility_m=3000, temp_f=95)
        self.assertEqual(len(tips), 3)
        self.assertIn("Strong wind", tips[0])
        self.assertIn("rain cover", tips[1])
        words = " ".join(tips).lower()
        for said_elsewhere in ("%", "mph", "golden hour", "iso", "light"):
            self.assertNotIn(said_elsewhere, words)

    def test_tips_dont_repeat_what_the_shooting_times_say(self):
        # Rain falling and fog are the first thing "Best times to shoot" says
        self.assertEqual(generate_insights(90, 8, 63, 90), [])
        self.assertEqual(generate_insights(95, 8, 45, 5, visibility_m=400), [])
        self.assertEqual(len(generate_insights(60, 8, 3, 30)), 1)
        self.assertEqual(generate_insights(60, 8, 3, 20), [])

    def test_wind_compass(self):
        self.assertEqual([_wind_compass(d) for d in (0, 90, 225, 350)], ["N", "E", "SW", "N"])


class ShootSuggestionTests(SimpleTestCase):
    sun = {
        "golden_morning": "7:05 AM – 7:47 AM",
        "golden_evening": "3:55 PM – 4:37 PM",
        "_mins": {"sunrise": 425, "golden_morning_end": 467, "golden_evening_start": 955, "sunset": 997},
    }

    def labels(self, cloud, code=0):
        return [(s["label"], s["priority"]) for s in get_shoot_suggestions(self.sun, cloud, code)]

    def test_no_sun_times_means_no_suggestions(self):
        self.assertEqual(get_shoot_suggestions({}, 50, 2), [])

    def test_clear_sky_means_golden_hours_only(self):
        suggestions = get_shoot_suggestions(self.sun, 10, 0)
        self.assertEqual([s["label"] for s in suggestions], ["Prime AM", "Prime PM", "Avoid midday"])
        self.assertEqual(suggestions[0]["time_range"], "7:05 AM – 7:47 AM")
        self.assertEqual(suggestions[2]["priority"], 0)

    def test_partly_cloudy_extends_the_golden_hours(self):
        suggestions = get_shoot_suggestions(self.sun, 30, 2)
        self.assertEqual(suggestions[0]["time_range"], "7:05 AM – 8:32 AM")
        self.assertEqual(suggestions[1]["time_range"], "3:10 PM – 4:37 PM")

    def test_overcast_is_good_all_day(self):
        self.assertEqual(self.labels(60, 3), [("All day", 1), ("Golden hour too", 2)])
        self.assertEqual(self.labels(90, 3), [("All day", 2)])

    def test_strong_wind_demotes_the_windows(self):
        suggestions = get_shoot_suggestions(self.sun, 30, 2, wind_mph=23)
        self.assertEqual([(s["label"], s["priority"]) for s in suggestions],
                         [("Best AM", 2), ("Best PM", 2), ("Midday", 2)])   # the weather tips say why

    def test_likely_rain_demotes_the_windows(self):
        labels = [(s["label"], s["priority"]) for s in get_shoot_suggestions(self.sun, 60, 3, rain_prob=60)]
        self.assertEqual(labels, [("All day", 2), ("Golden hour too", 2)])

    def test_light_wind_and_rain_change_nothing(self):
        self.assertEqual(get_shoot_suggestions(self.sun, 30, 2, wind_mph=17, rain_prob=49),
                         get_shoot_suggestions(self.sun, 30, 2))

    def test_without_a_forecast_the_golden_hours_are_suggested(self):
        suggestions = get_light_suggestions(self.sun)
        self.assertEqual([(s["label"], s["time_range"], s["priority"]) for s in suggestions], [
            ("Morning golden hour", "7:05 AM – 7:47 AM", 1),
            ("Evening golden hour", "3:55 PM – 4:37 PM", 1),
        ])
        self.assertEqual(get_light_suggestions({}), [])

    def test_bad_weather_is_flagged(self):
        self.assertEqual(self.labels(90, 95), [("Skip today", 0)])
        self.assertEqual(self.labels(90, 63), [("Not recommended", 0)])
        self.assertEqual(self.labels(90, 53), [("Marginal", 0)])
        self.assertEqual(self.labels(95, 45), [("Wait for clearing", 0)])
        self.assertEqual(self.labels(90, 73), [("Marginal", 0)])


class GetWeatherTests(SimpleTestCase):
    def setUp(self):
        weather._lookups.clear()
        self.addCleanup(weather._lookups.clear)
        patcher = mock.patch("core.lookups.requests.get")
        self.get = patcher.start()
        self.addCleanup(patcher.stop)

    def respond(self, payload):
        self.get.return_value = fake_response(payload)

    def test_dates_outside_the_forecast_window_have_no_weather(self):
        today = today_there()
        self.assertEqual(get_weather(*CAPE_MAY, today - timedelta(days=1)), {})
        self.assertEqual(get_weather(*CAPE_MAY, today + timedelta(days=weather.FORECAST_DAYS)), {})
        self.get.assert_not_called()

    def test_today_is_the_places_own(self):
        # 9:38 on a December evening in Seattle, when it's already the 30th in UTC and in New Jersey
        class Evening(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 30, 5, 38, tzinfo=timezone.utc)

        with mock.patch.object(solar, "datetime", Evening):
            self.assertEqual(solar.now_at(47.742, -121.985).date(), date(2026, 12, 29))
            self.assertEqual(solar.now_at(*CAPE_MAY).date(), date(2026, 12, 30))
            self.respond({"current": {"temperature_2m": 7}, "daily": {}})
            self.assertTrue(get_weather(47.742, -121.985, date(2026, 12, 29))["is_live"])
            # And tomorrow's forecast is the second of the days Open-Meteo sends, which start with its own today
            self.respond({"daily": {"time": ["2026-12-29", "2026-12-30"], "weather_code": [0, 63]}, "hourly": {}})
            self.assertEqual(get_weather(47.742, -121.985, date(2026, 12, 30))["weather_code"], 63)

    def test_last_forecast_day_is_requested(self):
        self.get.side_effect = requests.ConnectionError("offline")
        get_weather(*CAPE_MAY, today_there() + timedelta(days=weather.FORECAST_DAYS - 1))
        self.assertEqual(self.get.call_args.kwargs["params"]["forecast_days"], weather.FORECAST_DAYS)

    def test_today_uses_current_conditions(self):
        self.respond({
            "current": {
                "temperature_2m": 10, "apparent_temperature": 7, "relative_humidity_2m": 81,
                "cloud_cover": 55, "wind_speed_10m": 9.6, "wind_direction_10m": 45,
                "weather_code": 2, "visibility": 16093.4,
            },
            "daily": {"precipitation_probability_max": [10]},
        })
        result = get_weather(*CAPE_MAY, today_there())
        self.assertEqual(result["condition"], "Partly cloudy")
        self.assertEqual((result["temperature_f"], result["feels_like_f"]), (50, 45))
        self.assertEqual((result["wind_mph"], result["wind_direction"]), (6, "NE"))
        self.assertEqual(result["visibility_mi"], 10.0)
        # A light wind, 81% humidity and clear air are ordinary; feeling 5 °F colder isn't
        self.assertEqual(result["shows"], {"wind": False, "humidity": False, "visibility": False, "feels_like": True})
        self.assertEqual(result["photo_quality"], "Excellent")
        self.assertTrue(result["is_live"])
        self.assertIn("current", self.get.call_args.kwargs["params"])

    def test_later_days_use_the_daily_forecast(self):
        self.respond({"daily": {
            "weather_code": [0, 1, 63],
            "temperature_2m_max": [12, 14, 16],
            "temperature_2m_min": [2, 4, 6],
            "wind_speed_10m_max": [10, 20, 32.2],
            "wind_direction_10m_dominant": [0, 90, 270],
            "precipitation_probability_max": [0, 5, 80],
        }})
        result = get_weather(*CAPE_MAY, today_there() + timedelta(days=2))
        self.assertEqual(result["condition"], "Rain")
        self.assertEqual(result["temperature_f"], 52)
        self.assertEqual((result["wind_mph"], result["wind_direction"]), (20, "W"))
        self.assertEqual(result["rain_prob"], 80)
        self.assertTrue(result["shows"]["wind"])   # 20 mph
        self.assertEqual(result["photo_quality"], "Poor")
        self.assertFalse(result["is_live"])

    def test_a_trips_days_share_one_request(self):
        self.respond({"daily": {"weather_code": [0, 1, 2, 3, 61, 0, 1], "temperature_2m_max": [10] * 7,
                                "temperature_2m_min": [10] * 7}})
        days = [get_weather(*CAPE_MAY, today_there() + timedelta(days=n)) for n in (1, 2, 4)]
        self.assertEqual([d["condition"] for d in days], ["Mainly clear", "Partly cloudy", "Light rain"])
        self.assertEqual(self.get.call_count, 1)

    def test_results_are_cached(self):
        self.respond({"current": {"cloud_cover": 50, "weather_code": 2}, "daily": {}})
        get_weather(*CAPE_MAY, today_there())
        get_weather(*CAPE_MAY, today_there())
        self.assertEqual(self.get.call_count, 1)

    def test_api_failure_returns_nothing(self):
        self.get.side_effect = requests.ConnectionError("Open-Meteo unreachable")
        self.assertEqual(get_weather(*CAPE_MAY, today_there()), {})


def overlaps(start, a, b):
    """Whether the hour starting at start (minutes past midnight) overlaps a to b."""
    return start < b and start + 60 > a


def week_payload(hourly_for=None):
    """Open-Meteo's answer for Cape May's week from today. Each hour is dry, half cloudy,
    calm and clear, unless hourly_for(day, start, the day's sun times) says otherwise."""
    days = [today_there() + timedelta(days=n) for n in range(weather.FORECAST_DAYS)]
    names = ("cloud_cover", "precipitation_probability", "wind_speed_10m", "weather_code", "visibility")
    hourly = {"time": [], **{name: [] for name in names}}
    for day in days:
        mins = solar.get_sun_times(*CAPE_MAY, day)["_mins"]
        for hour in range(24):
            values = {"cloud_cover": 50, "precipitation_probability": 0, "wind_speed_10m": 5, "weather_code": 2,
                      "visibility": 20000, **(hourly_for(day, hour * 60, mins) if hourly_for else {})}
            hourly["time"].append(f"{day.isoformat()}T{hour:02d}:00")
            for name in names:
                hourly[name].append(values[name])
    # Open-Meteo stamps an hour's chance of rain with when the hour ends
    hourly["precipitation_probability"] = [0, *hourly["precipitation_probability"][:-1]]
    n = len(days)
    return {"daily": {"time": [d.isoformat() for d in days], "weather_code": [2] * n, "temperature_2m_max": [10] * n,
                      "temperature_2m_min": [0] * n, "wind_speed_10m_max": [8] * n,
                      "wind_direction_10m_dominant": [0] * n, "precipitation_probability_max": [10] * n},
            "hourly": hourly}


class GetWeekTests(SimpleTestCase):
    """The week under the shoot's weather: rain in each golden hour, daylight cloud, the best day."""

    def setUp(self):
        weather._lookups.clear()
        self.addCleanup(weather._lookups.clear)
        patcher = mock.patch("core.lookups.requests.get")
        self.get = patcher.start()
        self.addCleanup(patcher.stop)

    def respond(self, hourly_for=None):
        self.get.return_value = fake_response(week_payload(hourly_for))

    def test_the_days_and_hours_come_in_the_weather_cards_one_request(self):
        self.respond()
        shoot = today_there() + timedelta(days=2)
        week, card = get_week(*CAPE_MAY, shoot), get_weather(*CAPE_MAY, shoot)
        self.assertEqual(self.get.call_count, 1)
        params = self.get.call_args.kwargs["params"]
        self.assertIn("precipitation_probability", params["hourly"])
        self.assertIn("temperature_2m_max", params["daily"])
        self.assertEqual([d["is_shoot"] for d in week["days"]], [n == 2 for n in range(weather.FORECAST_DAYS)])
        self.assertEqual(card["condition"], "Partly cloudy")

    def test_rain_is_each_golden_hours_highest_and_cloud_the_daylight_average(self):
        def hours(day, start, mins):
            values = {"precipitation_probability": 90, "cloud_cover": 100}   # midday and night: left out
            if overlaps(start, mins["sunrise"], mins["sunset"]):
                values["cloud_cover"] = 40
            if overlaps(start, mins["civil_dawn"], mins["golden_morning_end"]):
                values["precipitation_probability"] = 30 if start <= mins["golden_morning_end"] < start + 60 else 10
            if overlaps(start, mins["golden_evening_start"], mins["civil_dusk"]):
                values["precipitation_probability"] = 45 if start <= mins["golden_evening_start"] < start + 60 else 20
            return values
        self.respond(hours)
        shoot = today_there() + timedelta(days=2)
        day = get_week(*CAPE_MAY, shoot)["days"][2]
        self.assertEqual((day["morning"]["rain"], day["evening"]["rain"], day["cloud"]), (30, 45, 40))
        self.assertEqual((day["low_f"], day["high_f"]), (32, 50))
        self.assertEqual(day["words"], f"{shoot:%a}, {shoot:%b} {shoot.day}")
        self.assertEqual(day["short"], f"{shoot:%a} {shoot.day}")
        # The weather card's cloud is the same daylight average, not a guess from the weather
        self.assertEqual(get_weather(*CAPE_MAY, shoot)["cloud_cover"], 40)

    def test_the_weather_card_rates_a_day_by_its_better_golden_hour(self):
        shoot = today_there() + timedelta(days=2)
        # A clear morning, then a wet and windy rest of the day
        self.respond(lambda day, start, mins: {} if start < mins["solar_noon"] - 60 else {
            "precipitation_probability": 90, "weather_code": 63, "wind_speed_10m": 40})
        card, week = get_weather(*CAPE_MAY, shoot), get_week(*CAPE_MAY, shoot)
        self.assertEqual((card["photo_quality"], card["photo_part"]), ("Excellent", "morning"))
        self.assertEqual(week["days"][2]["morning"]["quality"], "Excellent")
        self.assertEqual(week["days"][2]["evening"]["quality"], "Poor")

    def test_a_day_good_in_both_golden_hours_names_neither(self):
        self.respond()
        card = get_weather(*CAPE_MAY, today_there() + timedelta(days=2))
        self.assertEqual((card["photo_quality"], card["photo_part"]), ("Excellent", ""))

    def test_a_golden_hour_over_today_says_so(self):
        offset = solar.get_sun_times(*CAPE_MAY, today_there())["_offset_h"]
        noon = datetime.combine(today_there(), time(12), tzinfo=timezone.utc) - timedelta(hours=offset)

        class AtNoon(datetime):
            @classmethod
            def now(cls, tz=None):
                return noon

        self.respond()
        with mock.patch.object(solar, "datetime", AtNoon):
            today = get_week(*CAPE_MAY, today_there())["days"][0]
        self.assertEqual((today["morning"], today["morning_why"]), (None, "Over"))
        self.assertEqual(today["evening"], {"rain": 0, "quality": "Excellent"})
        self.assertEqual(today["name"], "Today")

    def test_the_best_day_is_marked_and_named(self):
        best = today_there() + timedelta(days=3)
        self.respond(lambda day, start, mins: {} if day == best else {"precipitation_probability": 20})
        week = get_week(*CAPE_MAY, today_there() + timedelta(days=1))
        self.assertEqual([d["best"] for d in week["days"]], [n == 3 for n in range(weather.FORECAST_DAYS)])
        self.assertEqual(week["line"], f"{best:%A} looks best for photos.")
        self.assertTrue(week["has_best"])
        self.assertEqual(get_week(*CAPE_MAY, best)["line"], "Your shoot day looks as good as any this week.")

    def test_a_day_best_in_one_golden_hour_says_which(self):
        best = today_there() + timedelta(days=3)

        def hours(day, start, mins):
            return {} if day == best and start < mins["solar_noon"] - 60 else {"precipitation_probability": 20}
        self.respond(hours)
        week = get_week(*CAPE_MAY, today_there() + timedelta(days=1))
        self.assertEqual([d["best_part"] for d in week["days"]], ["morning" if n == 3 else "" for n in range(7)])
        self.assertEqual(week["line"], f"{best:%A} morning looks best for photos.")

    def test_a_week_of_equal_days_has_no_best(self):
        self.respond()
        week = get_week(*CAPE_MAY, today_there() + timedelta(days=1))
        self.assertFalse(any(d["best"] for d in week["days"]))
        self.assertEqual((week["line"], week["has_best"]), ("Every day looks much the same for photos.", False))

    def test_no_week_outside_the_forecast_or_without_it(self):
        self.assertIsNone(get_week(*CAPE_MAY, today_there() - timedelta(days=1)))
        self.assertIsNone(get_week(*CAPE_MAY, today_there() + timedelta(days=weather.FORECAST_DAYS)))
        self.get.assert_not_called()
        self.get.side_effect = requests.ConnectionError("Open-Meteo unreachable")
        self.assertIsNone(get_week(*CAPE_MAY, today_there()))


class WordingTests(SimpleTestCase):
    """The dates and times every page words the same way (core.dates)."""

    def test_dates(self):
        day = date(2026, 12, 6)
        self.assertEqual((dates.month_day(day), dates.long_date(day)), ("December 6", "December 6, 2026"))
        self.assertEqual([dates.part_of_month(date(2026, 5, d)) for d in (10, 11, 20, 21)],
                         ["early May", "mid-May", "mid-May", "late May"])

    def test_clock_times(self):
        self.assertEqual([dates.clock(m) for m in (0, 341.4, 341.5, 720, 1439.6, None)],
                         ["12:00 AM", "5:41 AM", "5:42 AM", "12:00 PM", "12:00 AM", "—"])

    def test_weeks_run_1_to_52_and_start_on_a_monday(self):
        self.assertEqual((dates.iso_week(date(2026, 1, 5)), dates.iso_week(date(2026, 12, 31))), (2, 52))
        self.assertEqual(dates.week_monday(2026, 1), date(2025, 12, 29))
        self.assertEqual(dates.week_first_day(2026, 1), date(2026, 1, 1))

    def test_coordinates(self):
        self.assertTrue(geo.on_map(-90, 180))
        for lat, lon in ((90.1, 0), (0, -180.1), (math.nan, 0)):
            self.assertFalse(geo.on_map(lat, lon))
        self.assertAlmostEqual(geo.distance_km(0, 0, 0, 1), 111.2, places=1)
