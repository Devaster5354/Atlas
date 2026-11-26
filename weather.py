"""Host-side OpenWeather query (the ESP32 only forwards temperature, humidity, pressure).

Atlas additionally uses wind speed, cloud cover and coordinates for the radiation
term, so the host asks the API itself.  Results are cached per city (default 5 min).
A failed request is not repeated for ``retry_s`` seconds, so an unreachable API cannot
stall the dashboard, and the last good value is kept; with no value at all the caller
gets None and Atlas falls back to the firmware's own reference values.
"""
from __future__ import annotations

import time
from typing import Dict, Optional

import config

_cache: Dict[str, Dict] = {}          # city -> {"t": time of last good value, "v": value, "t_fail": time of last failure}


def reset_cache() -> None:
    _cache.clear()


def fetch(city: Optional[str] = None, api_key: Optional[str] = None, ttl: float = 300.0,
          timeout: float = 4.0, retry_s: float = 60.0) -> Optional[Dict]:
    city = city or config.CITY
    entry = _cache.setdefault(city, {"t": 0.0, "v": None, "t_fail": None})
    now = time.time()
    if entry["v"] is not None and now - entry["t"] < ttl:
        return entry["v"]
    key = api_key or config.API_KEY
    if not key:
        return entry["v"]
    if entry["t_fail"] is not None and now - entry["t_fail"] < retry_s:
        return entry["v"]
    try:
        import requests
        r = requests.get("https://api.openweathermap.org/data/2.5/weather",
                         params={"q": city, "appid": key, "units": "metric"}, timeout=timeout)
        r.raise_for_status()
        j = r.json()
        v = {"temp": j["main"]["temp"], "humidity": j["main"].get("humidity"), "pressure": j["main"]["pressure"],
             "wind": j.get("wind", {}).get("speed"), "clouds": j.get("clouds", {}).get("all"),
             "lat": j["coord"]["lat"], "lon": j["coord"]["lon"], "condition": j["weather"][0]["main"]}
        entry.update(t=now, v=v, t_fail=None)
        return v
    except Exception:                      # network, quota, JSON, missing field: keep the last good value
        entry["t_fail"] = now
        return entry["v"]


def enrich(packet: Dict, w: Optional[Dict]) -> Dict:
    """Attach wind and cloud cover (and coordinates) to a firmware packet."""
    if w:
        packet["ext_wind"] = w.get("wind")
        packet["ext_clouds"] = w.get("clouds")
        packet["lat"], packet["lon"] = w.get("lat"), w.get("lon")
    return packet
