from itertools import islice

import numpy as np

from scenarios import Injector
from sim import Event, Scenario, demo_stream, simulate


def test_simulator_is_reproducible_and_firmware_shaped():
    a, ta = simulate(Scenario("ac", seed=5, duration_s=600))
    b, _ = simulate(Scenario("ac", seed=5, duration_s=600))
    assert a == b
    assert set(("temp", "pressure", "aq", "ext_temp", "ext_hum", "ext_press", "ts")) <= set(a[0])
    assert len(a) == 300 and abs(a[1]["ts"] - a[0]["ts"] - 2.0) < 1e-9


def test_simulator_ac_room_is_decoupled_from_outdoor():
    pk, tr = simulate(Scenario("ac", seed=1, duration_s=3600))
    t = np.array([p["temp"] for p in pk]); ext = np.array([p["ext_temp"] for p in pk])
    assert ext.mean() - t.mean() > 8


def test_event_effects():
    pk, tr = simulate(Scenario("ac", seed=2, duration_s=3600, events=[Event("api_offline", 600, 600), Event("stuck", 1800, 300)]))
    assert pk[400]["ext_temp"] == 0.0
    assert pk[1000]["temp"] == pk[1001]["temp"] == pk[1049]["temp"]


def test_injector_modes():
    inj = Injector()
    base = {"temp": 24.0, "pressure": 969.0, "aq": 2000.0, "ext_temp": 40.0, "ext_hum": 10.0, "ext_press": 1004.0}
    inj.set_mode("Heatwave")
    for k in range(60):
        out = inj.apply({**base, "ts": 1e9 + 2 * k})
    assert out["temp"] > base["temp"] + 0.3
    inj.set_mode("API offline")
    assert inj.apply({**base, "ts": 1e9 + 200})["ext_temp"] == 0.0
    inj.set_mode("Sensor frozen")
    a = inj.apply({**base, "ts": 1e9 + 300}); b = inj.apply({**base, "temp": 30.0, "ts": 1e9 + 302})
    assert a["temp"] == b["temp"]


def test_demo_stream_marks_the_start_of_every_new_run():
    pk = [p for p, _ in islice(demo_stream(seed=0, env="open", duration_s=60), 100)]
    flags = [bool(p.get("new_run")) for p in pk]
    assert not flags[0] and flags[30] and flags[60] and sum(flags) == 3
    assert pk[30]["ts"] == pk[0]["ts"]               # the clock restarts with the scenario
