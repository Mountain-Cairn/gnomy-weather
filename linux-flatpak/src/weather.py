"""Client météo Open-Meteo pour Gnomy Weather (Linux/GTK4).

Module pur Python (bibliothèque standard uniquement) : aucun import GTK,
donc testable sans interface graphique.
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from datetime import datetime, timezone

GEOCODING_API = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_API = "https://api.open-meteo.com/v1/forecast"


def weather_label(code: int) -> str:
    """Libellé FR d'un code WMO Open-Meteo."""
    if code == 0:
        return "Ensoleillé"
    if code in (1,):
        return "Peu nuageux"
    if code == 2:
        return "Ciel voilé"
    if code == 3:
        return "Couvert"
    if code in (45, 48):
        return "Brouillard"
    if 51 <= code <= 57:
        return "Bruine"
    if 61 <= code <= 67:
        return "Pluie"
    if 71 <= code <= 77:
        return "Neige"
    if 80 <= code <= 82:
        return "Averses"
    if 85 <= code <= 86:
        return "Averses de neige"
    if 95 <= code <= 99:
        return "Orage"
    return "Nuageux"


def weather_icon(code: int, is_day: bool = True) -> str:
    """Emoji météo proche des icônes de l'app Android."""
    if code == 0:
        return "☀️" if is_day else "🌙"
    if code == 1:
        return "🌤️" if is_day else "🌖"
    if code == 2:
        return "⛅" if is_day else "☁️"
    if code == 3:
        return "☁️"
    if code in (45, 48):
        return "🌫️"
    if 51 <= code <= 57:
        return "🌦️"
    if 61 <= code <= 67:
        return "🌧️"
    if 71 <= code <= 77:
        return "🌨️"
    if 80 <= code <= 82:
        return "🌦️"
    if 85 <= code <= 86:
        return "🌨️"
    if 95 <= code <= 99:
        return "⛈️"
    return "☁️"


def weather_icon_name(code: int, is_day: bool = True) -> str:
    """Nom d'icône symbolique du thème (libadwaita/GNOME) pour un code WMO."""
    if code == 0:
        return "weather-clear-symbolic" if is_day else "weather-clear-night-symbolic"
    if code == 1:
        return "weather-few-clouds-symbolic" if is_day else "weather-clear-night-symbolic"
    if code == 2:
        return "weather-few-clouds-symbolic" if is_day else "weather-overcast-symbolic"
    if code == 3:
        return "weather-overcast-symbolic"
    if code in (45, 48):
        return "weather-fog-symbolic"
    if 51 <= code <= 57:
        return "weather-showers-symbolic"
    if 61 <= code <= 67:
        return "weather-showers-symbolic"
    if 71 <= code <= 77:
        return "weather-snow-symbolic"
    if 80 <= code <= 82:
        return "weather-showers-symbolic"
    if 85 <= code <= 86:
        return "weather-snow-symbolic"
    if 95 <= code <= 99:
        return "weather-severe-alert-symbolic"
    return "weather-overcast-symbolic"


def weather_icon_file(code: int, is_day: bool = True) -> str:
    """Fichier du pack d'icônes couleur par défaut de Breezy Weather.

    (PNG 256x256 fournis par le projet amont, dossier src/icons/.)
    """
    if code == 0:
        return "weather_clear_day.png" if is_day else "weather_clear_night.png"
    if code in (1, 2):
        return "weather_partly_cloudy_day.png" if is_day else "weather_partly_cloudy_night.png"
    if code in (45, 48):
        return "weather_fog.png"
    if 51 <= code <= 67 or 80 <= code <= 82:
        return "weather_rain.png"
    if 71 <= code <= 77 or 85 <= code <= 86:
        return "weather_snow.png"
    if code == 95:
        return "weather_thunder.png"
    if 96 <= code <= 99:
        return "weather_thunderstorm.png"
    return "weather_cloudy.png"


def to_display_temp(celsius: float | None, unit: str) -> int | None:
    if celsius is None:
        return None
    if unit == "f":
        return round(celsius * 9 / 5 + 32)
    return round(celsius)


def format_temp(celsius: float | None, unit: str) -> str:
    value = to_display_temp(celsius, unit)
    if value is None:
        return "—"
    return f"{value}°{'F' if unit == 'f' else 'C'}"


def format_wind(ms: float | None, unit: str) -> str:
    if ms is None:
        return "—"
    if unit == "f":
        return f"{round(ms * 2.23694)} mph"
    return f"{round(ms * 3.6)} km/h"


def wind_direction(degrees: float | None) -> str:
    if degrees is None:
        return "—"
    dirs = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
            "S", "SSO", "SO", "OSO", "O", "ONO", "NO", "NNO"]
    return dirs[round(((degrees % 360) + 360) % 360 / 22.5) % 16]


def warning_for(temp_c: float | None) -> str | None:
    """Alerte simplifiée, comme la bannière orange de l'app Android."""
    if temp_c is None:
        return None
    if temp_c >= 35:
        return "Alerte canicule"
    if temp_c >= 30:
        return "Alerte chaleur"
    if temp_c <= -10:
        return "Alerte froid extrême"
    if temp_c <= -5:
        return "Alerte froid"
    return None


def _get_json(url: str, timeout: float = 10.0) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": "gnomy-weather-linux/1.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def search_city(query: str, count: int = 10) -> list[dict]:
    params = urllib.parse.urlencode(
        {"name": query, "count": count, "language": "fr", "format": "json"}
    )
    data = _get_json(f"{GEOCODING_API}?{params}")
    results = []
    for r in data.get("results") or []:
        results.append({
            "name": r.get("name"),
            "admin1": r.get("admin1"),
            "country": r.get("country"),
            "latitude": r.get("latitude"),
            "longitude": r.get("longitude"),
        })
    return results


def fetch_forecast(latitude: float, longitude: float) -> dict:
    params = urllib.parse.urlencode({
        "latitude": latitude,
        "longitude": longitude,
        "current": (
            "temperature_2m,relative_humidity_2m,apparent_temperature,is_day,"
            "precipitation,weather_code,cloud_cover,pressure_msl,"
            "wind_speed_10m,wind_direction_10m,uv_index"
        ),
        "hourly": "temperature_2m,weather_code,precipitation_probability,wind_speed_10m,is_day",
        "daily": (
            "weather_code,temperature_2m_max,temperature_2m_min,"
            "apparent_temperature_min,precipitation_probability_max,"
            "uv_index_max,wind_speed_10m_max"
        ),
        "timezone": "auto",
        "forecast_days": 15,
    })
    return _get_json(f"{FORECAST_API}?{params}")


AIR_QUALITY_API = "https://air-quality-api.open-meteo.com/v1/air-quality"


def fetch_air_quality(latitude: float, longitude: float) -> dict:
    """Prévisions qualité de l'air Open-Meteo (indice européen, PM2,5/PM10)."""
    params = urllib.parse.urlencode({
        "latitude": latitude,
        "longitude": longitude,
        "hourly": "european_aqi,pm2_5,pm10",
        "timezone": "auto",
        "forecast_days": 7,
    })
    return _get_json(f"{AIR_QUALITY_API}?{params}")


def parse_air_quality(payload: dict) -> dict:
    """Parse la réponse air-quality en {par_heure, max_quotidien}.

    L'indice utilisé est l'indice européen (european_aqi), avec repli
    sur les PM2,5 quand il est absent.
    """
    hourly = (payload or {}).get("hourly") or {}
    times = hourly.get("time") or []
    aqi = hourly.get("european_aqi") or []
    pm25 = hourly.get("pm2_5") or []
    by_time: dict[str, float] = {}
    daily_max: dict[str, float] = {}
    for i, raw in enumerate(times):
        value = aqi[i] if i < len(aqi) else None
        if value is None and i < len(pm25):
            value = pm25[i]
        if value is None:
            continue
        by_time[raw] = float(value)
        day = raw[:10]
        daily_max[day] = max(daily_max.get(day, 0.0), float(value))
    return {"by_time": by_time, "daily_max": daily_max}


def upcoming_hours(hourly: dict, limit: int = 24, now: datetime | None = None) -> list[dict]:
    """Heures à venir (à partir de l'heure en cours, tolérance 30 min)."""
    if now is None:
        now = datetime.now(timezone.utc)
    out = []
    times = hourly.get("time") or []
    for i, raw in enumerate(times):
        try:
            dt = datetime.strptime(raw, "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if (now - dt).total_seconds() > 30 * 60:
            continue
        out.append({
            "time": dt,
            "temperature": (hourly.get("temperature_2m") or [None] * len(times))[i],
            "code": (hourly.get("weather_code") or [None] * len(times))[i],
            "is_day": bool((hourly.get("is_day") or [1] * len(times))[i]),
            "wind": (hourly.get("wind_speed_10m") or [None] * len(times))[i],
        })
        if len(out) >= limit:
            break
    return out
