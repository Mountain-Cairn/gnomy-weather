"""Tests des fonctions pures de weather.py (sans GTK ni réseau)."""
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import weather  # noqa: E402


class TestWeatherCodes(unittest.TestCase):
    def test_labels(self):
        self.assertEqual(weather.weather_label(0), "Ensoleillé")
        self.assertEqual(weather.weather_label(3), "Couvert")
        self.assertEqual(weather.weather_label(61), "Pluie")
        self.assertEqual(weather.weather_label(95), "Orage")

    def test_icon_names(self):
        self.assertEqual(weather.weather_icon_name(0, True), "weather-clear-symbolic")
        self.assertEqual(weather.weather_icon_name(0, False), "weather-clear-night-symbolic")
        self.assertEqual(weather.weather_icon_name(71, True), "weather-snow-symbolic")
        self.assertEqual(weather.weather_icon_name(45, True), "weather-fog-symbolic")

    def test_icon_files_pack_defaut_breezy(self):
        self.assertEqual(weather.weather_icon_file(0, True), "weather_clear_day.png")
        self.assertEqual(weather.weather_icon_file(0, False), "weather_clear_night.png")
        self.assertEqual(weather.weather_icon_file(2, True), "weather_partly_cloudy_day.png")
        self.assertEqual(weather.weather_icon_file(61), "weather_rain.png")
        self.assertEqual(weather.weather_icon_file(71), "weather_snow.png")
        self.assertEqual(weather.weather_icon_file(95), "weather_thunder.png")
        self.assertEqual(weather.weather_icon_file(99), "weather_thunderstorm.png")
        self.assertEqual(weather.weather_icon_file(3), "weather_cloudy.png")


class TestConversions(unittest.TestCase):
    def test_temp_celsius_fahrenheit(self):
        self.assertEqual(weather.format_temp(0, "c"), "0°C")
        self.assertEqual(weather.format_temp(100, "f"), "212°F")
        self.assertEqual(weather.format_temp(None, "c"), "—")

    def test_wind(self):
        self.assertEqual(weather.format_wind(10, "c"), "36 km/h")
        self.assertEqual(weather.wind_direction(0), "N")
        self.assertEqual(weather.wind_direction(180), "S")

    def test_warnings(self):
        self.assertEqual(weather.warning_for(35), "Alerte canicule")
        self.assertIsNone(weather.warning_for(20))


class TestUpcomingHours(unittest.TestCase):
    def test_skips_past_hours(self):
        hourly = {
            "time": ["2026-12-12T10:00", "2026-12-12T11:00", "2026-12-12T12:00"],
            "temperature_2m": [1, 2, 3],
            "weather_code": [0, 3, 61],
            "is_day": [0, 1, 1],
            "wind_speed_10m": [5, 6, 7],
        }
        out = weather.upcoming_hours(
            hourly, now=datetime(2026, 12, 12, 11, 30, tzinfo=timezone.utc))
        self.assertEqual([x["temperature"] for x in out], [2, 3])


class TestAirQuality(unittest.TestCase):
    def test_parse_daily_max(self):
        payload = {"hourly": {
            "time": ["2026-12-12T00:00", "2026-12-12T01:00", "2026-12-13T00:00"],
            "european_aqi": [None, 42.5, 17],
            "pm2_5": [9, 30, 5],
            "pm10": [12, 40, 7],
        }}
        parsed = weather.parse_air_quality(payload)
        self.assertEqual(parsed["by_time"]["2026-12-12T00:00"], 9.0)  # repli PM2,5
        self.assertEqual(parsed["daily_max"]["2026-12-12"], 42.5)
        self.assertEqual(parsed["daily_max"]["2026-12-13"], 17.0)


if __name__ == "__main__":
    unittest.main()
