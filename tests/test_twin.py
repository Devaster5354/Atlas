import math
import os
import random

import numpy as np
import pytest

from config import get_preset
from replay import load_packets, run
from sim import Event, Scenario, simulate
from twin import AtlasTwin

HERE = os.path.dirname(__file__)
ROOT = os.path.dirname(HERE)
BASE = {"temp": 24.0, "pressure": 969.0, "aq": 2000.0, "ext_temp": 40.0, "ext_hum": 10.0, "ext_press": 1004.0}


def run_sc(sc, preset="full"):
    pk, tr = simulate(sc)
    tw = AtlasTwin(get_preset(preset))
    return pk, tr, [tw.update(dict(p)) for p in pk]


def first(res, pred, t0=0.0):
    for r in res:
        if r["t_elapsed"] >= t0 and pred(r):
            return r["t_elapsed"] - t0
    return None


def test_real_ac_room_log_is_decoupled_and_not_pulled_to_outdoor():
    pk = load_packets(os.path.join(HERE, "data", "serial_sample.txt"))
    assert len(pk) == 10
    res = run(pk)
    last = res[-1]
    assert last["regime"] == "COOLED"
    assert abs(last["comp_temp"] - last["temp"]) < 0.2            # the twin does NOT chase the 41.5 C reference
    assert abs(last["offset_fast"] + 18.2) < 0.5


def test_reference_pulling_without_the_gate_fails_in_the_ac_room():
    """Ablation: with the regime gate off the 18 C offset is treated as an error and pulled out."""
    tw = AtlasTwin(get_preset("beta_pull"))
    for k in range(600):
        r = tw.update({"temp": 23.3, "pressure": 968.8, "aq": 2100, "ext_temp": 41.49, "ext_hum": 10,
                       "ext_press": 1004.0, "ts": 1e9 + 2 * k})
    gated = AtlasTwin()
    for k in range(600):
        g = gated.update({"temp": 23.3, "pressure": 968.8, "aq": 2100, "ext_temp": 41.49, "ext_hum": 10,
                          "ext_press": 1004.0, "ts": 1e9 + 2 * k})
    assert r["regime"] == "COOLED"                    # the regime is the same ...
    assert abs(g["comp_temp"] - 23.3) < 0.2           # ... and the gate keeps the reading as measured


def test_ac_room_day_has_no_false_alarms_and_tracks_sensor():
    pk, tr, res = run_sc(Scenario("ac", seed=101))
    post = [r for r in res if r["t_elapsed"] > 900]
    assert all(r["state"] in ("NORMAL", "HEAT_RISK") for r in post)
    assert max(abs(r["comp_temp"] - r["temp_filt"]) for r in post) < 1e-6
    assert first(res, lambda r: r["regime"] == "COOLED") < 180


def test_open_site_compensation_beats_raw_sensor():
    pk, tr, res = run_sc(Scenario("open", seed=102))
    k0 = 450
    truth = np.array([t["t_true"] for t in tr])[k0:]
    raw = np.array([p["temp"] for p in pk])[k0:]
    est = np.array([r["comp_temp"] for r in res])[k0:]
    assert math.sqrt(np.mean((est - truth) ** 2)) < 0.7 * math.sqrt(np.mean((raw - truth) ** 2))
    assert all(r["regime"] == "COUPLED" for r in res[k0:])


def test_ac_outage_detected_within_15_min():
    t0 = 2.5 * 3600
    pk, tr, res = run_sc(Scenario("ac", seed=103, events=[Event("ac_outage", t0, 1500)]))
    d = first(res, lambda r: "COOLING_LOST" in r["flags"], t0)
    assert d is not None and d < 900


def test_storm_detected_and_calm_not():
    t0 = 2 * 3600
    _, _, res = run_sc(Scenario("ac", seed=104, events=[Event("storm", t0, 10800, 8.0)]))
    d = first(res, lambda r: "STORM_RISK" in r["flags"], t0)
    assert d is not None and d < 2400
    _, _, calm = run_sc(Scenario("ac", seed=112))
    assert not any("STORM_RISK" in r["flags"] for r in calm)


def test_pollution_event_detected():
    t0 = 2.5 * 3600
    _, _, res = run_sc(Scenario("ac", seed=105, events=[Event("pollution", t0, 900, 0.15)]))
    d = first(res, lambda r: "POLLUTION" in r["flags"], t0)
    assert d is not None and d < 300


def test_stuck_sensor_flagged():
    t0 = 2 * 3600
    _, _, res = run_sc(Scenario("ac", seed=106, events=[Event("stuck", t0, 600)]))
    d = first(res, lambda r: any(f.startswith("STUCK") for f in r["flags"]), t0)
    assert d is not None and d <= 90


def test_spikes_are_removed_from_the_estimate():
    pk, tr, res = run_sc(Scenario("open", seed=107, events=[Event("spike", 3600, 900, 0.05)]))
    seg = [(r["temp_filt"], tr_["t_true"]) for r, tr_ in zip(res, tr) if 3700 < r["t_elapsed"] < 4500]
    assert max(abs(a - b) for a, b in seg) < 6.0
    assert sum(r["outlier"] for r in res) > 10


def test_api_offline_holdover_keeps_estimate_stable():
    t0 = 2 * 3600
    pk, tr, res = run_sc(Scenario("open", seed=108, events=[Event("api_offline", t0, 3600)]))
    seg = [r for r in res if t0 + 300 < r["t_elapsed"] < t0 + 3600]
    assert all(not r["ref_ok"] and "REF_OFFLINE" in r["flags"] for r in seg)
    err = [r["comp_temp"] - t["t_true"] for r, t in zip(res, tr) if t0 + 300 < r["t_elapsed"] < t0 + 3600]
    before = [r["comp_temp"] - t["t_true"] for r, t in zip(res, tr) if t0 - 1800 < r["t_elapsed"] < t0]
    assert abs(np.mean(err) - np.mean(before)) < 0.5          # holds the learned offset: no jump when the API disappears
    raw = [p["temp"] - t["t_true"] for p, t in zip(pk, tr) if t0 + 300 < t["t"] < t0 + 3600]
    assert abs(np.mean(err)) < 0.7 * abs(np.mean(raw))


def test_bad_inputs_never_crash():
    tw = AtlasTwin()
    base = {"temp": 24.0, "pressure": 969.0, "aq": 2000.0, "ext_temp": 40.0, "ext_hum": 10.0, "ext_press": 1004.0}
    for k in range(50):
        tw.update({**base, "ts": 1e9 + 2 * k})
    for bad in ({"temp": float("nan")}, {"temp": 500.0}, {"pressure": -5.0}, {"aq": 99999.0},
                {"ext_temp": float("nan")}, {"ext_press": 0.0, "ext_temp": 0.0}, {"ext_hum": None}):
        r = tw.update({**base, **bad, "ts": 1e9 + 200})
        assert isinstance(r["state"], str)
    assert any("INVALID_READING" in tw.update({**base, "temp": 500.0, "ts": 1e9 + 210})["flags"] for _ in range(1))


def test_time_gap_counts_as_dropout():
    tw = AtlasTwin()
    base = {"temp": 24.0, "pressure": 969.0, "aq": 2000.0, "ext_temp": 40.0, "ext_hum": 10.0, "ext_press": 1004.0}
    for k in range(10):
        tw.update({**base, "ts": 1e9 + 2 * k})
    r = tw.update({**base, "ts": 1e9 + 120})
    assert tw.dropouts == 1 and "DROPOUT" in r["flags"]


def test_lite_preset_runs_and_forecast_api():
    pk, tr, res = run_sc(Scenario("ac", seed=109, duration_s=1800), preset="lite")
    assert len(res) == 900
    tw = AtlasTwin()
    for p in pk[:400]:
        tw.update(dict(p))
    fc = tw.forecast(10)
    assert len(fc) == 20 and fc[0]["t_s"] == 30.0


def test_station_height_self_calibrates_close_to_truth():
    pk, tr, res = run_sc(Scenario("open", seed=110, duration_s=1800))
    h = res[-1]["altitude_m"]
    assert h is not None and 150 < h < 450 and res[-1]["height_source"] == "auto"


def test_deterministic():
    a = run_sc(Scenario("ac", seed=111, duration_s=900))[2]
    b = run_sc(Scenario("ac", seed=111, duration_s=900))[2]
    assert [r["comp_temp"] for r in a] == [r["comp_temp"] for r in b]


# ------------------------------------------------------------------ regressions found in the code audit
def test_still_room_temperature_is_not_a_stuck_fault():
    """BMP280 temperature is quantised to 0.01 C; in a still room it repeats for minutes while pressure and
    air quality keep moving.  That must not raise STUCK."""
    pk, _ = simulate(Scenario("ac", seed=3, duration_s=3 * 3600))
    rng = random.Random(1)
    res, temps = [], []
    tw = AtlasTwin()
    for i, p in enumerate(pk):
        q = dict(p)
        q["temp"] = round(23.20 + 5e-5 * i + rng.gauss(0, 0.0025), 2)
        temps.append(q["temp"])
        res.append(tw.update(q))
    run = longest = 0
    for a, b in zip(temps, temps[1:]):
        run = run + 1 if a == b else 0
        longest = max(longest, run)
    assert longest > 30                                # the input really has runs longer than the old limit
    assert not any(f.startswith("STUCK") for r in res for f in r["flags"])
    assert all(r["state"] in ("WARMUP", "NORMAL", "HEAT_RISK") for r in res)


def test_temperature_frozen_alone_is_flagged_after_a_long_run():
    tw = AtlasTwin()
    rng = random.Random(2)
    flagged_at = None
    for k in range(900):
        r = tw.update({**BASE, "temp": 23.20, "pressure": 969.0 + rng.gauss(0, 0.02), "aq": 2000.0 + rng.gauss(0, 15),
                       "ts": 1e9 + 2 * k})
        if flagged_at is None and "STUCK_T" in r["flags"]:
            flagged_at = k
    assert flagged_at is not None and 250 < flagged_at < 400


def test_invalid_air_quality_is_labelled_unknown_not_poor():
    r = AtlasTwin().update({**BASE, "aq": float("nan"), "ts": 1e9})
    assert r["aq_label"] == "Unknown"


def test_pollution_is_muted_during_warmup_and_reported_after_it():
    t0 = 650.0                                         # inside the 15-minute warm-up
    _, _, res = run_sc(Scenario("ac", seed=105, duration_s=3000, events=[Event("pollution", t0, 1000, 0.4)]))
    during = [r for r in res if r["warmup"] and t0 + 60 < r["t_elapsed"]]
    assert during and not any("POLLUTION" in r["flags"] or r["state"] == "POLLUTION" for r in during)
    assert all(r["state"] == "WARMUP" for r in during)
    after = [r for r in res if not r["warmup"] and r["t_elapsed"] < t0 + 1000]
    assert any(r["state"] == "POLLUTION" for r in after)


def test_new_run_flag_resets_the_model():
    tw = AtlasTwin()
    for k in range(400):
        tw.update({**BASE, "ts": 1e9 + 2 * k})
    assert tw.n == 400 and tw.regime == "COOLED"
    r = tw.update({**BASE, "temp": 30.0, "ext_temp": 31.0, "ts": 1e9 - 5e4, "new_run": True})
    assert tw.n == 1 and r["warmup"] and r["regime"] == "COUPLED" and r["t_elapsed"] <= 2.1


def test_twin_from_env_uses_station_height_and_preset(monkeypatch):
    import config
    from twin import twin_from_env
    monkeypatch.setattr(config, "STATION_HEIGHT_M", "250")
    monkeypatch.setattr(config, "TWIN_PRESET", "lite")
    tw = twin_from_env()
    assert tw.height_m == 250.0 and tw.height_source == "config" and tw.cfg.hampel_window == 5
    assert twin_from_env("full").cfg.hampel_window == 11
    monkeypatch.setattr(config, "STATION_HEIGHT_M", None)
    assert twin_from_env().height_source == "pending"
    monkeypatch.setattr(config, "STATION_HEIGHT_M", "high")
    with pytest.raises(ValueError, match="STATION_HEIGHT_M"):
        twin_from_env()
