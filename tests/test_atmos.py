import math
from datetime import datetime, timedelta, timezone

from atmos import (haurwitz_ghi, global_irradiance, sea_level_pressure, solar_elevation,
                   station_height_from_reference, cloud_factor, radiation_error)

IST = timezone(timedelta(hours=5, minutes=30))


def test_sea_level_round_trip():
    p_sl = sea_level_pressure(968.8, 250.0, 35.0)
    assert 995 < p_sl < 1002
    h = station_height_from_reference(968.8, p_sl, 35.0)
    assert abs(h - 250.0) < 1.0


def test_real_log_height_is_plausible_for_patiala():
    # logged values: station 968.8 hPa, API sea-level 1004 hPa, outdoor 41.49 C  (Patiala is ~250 m)
    h = station_height_from_reference(968.8, 1004.0, 41.49)
    assert 250 < h < 400


def test_sun_geometry_and_haurwitz():
    noon = datetime(2026, 6, 12, 12, 30, tzinfo=IST).timestamp()
    el = solar_elevation(noon, 30.34, 76.39)
    assert math.degrees(el) > 75
    assert 900 < haurwitz_ghi(el) < 1100
    midnight = datetime(2026, 6, 12, 0, 30, tzinfo=IST).timestamp()
    assert haurwitz_ghi(solar_elevation(midnight, 30.34, 76.39)) == 0.0
    assert global_irradiance(noon, 30.34, 76.39, 100) < 0.3 * global_irradiance(noon, 30.34, 76.39, 0)


def test_cloud_and_radiation_terms():
    assert cloud_factor(None) == 1.0 and cloud_factor(0) == 1.0
    assert math.isclose(cloud_factor(100), 0.25)
    assert radiation_error(1000, 0, 0.001) == 1.0
    assert radiation_error(1000, 2, 0.001) == 0.5
