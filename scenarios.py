"""What-if / fault injection applied to a live (or replayed) packet stream.

Modes: Heatwave, Storm and Pollution Spike, plus the cases that matter for an
air-conditioned deployment: AC switched off, sensor spikes, a frozen sensor and an
API outage.  Rates are expressed per minute of *packet time*, so the same injector
works live, in replay and in sped-up demos.
"""
from __future__ import annotations

import math
import random
from typing import Dict, Optional

MODES = ["None", "Heatwave", "Storm", "Pollution Spike", "AC off", "Sensor spikes", "Sensor frozen", "API offline"]


class Injector:
    def __init__(self, seed: int = 0):
        self.mode = "None"
        self.t_start: Optional[float] = None
        self.last_ts: Optional[float] = None
        self.dT = 0.0
        self.dP = 0.0
        self.dAQ = 0.0
        self.frozen: Optional[Dict] = None
        self.rng = random.Random(seed)

    def set_mode(self, mode: str) -> None:
        if mode != self.mode:
            self.mode = mode
            self.t_start = None
            self.frozen = None

    def apply(self, p: Dict) -> Dict:
        ts = p.get("ts")
        if ts is None:
            return p
        if self.t_start is None:
            self.t_start = ts
        dt_min = 0.0 if self.last_ts is None else max(0.0, (ts - self.last_ts) / 60.0)
        self.last_ts = ts
        out = dict(p)
        m = self.mode
        if m == "Heatwave":
            self.dT = min(8.0, self.dT + 0.30 * dt_min)
            self.dAQ = min(150.0, self.dAQ + 5.0 * dt_min)
        elif m == "Storm":
            self.dP = max(-15.0, self.dP - 0.25 * dt_min)
        elif m == "Pollution Spike":
            self.dAQ = min(700.0, self.dAQ + 40.0 * dt_min)
        elif m == "AC off":
            ext = p.get("ext_temp")
            if ext:                                    # relax towards the outdoor temperature, tau = 20 min
                self.dT += ((ext - p["temp"]) - self.dT) * (1 - math.exp(-dt_min / 20.0))
        else:                                          # decay every offset back to zero
            k = math.exp(-dt_min / 3.0)
            self.dT *= k
            self.dP *= k
            self.dAQ *= k
        out["temp"] = round(p["temp"] + self.dT, 2)
        out["pressure"] = round(p["pressure"] + self.dP, 2)
        out["aq"] = float(int(p["aq"] + self.dAQ))
        if m == "Sensor spikes" and self.rng.random() < 0.06:
            s = self.rng.choice((-1, 1))
            out["temp"] += s * self.rng.uniform(3, 10)
            out["pressure"] += s * self.rng.uniform(5, 20)
        if m == "Sensor frozen":
            if self.frozen is None:
                self.frozen = {k: out[k] for k in ("temp", "pressure", "aq")}
            out.update(self.frozen)
        if m == "API offline":
            out.update(ext_temp=0.0, ext_hum=0.0, ext_press=0.0, ext_wind=None, ext_clouds=None)
        return out
