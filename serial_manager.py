"""Packet sources for the dashboard: live serial, built-in scenario generator, and replay.

All sources expose ``poll() -> list[dict]`` (non-blocking), ``status`` and ``close()``.
Packets carry ``ts`` (UNIX seconds, packet time) so Atlas works identically live,
sped up or replayed.  A packet with ``new_run=True`` marks the start of an unrelated
recording; Atlas starts a fresh warm-up when it sees one.
"""
from __future__ import annotations

import queue
import threading
import time
from typing import Dict, Iterator, List, Optional

import config
from parser import parse_line


def push_latest(q: "queue.Queue", item) -> None:
    """Put ``item`` on ``q``; when the queue is full drop the oldest entry first.  Never raises."""
    while True:
        try:
            q.put_nowait(item)
            return
        except queue.Full:
            try:
                q.get_nowait()
            except queue.Empty:                 # the consumer emptied the queue in the meantime
                pass


class SerialSource:
    """Threaded reader with automatic reconnection."""

    def __init__(self, port: Optional[str] = None, baud: Optional[int] = None):
        self.port = port or config.SERIAL_PORT
        self.baud = baud or config.SERIAL_BAUD
        self.q: "queue.Queue[Dict]" = queue.Queue(maxsize=5000)
        self.status = "connecting"
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            import serial                               # imported lazily: demo mode needs no pyserial
        except ImportError:
            self.status = "error: pyserial is not installed (pip install pyserial)"
            return
        ser = None
        try:
            while not self._stop.is_set():
                try:
                    if ser is None:
                        ser = serial.Serial(self.port, self.baud, timeout=1)
                        time.sleep(2)                   # the ESP32 resets when the port opens
                        ser.reset_input_buffer()
                        self.status = f"connected {self.port}"
                    line = ser.readline().decode(errors="ignore")
                    d = parse_line(line)
                    if d is not None:
                        d["ts"] = time.time()
                        push_latest(self.q, d)
                except Exception as exc:                # unplugged, busy port, ...
                    self.status = f"error: {exc}"
                    self._close_port(ser)
                    ser = None
                    self._stop.wait(2)                  # back off; returns at once when closed
        finally:
            self._close_port(ser)
            if not self.status.startswith("error"):
                self.status = "closed"

    @staticmethod
    def _close_port(ser) -> None:
        try:
            if ser is not None:
                ser.close()
        except Exception:
            pass

    def poll(self) -> List[Dict]:
        out = []
        while True:
            try:
                out.append(self.q.get_nowait())
            except queue.Empty:
                return out

    def close(self) -> None:
        """Stop the reader and release the serial port."""
        self._stop.set()
        if self._thread is not threading.current_thread():
            self._thread.join(timeout=3.0)


class SimSource:
    """Built-in scenario generator (sim.py): lets the whole system be demonstrated without hardware."""

    def __init__(self, env: str = "ac", seed: int = 0, per_poll: int = 20):
        from sim import demo_stream
        self.stream: Iterator = demo_stream(seed=seed, env=env)
        self.per_poll = per_poll
        self.status = f"demo scenario ({env}, x{per_poll * 2} real time at 1 Hz refresh)"
        self.truth: Dict = {}

    def poll(self) -> List[Dict]:
        out = []
        for _ in range(self.per_poll):
            p, tr = next(self.stream)
            self.truth = tr
            out.append(p)
        return out

    def close(self) -> None:
        pass


class ReplaySource:
    def __init__(self, packets: List[Dict], per_poll: int = 20, loop: bool = False):
        self.packets, self.i, self.per_poll, self.loop = packets, 0, per_poll, loop
        self._looped = False
        self.status = f"replay ({len(packets)} packets)"

    def poll(self) -> List[Dict]:
        out = self.packets[self.i:self.i + self.per_poll]
        if self.i == 0 and self._looped and out:      # a looped replay restarts the model at its first packet
            out = [{**out[0], "new_run": True}] + out[1:]
        self.i += len(out)
        if self.i >= len(self.packets) and self.loop:
            self.i, self._looped = 0, True
        return out

    @property
    def done(self) -> bool:
        return self.i >= len(self.packets)

    def close(self) -> None:
        pass
