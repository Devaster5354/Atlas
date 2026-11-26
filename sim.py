"""Ground-truth simulator for the Atlas twin (hot-season Patiala day).

It produces firmware-format packets *and* the hidden truth, so estimators can
be scored objectively.  It is a test bench, not evidence about real hardware:
every physical coefficient below is an assumption, labelled as such in the
paper.  Environments:

* ``ac``   - the sensor sits in an air-conditioned room (thermostat limit cycle,
             heat leak towards the outdoor temperature, boot self-heating).
* ``open`` - the sensor is outdoors / well ventilated, with a self-heating
             bias and an unshielded radiation error.

Events (``Event(kind, t0, dur, mag)``): ac_outage, storm, pollution, spike
(mag = per-sample probability), stuck, drift (mag = degC/h), bias_step (mag = degC),
api_offline.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterator, List, Optional, Tuple

import numpy as np

from atmos import cloud_factor, haurwitz_ghi, sea_level_pressure, solar_elevation

IST = timezone(timedelta(hours=5, minutes=30))
TS0 = datetime(2026, 6, 12, 9, 0, 0, tzinfo=IST).timestamp()
LAT, LON, HEIGHT = 30.34, 76.39, 250.0


@dataclass
class Event:
    kind: str
    t0: float            # s from start
    dur: float = 0.0     # s (0 = persists to the end for ramps)
    mag: float = 1.0

    def active(self, t: float) -> bool:
        return self.t0 <= t < self.t0 + (self.dur if self.dur > 0 else 1e12)


@dataclass
class Scenario:
    env: str = "ac"                      # "ac" | "open"
    duration_s: float = 6 * 3600.0
    dt: float = 2.0
    seed: int = 0
    events: List[Event] = field(default_factory=list)
    # physical assumptions (documented, overridable)
    self_heat_c: Optional[float] = None  # drawn U(1,3) from the seed when None
    kappa_true: float = 0.0012           # degC per W/m^2 at calm wind (twin prior: 0.0010)
    rh_coeff_true: float = 0.006         # AQ humidity sensitivity (twin prior: 0.005)
    api_bias_sd: float = 0.7             # degC, regional-vs-local bias of the reference
    api_period_s: float = 600.0          # firmware fetch period
    boot_transient_c: float = 0.8        # exponential boot self-heating (tau 420 s)
    firmware_zero_on_offline: bool = True
    out_shift_c: float = 0.0             # shifts the outdoor temperature (milder weather -> smaller indoor/outdoor offset)


def _ou(rng, n, dt, tau, sd):
    a = math.exp(-dt / tau)
    s = sd * math.sqrt(1 - a * a)
    x = np.empty(n)
    x[0] = rng.normal(0, sd)
    for i in range(1, n):
        x[i] = a * x[i - 1] + rng.normal(0, s)
    return x


def simulate(sc: Scenario) -> Tuple[List[Dict], List[Dict]]:
    rng = np.random.default_rng(sc.seed)
    n = int(sc.duration_s / sc.dt)
    dt = sc.dt
    t_arr = np.arange(n) * dt

    # ---- outdoor truth -----------------------------------------------------------
    hour = 9.0 + t_arr / 3600.0
    t_out = 34.5 + sc.out_shift_c + 7.0 * np.sin(2 * math.pi * (hour - 9.0) / 24.0) + _ou(rng, n, dt, 3600.0, 0.5)
    rh_out = np.clip(60.0 - 2.2 * (t_out - 30.0) + _ou(rng, n, dt, 3600.0, 3.0), 8.0, 95.0)
    wind = np.clip(2.5 + _ou(rng, n, dt, 1800.0, 1.0), 0.0, 9.0)
    cloud_pct = float(rng.uniform(0, 40))
    ghi = np.array([haurwitz_ghi(solar_elevation(TS0 + t, LAT, LON)) for t in t_arr[::15]])
    ghi = np.interp(t_arr, t_arr[::15], ghi) * cloud_factor(cloud_pct)
    # synoptic variability modelled as an integrated Ornstein-Uhlenbeck *rate* (smooth at 20-min scale):
    # rate sd 0.3 hPa/h, correlation time 3 h  -> 3-h change sd ~ 0.8 hPa (assumption, tropics-like)
    rate = _ou(rng, n, dt, 10800.0, 0.3 / 3600.0)
    p_syn = np.cumsum(rate) * dt
    p_sl = 1001.0 + 1.0 * np.cos(2 * math.pi * (hour - 10.0) / 12.0) + p_syn
    storm = [e for e in sc.events if e.kind == "storm"]
    for e in storm:
        # mag = total fall in hPa over `dur` seconds (default 3 h), then hold
        dur = e.dur if e.dur > 0 else 10800.0
        ramp = np.clip((t_arr - e.t0) / dur, 0.0, 1.0)
        p_sl = p_sl - e.mag * ramp

    # ---- instrument / reference parameters ----------------------------------------------
    self_heat = sc.self_heat_c if sc.self_heat_c is not None else float(rng.uniform(1.0, 3.0))
    api_bias_t = float(rng.normal(0, sc.api_bias_sd))
    api_bias_p = float(rng.normal(0, 1.0))
    p_bias = float(rng.normal(0, 0.6))                      # BMP280 absolute accuracy ~ +-1 hPa
    t_set = float(rng.uniform(22.5, 24.5))
    aq_base0 = float(rng.uniform(1800, 2400))
    rh_room = float(rng.uniform(40, 55))
    tau_sensor = 120.0

    # ---- thermal state --------------------------------------------------------------------
    t_room = t_set
    cooling = False
    ac_cfg = dict(deadband=0.5, p_cool=0.9 / 60.0, tau_leak=5400.0)
    sensor_state = None
    drift_ev = [e for e in sc.events if e.kind == "drift"]
    step_ev = [e for e in sc.events if e.kind == "bias_step"]
    outages = [e for e in sc.events if e.kind == "ac_outage"]
    pollution = [e for e in sc.events if e.kind == "pollution"]
    spikes = [e for e in sc.events if e.kind == "spike"]
    stucks = [e for e in sc.events if e.kind == "stuck"]
    offline = [e for e in sc.events if e.kind == "api_offline"]

    packets: List[Dict] = []
    truths: List[Dict] = []
    api = None
    held: Optional[Tuple[float, float, float]] = None   # frozen (temp, pressure, aq) during a stuck fault
    last_aq_ma: List[float] = []
    for i in range(n):
        t = t_arr[i]
        # -- reference (API) refresh every api_period_s, held in between ------------------
        if api is None or (t % sc.api_period_s) < dt:
            api = (t_out[i] + api_bias_t + rng.normal(0, 0.2), rh_out[i] + rng.normal(0, 2.0),
                   p_sl[i] + api_bias_p + rng.normal(0, 0.1), wind[i], cloud_pct)
        # -- physical temperature at the sensor ---------------------------------------------
        if sc.env == "ac":
            outage = any(e.active(t) for e in outages)
            leak = (t_out[i] - t_room) / ac_cfg["tau_leak"]
            if outage:
                cooling = False
                cool = 0.0
            else:
                if cooling and t_room <= t_set - ac_cfg["deadband"]:
                    cooling = False
                elif (not cooling) and t_room >= t_set + ac_cfg["deadband"]:
                    cooling = True
                cool = ac_cfg["p_cool"] if cooling else 0.0
            t_room += (leak - cool) * dt
            t_true = t_room                               # what the twin should report
            heat_env = t_room
        else:
            t_true = t_out[i]
            heat_env = t_out[i]
        if sensor_state is None:
            sensor_state = heat_env
        sensor_state += (heat_env - sensor_state) * (1 - math.exp(-dt / tau_sensor))
        rad = sc.kappa_true * ghi[i] / (1 + wind[i] / 2.0) if sc.env == "open" else 0.0
        boot = sc.boot_transient_c * math.exp(-t / 420.0)
        drift = sum(e.mag * (t - e.t0) / 3600.0 for e in drift_ev if t >= e.t0)
        drift += sum(e.mag for e in step_ev if t >= e.t0)
        t_meas = sensor_state + self_heat + rad + boot + drift + rng.normal(0, 0.03)

        # -- pressure ----------------------------------------------------------------------------------
        t_col = t_out[i]
        p_station = p_sl[i] / math.exp(9.80665 * HEIGHT / (287.05 * (t_col + 273.15 + 0.5 * 0.0065 * HEIGHT)))
        p_meas = p_station + p_bias + rng.normal(0, 0.03)

        # -- air quality ---------------------------------------------------------------------------------
        rh_eff = rh_room if sc.env == "ac" else rh_out[i]
        base = aq_base0 * (1 + sc.rh_coeff_true * (rh_eff - 50.0)) + 60.0 * math.exp(-t / 1500.0)
        ev = 0.0
        for e in pollution:
            if t >= e.t0:
                dur = e.dur if e.dur > 0 else 900.0
                rise = 1 - math.exp(-(t - e.t0) / 120.0)
                fall = math.exp(-max(0.0, t - e.t0 - dur) / 300.0) if t > e.t0 + dur else 1.0
                ev += e.mag * aq_base0 * rise * fall
        aq_raw = base + ev + rng.normal(0, 45.0)
        last_aq_ma.append(aq_raw)
        if len(last_aq_ma) > 10:
            last_aq_ma.pop(0)
        aq_meas = sum(last_aq_ma) / len(last_aq_ma)

        # -- sensor faults ---------------------------------------------------------------------------------
        spike_now = False
        for e in spikes:
            if e.active(t) and rng.random() < e.mag:       # mag = per-sample probability
                spike_now = True
                sgn = 1 if rng.random() < 0.5 else -1
                t_meas += sgn * rng.uniform(3, 10)
                p_meas += sgn * rng.uniform(5, 20)
                aq_meas += sgn * rng.uniform(300, 900)
        fault_stuck = any(e.active(t) for e in stucks)
        t_q, p_q, aq_q = round(t_meas, 2), round(p_meas, 2), float(int(aq_meas))
        if fault_stuck:
            if held is None:
                held = (t_q, p_q, aq_q)
            t_q, p_q, aq_q = held
        else:
            held = None

        api_off = any(e.active(t) for e in offline)
        if api_off and sc.firmware_zero_on_offline:
            ext = (0.0, 0.0, 0.0)
        else:
            ext = (round(api[0], 2), round(api[1], 2), round(api[2], 2))
        packets.append({
            "temp": t_q, "pressure": p_q, "aq": aq_q,
            "ext_temp": ext[0], "ext_hum": ext[1], "ext_press": ext[2],
            "alt": 0.0, "cond": 0, "ts": TS0 + t,
            "ext_wind": api[3] if not api_off else None, "ext_clouds": api[4] if not api_off else None,
        })
        truths.append({
            "t": t, "t_true": t_true, "t_out": t_out[i], "p_sl": p_sl[i], "ghi": ghi[i],
            "ac_outage": any(e.active(t) for e in outages), "storm": any(e.active(t) or (t > e.t0) for e in storm),
            "pollution": ev > 0.05 * aq_base0, "fault_stuck": fault_stuck,
            "fault_spike": spike_now, "fault_drift": drift > 0.3,
            "api_off": api_off, "self_heat": self_heat, "api_bias": api_bias_t,
        })
    return packets, truths


def demo_stream(seed: int = 0, env: str = "ac", duration_s: float = 6 * 3600.0) -> Iterator[Tuple[Dict, Dict]]:
    """Endless iterator for the dashboard demo: one scenario after another with a new seed each time.
    The first packet of every later scenario carries ``new_run=True`` so that Atlas starts afresh."""
    ev = [Event("ac_outage", 2.2 * 3600, 1500), Event("pollution", 3.2 * 3600, 900, 0.18),
          Event("storm", 4.0 * 3600, 0, 7.0)] if env == "ac" else [Event("pollution", 3.2 * 3600, 900, 0.18)]
    first = True
    while True:
        pk, tr = simulate(Scenario(env=env, seed=seed, events=ev, duration_s=duration_s))
        for k, (a, b) in enumerate(zip(pk, tr)):
            if k == 0 and not first:
                a = {**a, "new_run": True}
            yield a, b
        first = False
        seed += 1
