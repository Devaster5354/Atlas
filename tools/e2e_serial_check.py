"""End-to-end check: ESP32-format lines on a (pseudo) serial port -> SerialSource -> parser -> twin -> SQLite -> replay.
A fake clock advances 2 s per received packet so that one hour of station time runs in seconds."""
import os, sys, pty, tty, time, threading, tempfile, subprocess  # run: python tools/e2e_serial_check.py (Linux/macOS)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
tmp = tempfile.mkdtemp()
os.environ["DB_FILE"] = os.path.join(tmp, "atlas_e2e.db")
sys.path.insert(0, ROOT); os.chdir(ROOT)
import serial_manager, weather, storage
from config import get_preset
from twin import AtlasTwin
from sim import Event, Scenario, simulate

class FakeTime:
    def __init__(self): self.t = 1_800_000_000.0
    def time(self): self.t += 2.0; return self.t
    def sleep(self, s): time.sleep(min(s, 2))
serial_manager.time = FakeTime()

sc = Scenario("ac", seed=105, events=[Event("ac_outage", 9000.0, 1500.0)])
packets, truths = simulate(sc)
def line(p):
    return "DATA:%.2f,%.2f,%d,%.2f,%.2f,%.2f,%.2f,%d" % (p["temp"], p["pressure"], round(p["aq"]), p["ext_temp"], p["ext_hum"], p["ext_press"], p.get("alt", 377.0), int(p.get("cond", 0)))

master, slave = pty.openpty(); tty.setraw(slave)
port = os.ttyname(slave)
src = serial_manager.SerialSource(port=port, baud=115200)
time.sleep(3.2)                                   # reader opens the port and flushes (ESP32 reset delay)
def writer():
    os.write(master, b"ets Jun  8 2016 00:22:57\r\nIoT Weather Station Starting...\r\nWiFi Connected Successfully\r\n")
    for i, p in enumerate(packets):
        s = line(p)
        out = "%s\r\n  -> Local: %.2fC, Air: %d | Online: %.2fC\r\n" % (s, p["temp"], round(p["aq"]), p["ext_temp"])
        if i % 997 == 500: out = "DATA:23.1,968.\r\n" + out   # truncated line, must be ignored
        os.write(master, out.encode())
        if i % 50 == 0:
            while src.q.qsize() > 500: time.sleep(0.01)    # back-pressure: the test feeds 2 s packets much faster than real time
            time.sleep(0.02)
threading.Thread(target=writer, daemon=True).start()

tw = AtlasTwin(get_preset("full")); store = storage.default()
got, rows = 0, []
t_end = time.time() + 240
while got < len(packets) and time.time() < t_end:
    for p in src.poll():
        r = tw.update(weather.enrich(p, None)); store.insert({**r, "ts": p["ts"]}); rows.append(r); got += 1
    time.sleep(0.02)
src.close()
print("packets sent %d, received and processed %d, SQLite rows %d" % (len(packets), got, store.count()))
states = [r["state"] for r in rows]
from collections import Counter
print("state counts:", dict(Counter(states)))
t_out = 9000.0
hit = [i for i, r in enumerate(rows) if r["state"] == "COOLING_LOST" and i * 2.0 >= t_out]
print("outage flagged after %s s (direct benchmark path: 506 s)" % ((hit[0] * 2.0 - t_out) if hit else None))
fa = [i for i, r in enumerate(rows) if r["state"] not in ("NORMAL", "WARMUP", "HEAT_RISK") and not (t_out <= i * 2.0 <= t_out + 1500 + 600)]
print("non-NORMAL packets outside the outage window:", len(fa))
print("regime at end:", rows[-1]["regime"], "| twin temp %.2f, sensor %.2f, ref %.2f" % (rows[-1]["comp_temp"], rows[-1]["temp"], rows[-1]["ext_temp"]))
store.close()
r = subprocess.run([sys.executable, "replay.py", os.environ["DB_FILE"], "--out", os.path.join(tmp, "replay.csv")], capture_output=True, text=True, cwd=ROOT)
print("replay of the SQLite log:", r.returncode, r.stdout.strip().splitlines()[-3:] if r.stdout else r.stderr[-300:])
