"""Simulation benchmark for the Atlas twin.

Usage:  python benchmark.py --seeds 20 --out out/results.json [--tune]

Protocol: hyper-parameters were tuned on seeds 0-9 (``--tune``); the numbers
reported in the paper use disjoint seeds 100+.  The scenario generator is our
own (sim.py), so the benchmark ranks configurations against known ground truth;
it is not a measurement of absolute accuracy on real hardware.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from typing import Callable, Dict, List

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from config import PRESETS, get_preset  # noqa: E402
from sim import Event, Scenario, simulate  # noqa: E402
from twin import AtlasTwin  # noqa: E402

WARM_S = 900.0


# ---------------------------------------------------------------- system wrappers
def run_system(name: str, packets: List[Dict]) -> Dict[str, List]:
    """Return per-sample dict of lists: temp, state, flags."""
    temp, state, flags, outl, regime = [], [], [], [], []
    if name == "raw":
        for p in packets:
            temp.append(p["temp"]); state.append("NORMAL"); flags.append([]); outl.append(False)
    else:
        tw = AtlasTwin(get_preset(name))
        for p in packets:
            r = tw.update(dict(p))
            temp.append(r["comp_temp"]); state.append(r["state"]); flags.append(r["flags"]); outl.append(r["outlier"])
            regime.append(r["regime"])
    return {"temp": temp, "state": state, "flags": flags, "outlier": outl, "regime": regime}


def rmse(est: List[float], truth: List[float], t0: float, dt: float, mask=None) -> float:
    k0 = int(t0 / dt)
    e = np.array(est[k0:]) - np.array(truth[k0:])
    if mask is not None:
        e = e[np.array(mask[k0:], dtype=bool)]
    return float(np.sqrt(np.mean(e ** 2))) if len(e) else float("nan")


def alarm_series(out: Dict, kind: str) -> np.ndarray:
    """Boolean per-sample alarm for an event kind."""
    st, fl = out["state"], out["flags"]
    key = {"storm": ("STORM_RISK",), "pollution": ("POLLUTION",), "ac_outage": ("COOLING_LOST",),
           "drift": ("OFFSET_DRIFT", "ANOMALY"), "step": ("ANOMALY",), "stuck": ("STUCK",), "any": ()}[kind]
    if kind == "any":      # HEAT_RISK is a threshold advisory, not an anomaly: excluded from false alarms
        return np.array([s not in ("NORMAL", "WARMUP", "HEAT_RISK") for s in st])
    return np.array([any(f.startswith(k) for f in f_ for k in key) for f_ in fl])


def event_metrics(out: Dict, truths: List[Dict], kind: str, t0: float, dur: float,
                  dt: float, window: float) -> Dict:
    a = alarm_series(out, kind)
    k0 = int(t0 / dt)
    pre = a[max(0, k0 - int(300 / dt)):k0]
    masked = bool(len(pre) and pre.any())
    k1 = min(len(a), k0 + int(window / dt))
    seg = a[k0:k1]
    hit = bool(seg.any()) and not masked
    delay = float(np.argmax(seg) * dt) if hit else float("nan")
    return {"hit": hit, "delay_s": delay, "masked": masked}


def false_alarm_rate(out: Dict, dt: float, quiet_mask: np.ndarray) -> Dict:
    """Fraction of quiet time (post warm-up) in a non-NORMAL state and alarms/day."""
    a = alarm_series(out, "any")
    k0 = int(WARM_S / dt)
    a = a[k0:]
    q = quiet_mask[k0:]
    frac = float((a & q).sum() / max(1, q.sum()))
    onsets = int(((a[1:] & ~a[:-1]) & q[1:]).sum())
    days = q.sum() * dt / 86400.0
    return {"frac": frac, "per_day": onsets / days if days else float("nan")}


# ---------------------------------------------------------------- scenario jobs
def job(args):
    kind, seed, systems = args
    rng = np.random.default_rng(seed + 7919)
    dt = 2.0
    res: Dict = {"kind": kind, "seed": seed, "systems": {}}
    if kind == "ac_normal":
        sc = Scenario("ac", seed=seed)
    elif kind == "open_normal":
        sc = Scenario("open", seed=seed)
    elif kind in ("ac_s6", "ac_s12"):
        sc = Scenario("ac", seed=seed, out_shift_c=-6.0 if kind == "ac_s6" else -12.0)
    elif kind == "ac_outage":
        t0 = float(rng.uniform(2.0, 3.0) * 3600)
        sc = Scenario("ac", seed=seed, events=[Event("ac_outage", t0, 1500)])
    elif kind == "storm_severe":
        t0 = float(rng.uniform(1.5, 2.5) * 3600)
        sc = Scenario("ac", seed=seed, events=[Event("storm", t0, 10800, 8.0)], duration_s=6 * 3600)
    elif kind == "storm_moderate":
        t0 = float(rng.uniform(1.5, 2.5) * 3600)
        sc = Scenario("ac", seed=seed, events=[Event("storm", t0, 10800, 5.0)], duration_s=6 * 3600)
    elif kind == "pollution":
        t0 = float(rng.uniform(2.0, 3.0) * 3600)
        sc = Scenario("ac", seed=seed, events=[Event("pollution", t0, 900, 0.15)])
    elif kind == "stuck":
        t0 = float(rng.uniform(2.0, 3.0) * 3600)
        sc = Scenario("ac", seed=seed, events=[Event("stuck", t0, 900)])
    elif kind == "spikes":
        t0 = float(rng.uniform(2.0, 3.0) * 3600)
        sc = Scenario("open", seed=seed, events=[Event("spike", t0, 600, 0.05)])
    elif kind == "drift":
        t0 = float(rng.uniform(1.5, 2.0) * 3600)
        sc = Scenario("open", seed=seed, events=[Event("drift", t0, 0, 0.5)], duration_s=8 * 3600)
    elif kind == "bias_step":
        t0 = float(rng.uniform(2.0, 3.0) * 3600)
        sc = Scenario("open", seed=seed, events=[Event("bias_step", t0, 0, 2.0)])
    elif kind == "api_offline":
        t0 = float(rng.uniform(2.0, 3.0) * 3600)
        sc = Scenario("open", seed=seed, events=[Event("api_offline", t0, 3600)])
    else:
        raise ValueError(kind)
    packets, truths = simulate(sc)
    t_true = [x["t_true"] for x in truths]
    ev = sc.events[0] if sc.events else None
    t0e = ev.t0 if ev else 0.0
    dur = ev.dur if ev else 0.0
    quiet = np.ones(len(packets), dtype=bool)
    if ev is not None:
        k0 = int((t0e - 120) / dt)
        k1 = int((t0e + (dur if dur > 0 else sc.duration_s) + 2400) / dt)
        quiet[k0:k1] = False
    for s in systems:
        out = run_system(s, packets)
        m = {"rmse": rmse(out["temp"], t_true, WARM_S, dt)}
        if out.get("regime") and kind in ("ac_normal", "open_normal", "ac_s6", "ac_s12"):
            want = "COUPLED" if kind == "open_normal" else "COOLED"
            reg = np.array(out["regime"][int(WARM_S / dt):])
            m["regime_acc"] = float((reg == want).mean())
            first = np.argmax(np.array(out["regime"]) == want) if (np.array(out["regime"]) == want).any() else -1
            m["regime_first_s"] = float(first * dt) if first >= 0 else float("nan")
        if kind in ("ac_normal", "open_normal", "ac_s6", "ac_s12"):
            m["fa"] = false_alarm_rate(out, dt, quiet)
        if ev is not None:
            ek = {"ac_outage": "ac_outage", "storm_severe": "storm", "storm_moderate": "storm",
                  "pollution": "pollution", "stuck": "stuck", "drift": "drift", "bias_step": "step"}.get(kind)
            if ek:
                m["event"] = event_metrics(out, truths, ek, t0e, dur, dt, window=10800 if ek == "drift" else (3600 if ek == "storm" else 1800))
            m["fa"] = false_alarm_rate(out, dt, quiet)
            if kind == "spikes":
                spike_mask = np.array([x["fault_spike"] for x in truths])
                o = np.array(out["outlier"])
                m["spike_recall"] = float(o[spike_mask].mean()) if spike_mask.any() else float("nan")
                m["spike_fp"] = float(o[~spike_mask].mean())
            if kind == "api_offline":
                mask = np.array([x["api_off"] for x in truths])
                m["rmse_offline"] = rmse(out["temp"], t_true, 0.0, dt, mask)
        res["systems"][s] = m
    return res


ALL_KINDS = ["ac_normal", "open_normal", "ac_s6", "ac_s12", "ac_outage", "storm_severe", "storm_moderate", "pollution",
             "stuck", "spikes", "drift", "bias_step", "api_offline"]
RMSE_SYSTEMS = ["raw", "full", "no_gate", "beta_pull", "no_radiation", "no_hampel", "lite"]
DETECT_SYSTEMS = ["full", "lite"]


def timing(n: int = 20000) -> Dict[str, float]:
    packets, _ = simulate(Scenario("ac", seed=999, duration_s=n * 2.0))
    out = {}
    for name in ("full", "lite"):
        tw = AtlasTwin(get_preset(name))
        for p in packets[:2000]:
            tw.update(dict(p))
        t0 = time.perf_counter()
        for p in packets[2000:]:
            tw.update(dict(p))
        out[name] = (time.perf_counter() - t0) / (len(packets) - 2000) * 1e6
    return out


def _nanmean(values) -> float:
    """Mean of the non-NaN values; NaN (without a warning) when there are none."""
    v = [x for x in values if x == x]
    return float(np.mean(v)) if v else float("nan")


def summarise(results: List[Dict]) -> Dict:
    agg: Dict = {}
    for r in results:
        k = r["kind"]
        for s, m in r["systems"].items():
            a = agg.setdefault(k, {}).setdefault(s, {"rmse": [], "fa_frac": [], "fa_day": [], "hit": [], "delay": [],
                                                     "masked": [], "spike_recall": [], "spike_fp": [], "rmse_offline": [],
                                                     "regime_acc": [], "regime_first_s": []})
            a["rmse"].append(m["rmse"])
            if "fa" in m:
                a["fa_frac"].append(m["fa"]["frac"]); a["fa_day"].append(m["fa"]["per_day"])
            if "event" in m:
                a["hit"].append(m["event"]["hit"]); a["masked"].append(m["event"]["masked"])
                if m["event"]["hit"]:
                    a["delay"].append(m["event"]["delay_s"])
            for key in ("spike_recall", "spike_fp", "rmse_offline", "regime_acc", "regime_first_s"):
                if key in m:
                    a[key].append(m[key])
    out: Dict = {}
    for k, d in agg.items():
        for s, a in d.items():
            o = {"n": len(a["rmse"]), "rmse_mean": float(np.nanmean(a["rmse"])), "rmse_sd": float(np.nanstd(a["rmse"]))}
            if a["fa_frac"]:
                o["fa_frac_mean"] = float(np.mean(a["fa_frac"])); o["fa_per_day_mean"] = float(np.mean(a["fa_day"]))
            if a["hit"]:
                o["detect_rate"] = float(np.mean(a["hit"])); o["masked_rate"] = float(np.mean(a["masked"]))
                o["delay_median_s"] = float(np.median(a["delay"])) if a["delay"] else None
                o["delay_p90_s"] = float(np.percentile(a["delay"], 90)) if a["delay"] else None
            for key in ("spike_recall", "spike_fp", "rmse_offline", "regime_acc", "regime_first_s"):
                if a[key]:
                    o[key] = _nanmean(a[key])
            out.setdefault(k, {})[s] = o
    return out


def raw_path(out: str) -> str:
    """Where the per-run results go: ``<out without extension>_raw.json`` (never the summary file itself)."""
    root, _ = os.path.splitext(out)
    return root + "_raw.json"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=20)
    ap.add_argument("--first-seed", type=int, default=100)
    ap.add_argument("--tune", action="store_true", help="use tuning seeds 0..9")
    ap.add_argument("--kinds", nargs="*", default=ALL_KINDS)
    ap.add_argument("--systems", nargs="*", default=None)
    ap.add_argument("--out", default=os.path.join(HERE, "out", "results.json"))
    ap.add_argument("--jobs", type=int, default=2)
    a = ap.parse_args()
    seeds = range(0, 10) if a.tune else range(a.first_seed, a.first_seed + a.seeds)
    tasks = []
    for k in a.kinds:
        if a.systems:
            sysl = a.systems
        elif k in ("ac_normal", "open_normal", "api_offline", "ac_s6", "ac_s12"):
            sysl = RMSE_SYSTEMS
        elif k == "spikes":                      # the Hampel ablation is reported for this scenario
            sysl = DETECT_SYSTEMS + ["no_hampel", "raw"]
        else:
            sysl = DETECT_SYSTEMS + ["raw"]
        for s in seeds:
            tasks.append((k, s, sysl))
    t0 = time.time()
    with ProcessPoolExecutor(a.jobs) as ex:
        results = list(ex.map(job, tasks, chunksize=1))
    summ = summarise(results)
    payload = {"seeds": list(seeds), "summary": summ, "timing_us": timing(), "wall_s": time.time() - t0}
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w") as f:
        json.dump(payload, f, indent=1)
    with open(raw_path(a.out), "w") as f:
        json.dump(results, f)
    print(json.dumps(summ, indent=1)[:6000])
    print("timing us/update:", payload["timing_us"], " wall:", round(payload["wall_s"], 1), "s")


if __name__ == "__main__":
    main()
