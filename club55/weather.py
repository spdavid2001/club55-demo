"""Free live Miami weather via Open-Meteo (no API key required)."""

from __future__ import annotations

from dataclasses import dataclass
import httpx

MIAMI_LAT = 25.7617
MIAMI_LON = -80.1918

# WMO Weather interpretation codes -> (ES, EN)
_WMO_CODES: dict[int, tuple[str, str]] = {
    0: ("Despejado", "Clear sky"),
    1: ("Mayormente soleado", "Mostly sunny"),
    2: ("Parcialmente nublado", "Partly cloudy"),
    3: ("Nublado", "Overcast"),
    45: ("Neblina", "Fog"),
    48: ("Neblina", "Fog"),
    51: ("Llovizna ligera", "Light drizzle"),
    53: ("Llovizna", "Drizzle"),
    55: ("Llovizna fuerte", "Heavy drizzle"),
    61: ("Lluvia ligera", "Light rain"),
    63: ("Lluvia", "Rain"),
    65: ("Lluvia fuerte", "Heavy rain"),
    80: ("Chubascos ligeros", "Light showers"),
    81: ("Chubascos", "Showers"),
    82: ("Chubascos fuertes", "Heavy showers"),
    95: ("Tormenta eléctrica", "Thunderstorm"),
    96: ("Tormenta eléctrica", "Thunderstorm"),
    99: ("Tormenta eléctrica", "Thunderstorm"),
}


@dataclass(frozen=True)
class WeatherSummary:
    condition_es: str
    condition_en: str
    high_f: int
    low_f: int
    wind_es: str
    wind_en: str


DEFAULT_WEATHER = WeatherSummary(
    condition_es="Soleado",
    condition_en="Sunny",
    high_f=79,
    low_f=65,
    wind_es="Brisa del este",
    wind_en="Easterly breeze",
)


def _wind_label(deg: float, mph: float) -> tuple[str, str]:
    dirs_es = ("norte", "noreste", "este", "sureste", "sur", "suroeste", "oeste", "noroeste")
    dirs_en = ("Northerly", "Northeasterly", "Easterly", "Southeasterly", "Southerly", "Southwesterly", "Westerly", "Northwesterly")
    idx = int(((deg + 22.5) % 360) // 45)
    speed = round(mph)
    return (
        f"Brisa del {dirs_es[idx]} · {speed} mph",
        f"{dirs_en[idx]} breeze · {speed} mph",
    )


def fetch_miami_weather(timeout: float = 3.0) -> WeatherSummary:
    """Fetch today's Miami forecast from Open-Meteo, falling back cleanly."""
    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={MIAMI_LAT}&longitude={MIAMI_LON}"
        "&daily=weather_code,temperature_2m_max,temperature_2m_min,wind_speed_10m_max,wind_direction_10m_dominant"
        "&temperature_unit=fahrenheit&wind_speed_unit=mph&timezone=America%2FNew_York&forecast_days=1"
    )
    try:
        resp = httpx.get(url, timeout=timeout)
        resp.raise_for_status()
        daily = resp.json()["daily"]
        code = int(daily["weather_code"][0])
        cond_es, cond_en = _WMO_CODES.get(code, ("Soleado", "Sunny"))
        high_f = round(float(daily["temperature_2m_max"][0]))
        low_f = round(float(daily["temperature_2m_min"][0]))
        wind_mph = float(daily["wind_speed_10m_max"][0])
        wind_deg = float(daily["wind_direction_10m_dominant"][0])
        wind_es, wind_en = _wind_label(wind_deg, wind_mph)
        return WeatherSummary(
            condition_es=cond_es,
            condition_en=cond_en,
            high_f=high_f,
            low_f=low_f,
            wind_es=wind_es,
            wind_en=wind_en,
        )
    except Exception:
        return DEFAULT_WEATHER
