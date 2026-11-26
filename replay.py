"""Replay logged data through the twin.

    python replay.py serial_log.txt            # Arduino serial-monitor capture containing DATA: lines
    python replay.py readings.csv              # CSV with temp,pressure,aq,ext_temp,ext_hum,ext_press[,ts]
    python replay.py atlas.db                  # database written by the new dashboard (atlas_readings)
    python replay.py log.txt --preset lite --out replay.csv

Writes the twin output next to the input (or --out) and prints a short summary, so the
figures of the paper can be regenerated from the group's own recordings.
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
from collections import Counter
from typing import Dict, List

from config import get_preset
from parser import parse_data, parse_line
from twin import AtlasTwin

T0 = 1_700_000_000.0


def load_packets(path: str, dt: float = 2.0) -> List[Dict]:
    ext = os.path.splitext(path)[1].lower()
    packets: List[Dict] = []
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    if ext == ".db":
        import storage
        st = storage.Store(path)
        for r in st.recent(10 ** 9):
            if r["temp"] is None:
                continue
            packets.append({"temp": r["temp"], "pressure": r["pressure"], "aq": r["aq"],
                            "ext_temp": r["ext_temp"] or 0.0, "ext_hum": r["ext_hum"] or 0.0,
                            "ext_press": r["ext_press"] or 0.0, "ts": r["ts"]})
    elif ext == ".csv":
        with open(path, newline="") as f:
            for i, row in enumerate(csv.DictReader(f)):
                try:
                    p = {k: float(row[k]) for k in ("temp", "pressure", "aq")}
                except (KeyError, ValueError):
                    continue
                for k in ("ext_temp", "ext_hum", "ext_press"):
                    p[k] = float(row.get(k) or 0.0)
                p["ts"] = float(row["ts"]) if row.get("ts") else T0 + i * dt
                packets.append(p)
    else:                                              # serial-monitor text capture
        with open(path, errors="ignore") as f:
            for line in f:
                d = parse_line(line)
                if d is not None:
                    packets.append(d)
        base = None
        for i, p in enumerate(packets):
            if "clock_s" in p:
                base = p["clock_s"] if base is None else base
                t = p["clock_s"]
                if t < base:                           # midnight roll-over
                    t += 86400
                p["ts"] = T0 + (t - base)
            else:
                p["ts"] = T0 + i * dt
    return packets


def run(packets: List[Dict], preset: str = "full", **kw) -> List[Dict]:
    tw = AtlasTwin(get_preset(preset), **kw)
    return [tw.update(dict(p)) for p in packets]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("path")
    ap.add_argument("--preset", default="full")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    if not os.path.isfile(a.path):
        print("file not found:", a.path, file=sys.stderr)
        return 2
    packets = load_packets(a.path)
    if not packets:
        print("no DATA packets found in", a.path)
        return 1
    res = run(packets, a.preset)
    out = a.out or os.path.splitext(a.path)[0] + "_twin.csv"
    cols = ["ts", "temp", "temp_filt", "comp_temp", "offset", "regime", "pressure", "p_sea_level", "tendency_3h",
            "aq", "aq_corr", "ext_temp", "state", "anomaly_score", "health_score"]
    with open(out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in res:
            w.writerow([r.get(c) for c in cols])
    dur = (packets[-1]["ts"] - packets[0]["ts"]) / 60.0
    print(f"{len(res)} packets, {dur:.1f} min -> {out}")
    print("states :", dict(Counter(r["state"] for r in res)))
    print("regime :", dict(Counter(r["regime"] for r in res)))
    last = res[-1]
    print(f"last   : T_sensor={last['temp']:.2f} T_twin={last['comp_temp']:.2f} ref={last['ext_temp']:.2f} "
          f"offset={last['offset_fast'] if last['offset_fast'] is not None else float('nan'):+.1f} height={last['altitude_m']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
