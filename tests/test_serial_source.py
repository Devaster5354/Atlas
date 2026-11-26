import queue
import sys
import threading
import time
import types

import pytest

import serial_manager
from serial_manager import ReplaySource, SimSource, SerialSource, push_latest


class FakeSerial:
    instances = []

    def __init__(self, port, baud, timeout=1):
        self.closed = False
        self.lines = [b"DATA:23.23,968.80,2127,41.49,10.00,1004.00,376.85,0\r\n"] * 3
        FakeSerial.instances.append(self)

    def reset_input_buffer(self):
        pass

    def readline(self):
        time.sleep(0.01)
        return self.lines.pop(0) if self.lines else b""

    def close(self):
        self.closed = True


@pytest.fixture
def fast_time(monkeypatch):
    stub = types.SimpleNamespace(sleep=lambda s: time.sleep(min(s, 0.01)), time=time.time)
    monkeypatch.setattr(serial_manager, "time", stub)


def wait_for(cond, timeout=3.0):
    t_end = time.time() + timeout
    while time.time() < t_end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_missing_pyserial_is_reported_not_swallowed(monkeypatch, fast_time):
    monkeypatch.setitem(sys.modules, "serial", None)         # makes `import serial` raise ImportError
    src = SerialSource(port="/dev/none")
    assert wait_for(lambda: src.status.startswith("error"))
    assert "pyserial" in src.status
    src.close()


def test_packets_arrive_with_a_timestamp(monkeypatch, fast_time):
    FakeSerial.instances.clear()
    monkeypatch.setitem(sys.modules, "serial", types.SimpleNamespace(Serial=FakeSerial))
    src = SerialSource(port="COM_FAKE")
    got = []
    assert wait_for(lambda: got.extend(src.poll()) or len(got) >= 3)
    assert got[0]["temp"] == 23.23 and "ts" in got[0]
    src.close()


def test_close_releases_the_port_and_stops_the_thread(monkeypatch, fast_time):
    FakeSerial.instances.clear()
    monkeypatch.setitem(sys.modules, "serial", types.SimpleNamespace(Serial=FakeSerial))
    src = SerialSource(port="COM_FAKE")
    assert wait_for(lambda: src.status.startswith("connected"))
    src.close()
    assert FakeSerial.instances and all(s.closed for s in FakeSerial.instances)
    assert not src._thread.is_alive()
    assert src.status == "closed"


def test_push_latest_survives_a_consumer_draining_the_queue_midway():
    class Racy(queue.Queue):
        """put_nowait sees a full queue, then the consumer empties it before get_nowait runs."""
        def __init__(self):
            super().__init__(maxsize=1)
            self.first = True

        def put_nowait(self, item):
            if self.first:
                self.first = False
                raise queue.Full

            super().put_nowait(item)

        def get_nowait(self):
            raise queue.Empty

    q = Racy()
    push_latest(q, {"x": 1})                                  # must not raise
    assert q.qsize() == 1


def test_push_latest_drops_the_oldest_when_full():
    q = queue.Queue(maxsize=2)
    for i in range(5):
        push_latest(q, i)
    assert [q.get_nowait(), q.get_nowait()] == [3, 4]


def test_every_source_can_be_closed():
    for src in (ReplaySource([{"temp": 1.0}]), SimSource(env="open", per_poll=2)):
        src.close()


def test_looped_replay_marks_the_restart():
    src = ReplaySource([{"i": 0}, {"i": 1}, {"i": 2}], per_poll=2, loop=True)
    first, second, third = src.poll(), src.poll(), src.poll()
    assert [p["i"] for p in first + second] == [0, 1, 2] and not any(p.get("new_run") for p in first + second)
    assert third[0]["i"] == 0 and third[0]["new_run"] and "new_run" not in third[1]
    assert not ReplaySource([{"i": 0}], loop=False).done
