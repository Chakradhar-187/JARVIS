"""
JARVIS Weather & Time Service
- Live weather via Open-Meteo API (free, no API key required)
- Supports cities and Indian villages via geocoding
- Current local time + timezone support
"""

import logging
import datetime
from typing import Dict, Any, Optional

logger = logging.getLogger("jarvis.weather")

WMO_CODES: Dict[int, str] = {
    0: "clear sky",
    1: "mainly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "foggy",
    48: "depositing rime fog",
    51: "light drizzle",
    53: "moderate drizzle",
    55: "dense drizzle",
    61: "slight rain",
    63: "moderate rain",
    65: "heavy rain",
    71: "slight snowfall",
    73: "moderate snowfall",
    75: "heavy snowfall",
    77: "snow grains",
    80: "slight rain showers",
    81: "moderate rain showers",
    82: "violent rain showers",
    85: "slight snow showers",
    86: "heavy snow showers",
    95: "thunderstorm",
    96: "thunderstorm with slight hail",
    99: "thunderstorm with heavy hail",
}


class WeatherService:

    _geo_cache: Dict[str, Dict[str, Any]] = {}

    def _geocode(self, location: str) -> Optional[Dict[str, Any]]:
        """Geocodes a city/village name to lat/lon using Open-Meteo geocoding API (cached with retry)."""
        key = (location or "").strip().lower()
        if key in self._geo_cache:
            return self._geo_cache[key]
        import urllib.request
        import json
        import urllib.parse

        encoded = urllib.parse.quote(location)
        url = f"https://geocoding-api.open-meteo.com/v1/search?name={encoded}&count=1&language=en&format=json"
        for attempt in range(2):
            try:
                with urllib.request.urlopen(url, timeout=10) as resp:
                    data = json.loads(resp.read().decode())
                results = data.get("results")
                if not results:
                    return None
                r = results[0]
                out = {
                    "name": r.get("name", location),
                    "country": r.get("country", ""),
                    "admin1": r.get("admin1", ""),
                    "latitude": r["latitude"],
                    "longitude": r["longitude"],
                    "timezone": r.get("timezone", "auto"),
                }
                self._geo_cache[key] = out
                return out
            except Exception as e:
                logger.error(f"Geocoding attempt {attempt + 1} failed for '{location}': {e}")
        return None

    def _fetch_weather(self, lat: float, lon: float, timezone: str = "auto") -> Optional[Dict[str, Any]]:
        """Fetches live current weather from Open-Meteo API with transient retry."""
        import urllib.request
        import json
        import urllib.parse

        tz_q = urllib.parse.quote(timezone or "auto")
        url = (
            f"https://api.open-meteo.com/v1/forecast"
            f"?latitude={lat}&longitude={lon}"
            f"&current=temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m,is_day"
            f"&timezone={tz_q}"
            f"&forecast_days=1"
        )
        for attempt in range(2):
            try:
                with urllib.request.urlopen(url, timeout=12) as resp:
                    data = json.loads(resp.read().decode())
                cur = data.get("current", {})
                return {
                    "temperature": cur.get("temperature_2m"),
                    "windspeed": cur.get("wind_speed_10m"),
                    "weathercode": cur.get("weather_code", 0),
                    "is_day": cur.get("is_day", 1),
                    "humidity": cur.get("relative_humidity_2m"),
                    "feels_like": cur.get("apparent_temperature"),
                }
            except Exception as e:
                logger.error(f"Weather fetch attempt {attempt + 1} failed: {e}")
        return None

    def get_weather(self, location: str) -> Dict[str, Any]:
        """Returns live weather info for a given city/village."""
        location = location.strip()
        if not location:
            return {
                "success": False,
                "speech_response": "Please tell me the city or location name, sir."
            }

        geo = self._geocode(location)
        if not geo:
            return {
                "success": False,
                "speech_response": f"Sir, I could not find the location '{location}'. Please check the name and try again."
            }

        weather = self._fetch_weather(geo["latitude"], geo["longitude"], geo.get("timezone", "auto"))
        if not weather:
            return {
                "success": False,
                "speech_response": "Sir, I was unable to fetch the weather data at this time. Please check your internet connection."
            }

        code = weather.get("weathercode", 0)
        condition = WMO_CODES.get(code, "unknown conditions")
        temp = weather.get("temperature")
        feels = weather.get("feels_like")
        wind = weather.get("windspeed")
        humidity = weather.get("humidity")
        city_name = geo["name"]
        country = geo.get("country", "")
        region = geo.get("admin1", "")

        location_desc = city_name
        if region and region != city_name:
            location_desc += f", {region}"
        if country:
            location_desc += f", {country}"

        sentence1 = f"Currently in {location_desc}, the weather is {condition}"
        if temp is not None:
            sentence1 += f" with a temperature of {temp:.1f}°C"
        if feels is not None:
            sentence1 += f", and it feels like {feels:.1f}°C"
        sentence1 += "."

        extras = []
        if humidity is not None:
            extras.append(f"Humidity is {humidity}%")
        if wind is not None:
            extras.append(f"wind speed is {wind:.1f} km/h")

        speech = sentence1
        if extras:
            speech += " " + ", ".join(extras).capitalize() + "."

        return {
            "success": True,
            "location": location_desc,
            "temperature": temp,
            "feels_like": feels,
            "condition": condition,
            "humidity": humidity,
            "windspeed": wind,
            "speech_response": speech,
        }

    def get_current_time(self, timezone_location: Optional[str] = None) -> Dict[str, Any]:
        """Returns the current local time, optionally in a specified city's timezone."""
        try:
            if timezone_location:
                geo = self._geocode(timezone_location)
                if geo and geo.get("timezone") and geo["timezone"] != "auto":
                    tz_str = geo["timezone"]
                    try:
                        import zoneinfo
                        tz = zoneinfo.ZoneInfo(tz_str)
                        now = datetime.datetime.now(tz)
                        city_name = geo.get("name", timezone_location)
                        time_str = now.strftime("%I:%M %p")
                        date_str = now.strftime("%A, %B %d, %Y")
                        speech = f"The current time in {city_name} is {time_str} on {date_str}, sir."
                        return {"success": True, "time": time_str, "date": date_str, "speech_response": speech}
                    except Exception:
                        pass
            now = datetime.datetime.now()
            time_str = now.strftime("%I:%M %p")
            date_str = now.strftime("%A, %B %d, %Y")
            speech = f"The current time is {time_str} on {date_str}, sir."
            return {"success": True, "time": time_str, "date": date_str, "speech_response": speech}
        except Exception as e:
            logger.error(f"Time service error: {e}")
            return {
                "success": False,
                "speech_response": "I was unable to retrieve the current time, sir."
            }


weather_service = WeatherService()
