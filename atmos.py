"""Atmospheric helpers: sea-level reduction, altitude, solar radiation.

All formulas are standard and documented in the literature cited by the
paper (WMO-No. 8 for the reduction, Haurwitz 1945 and Kasten & Czeplak 1980
for the clear-sky/cloudy global irradiance).  Nothing here is fitted.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Optional

G = 9.80665          # m/s^2
R_D = 287.05         # J/(kg K), dry air
LAPSE = 0.0065       # K/m, standard lapse rate


def sea_level_pressure(p_station: float, height_m: float, t_column_c: float) -> float:
    """Reduce station pressure to mean sea level (hypsometric form,
    mean column temperature = t_column + half the lapse-rate correction)."""
    t_mean = t_column_c + 273.15 + 0.5 * LAPSE * height_m
    return p_station * math.exp(G * height_m / (R_D * t_mean))


def station_height_from_reference(p_station: float, p_sea_level: float, t_column_c: float) -> float:
    """Invert :func:`sea_level_pressure` for the station height (metres)."""
    if p_station <= 0 or p_sea_level <= 0:
        return 0.0
    # Closed form for the isothermal-with-lapse approximation: iterate twice.
    h = 44330.0 * (1 - (p_station / p_sea_level) ** 0.1903)
    for _ in range(2):
        t_mean = t_column_c + 273.15 + 0.5 * LAPSE * h
        h = R_D * t_mean / G * math.log(p_sea_level / p_station)
    return h


def solar_elevation(ts: float, lat_deg: float, lon_deg: float) -> float:
    """Solar elevation angle (radians) for a UNIX time, using the standard
    Fourier approximation of declination and equation of time."""
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    doy = dt.timetuple().tm_yday
    hour = dt.hour + dt.minute / 60.0 + dt.second / 3600.0
    g = 2.0 * math.pi / 365.0 * (doy - 1 + (hour - 12.0) / 24.0)
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g)
            - 0.006758 * math.cos(2 * g) + 0.000907 * math.sin(2 * g)
            - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    eqtime = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                       - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))   # minutes
    solar_time_min = hour * 60.0 + eqtime + 4.0 * lon_deg
    hour_angle = math.radians(solar_time_min / 4.0 - 180.0)
    lat = math.radians(lat_deg)
    sin_el = math.sin(lat) * math.sin(decl) + math.cos(lat) * math.cos(decl) * math.cos(hour_angle)
    return math.asin(max(-1.0, min(1.0, sin_el)))


def haurwitz_ghi(elevation_rad: float) -> float:
    """Clear-sky global horizontal irradiance, W/m^2 (Haurwitz 1945).

    Uses the 0.057 coefficient of the original paper; some implementations (e.g. pvlib) use 0.059.  The
    difference is 0.2-0.6 % for elevations of 20-80 degrees, far smaller than the cloud-cover uncertainty.
    """
    cz = math.sin(elevation_rad)
    if cz <= 0.0:
        return 0.0
    return 1098.0 * cz * math.exp(-0.057 / cz)


def cloud_factor(cloud_pct: Optional[float]) -> float:
    """Kasten-Czeplak cloud attenuation of global irradiance, 1 - 0.75 (N/8)^3.4."""
    if cloud_pct is None:
        return 1.0
    n = min(max(cloud_pct, 0.0), 100.0) / 100.0
    return 1.0 - 0.75 * n ** 3.4


def global_irradiance(ts: float, lat_deg: float, lon_deg: float, cloud_pct: Optional[float] = None) -> float:
    return haurwitz_ghi(solar_elevation(ts, lat_deg, lon_deg)) * cloud_factor(cloud_pct)


def radiation_error(ghi: float, wind: Optional[float], kappa: float, v0: float = 2.0) -> float:
    """Unshielded-sensor radiative heating (degC): kappa * S / (1 + v / v0)."""
    v = 0.0 if wind is None else max(wind, 0.0)
    return kappa * ghi / (1.0 + v / v0)
