import math
import random

import numpy as np

from filters import (Cusum, EMA, Hampel, HoltDamped, Kalman1D, SlidingQuantile, WindowSlope)


def test_hampel_rejects_isolated_spike_but_accepts_level_shift():
    h = Hampel(11, 3.0, floor=0.05)
    out = [h.update(20.0 + 0.01 * (i % 3))[1] for i in range(30)]
    assert not any(out)
    v, flagged = h.update(35.0)
    assert flagged and abs(v - 20.0) < 0.1
    # a genuine step is flagged only for roughly half a window, then accepted
    flags = [h.update(25.0)[1] for _ in range(20)]
    assert flags[0] and not flags[-1]
    assert sum(flags) <= 7


def test_hampel_floor_prevents_false_alarms_on_quantised_flat_signal():
    h = Hampel(11, 3.0, floor=0.05)
    for _ in range(20):
        h.update(23.30)
    assert h.update(23.31)[1] is False


def test_kalman_converges_and_skips_missing():
    k = Kalman1D(1e-5, 1e-2)
    rnd = random.Random(1)
    est = [k.update(10 + rnd.gauss(0, 0.1)) for _ in range(500)]
    assert abs(est[-1] - 10) < 0.05
    before = k.x
    k.update(1e6, missing=True)
    assert k.x == before


def test_window_slope_matches_polyfit_and_survives_refresh():
    rnd = np.random.default_rng(0)
    y = 1000 + np.cumsum(rnd.normal(0, 0.05, 3000))
    ws = WindowSlope(50, refresh=100)
    for i, v in enumerate(y):
        s = ws.update(v)
        if i >= 49 and i % 97 == 0:
            ref = np.polyfit(np.arange(50), y[i - 49:i + 1], 1)[0]
            assert abs(s - ref) < 1e-9


def test_sliding_quantile_matches_numpy():
    rnd = np.random.default_rng(3)
    x = rnd.normal(size=500)
    sq = SlidingQuantile(100)
    for i, v in enumerate(x):
        sq.update(v)
    assert abs(sq.quantile(0.1) - np.quantile(x[-100:], 0.1)) < 1e-9
    assert abs(sq.quantile(0.5) - np.quantile(x[-100:], 0.5)) < 1e-9


def test_cusum_detects_shift_and_ignores_noise():
    c = Cusum(0.5, 5.0)
    rnd = random.Random(2)
    alarms = 0
    for _ in range(40000):                      # in control: two-sided ARL0 for k=0.5, h=5 is about 465 samples
        if any(c.update(rnd.gauss(0, 1))):
            alarms += 1
            c.reset()
    assert 60 <= alarms <= 120
    c.reset()
    hits = [c.update(2.0)[0] for _ in range(10)]
    assert any(hits) and hits.index(True) <= 4


def test_holt_forecasts_linear_trend():
    h = HoltDamped(0.3, 0.2, 1.0)
    for i in range(200):
        h.update(0.1 * i)
    assert abs(h.forecast(10) - 0.1 * 209) < 0.2


def test_ema_alpha_from_tau():
    a = EMA.alpha_from_tau(2.0, 2.0)
    assert math.isclose(a, 1 - math.exp(-1))
