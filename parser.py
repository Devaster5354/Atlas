"""Parse the ESP32 serial line.

Firmware format (iot_final.ino):
    DATA:localTemp,localPressure,airQuality,externalTemp,externalHumidity,externalPressure,altitude,weatherCondition
The Arduino IDE serial monitor may prefix a timestamp ("12:03:51.385 -> "); that is accepted too.
"""
from __future__ import annotations

import math
import re
from typing import Dict, Optional

_FIELDS = ("temp", "pressure", "aq", "ext_temp", "ext_hum", "ext_press", "alt", "cond")
_TS = re.compile(r"^\s*(\d{1,2}):(\d{2}):(\d{2})(?:\.(\d+))?\s*->\s*")


def parse_data(payload: str) -> Optional[Dict]:
    """Parse the comma-separated payload (without the ``DATA:`` prefix)."""
    try:
        parts = payload.strip().split(",")
        if len(parts) != len(_FIELDS):
            return None
        vals = [float(p) for p in parts]
        if any(math.isnan(v) or math.isinf(v) for v in vals):
            return None
        out = dict(zip(_FIELDS, vals))
        out["cond"] = int(out["cond"])
        return out
    except (ValueError, AttributeError):
        return None


def parse_line(line: str) -> Optional[Dict]:
    """Parse a full serial line; returns None for anything that is not a valid DATA line.
    When the line carries a monitor timestamp it is returned as ``clock_s`` (seconds since midnight)."""
    m = _TS.match(line)
    clock = None
    if m:
        h, mi, s, frac = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)
        clock = h * 3600 + mi * 60 + s + (float("0." + frac) if frac else 0.0)
        line = line[m.end():]
    line = line.strip()
    if not line.startswith("DATA:"):
        return None
    d = parse_data(line[5:])
    if d is not None and clock is not None:
        d["clock_s"] = clock
    return d
