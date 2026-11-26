"""SQLite persistence for the Atlas twin (thread-safe, one table, CSV export)."""
from __future__ import annotations

import csv
import json
import sqlite3
import threading
import time
from typing import Dict, Iterable, List, Optional

import config

COLUMNS = [
    ("ts", "REAL"), ("temp", "REAL"), ("temp_filt", "REAL"), ("comp_temp", "REAL"), ("offset", "REAL"),
    ("regime", "TEXT"), ("pressure", "REAL"), ("p_sea_level", "REAL"), ("tendency_3h", "REAL"),
    ("aq", "REAL"), ("aq_corr", "REAL"), ("aq_baseline", "REAL"), ("ext_temp", "REAL"), ("ext_hum", "REAL"),
    ("ext_press", "REAL"), ("state", "TEXT"), ("flags", "TEXT"), ("anomaly_score", "REAL"),
    ("health_score", "REAL"), ("pred_temp", "REAL"), ("residual", "REAL"), ("coupling", "REAL"),
]
NAMES = [c for c, _ in COLUMNS]


class Store:
    def __init__(self, path: Optional[str] = None):
        self.path = path or config.DB_FILE
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.lock = threading.Lock()
        cols = ", ".join(f'"{n}" {t}' for n, t in COLUMNS)
        with self.lock:
            self.conn.execute(f"CREATE TABLE IF NOT EXISTS atlas_readings ({cols})")
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_ts ON atlas_readings(ts)")
            self.conn.commit()

    @staticmethod
    def _row(r: Dict) -> List:
        row = []
        for n in NAMES:
            v = r.get(n)
            if n == "ts" and v is None:
                v = time.time()
            if n == "flags":
                v = json.dumps(v or [])
            row.append(v)
        return row

    def insert(self, r: Dict) -> None:
        with self.lock:
            self.conn.execute(f"INSERT INTO atlas_readings VALUES ({','.join('?' * len(NAMES))})", self._row(r))
            self.conn.commit()

    def insert_many(self, rows: Iterable[Dict]) -> None:
        data = [self._row(r) for r in rows]
        with self.lock:
            self.conn.executemany(f"INSERT INTO atlas_readings VALUES ({','.join('?' * len(NAMES))})", data)
            self.conn.commit()

    def recent(self, limit: int = 200) -> List[Dict]:
        with self.lock:
            cur = self.conn.execute("SELECT * FROM atlas_readings ORDER BY rowid DESC LIMIT ?", (limit,))
            rows = cur.fetchall()
        out = [dict(zip(NAMES, r)) for r in rows][::-1]
        for r in out:
            try:
                r["flags"] = json.loads(r["flags"]) if r["flags"] else []
            except (TypeError, ValueError):
                r["flags"] = []
        return out

    def count(self) -> int:
        with self.lock:
            return self.conn.execute("SELECT COUNT(*) FROM atlas_readings").fetchone()[0]

    def export_csv(self, path: str) -> int:
        with self.lock:
            rows = self.conn.execute("SELECT * FROM atlas_readings ORDER BY rowid").fetchall()
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(NAMES)
            w.writerows(rows)
        return len(rows)

    def close(self) -> None:
        with self.lock:
            self.conn.close()


_default: Optional[Store] = None


def default() -> Store:
    global _default
    if _default is None:
        _default = Store()
    return _default


def insert(r: Dict) -> None:
    default().insert(r)
