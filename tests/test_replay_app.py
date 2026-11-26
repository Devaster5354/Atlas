import os
import subprocess
import sys

HERE = os.path.dirname(__file__)
ROOT = os.path.dirname(HERE)


def test_replay_cli(tmp_path):
    out = tmp_path / "o.csv"
    r = subprocess.run([sys.executable, os.path.join(ROOT, "replay.py"), os.path.join(HERE, "data", "serial_sample.txt"),
                        "--out", str(out)], capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0 and "COOLED" in r.stdout and out.exists()


def test_replay_cli_reports_a_missing_file_and_creates_nothing(tmp_path):
    for name in ("nope.txt", "nope.csv", "nope.db"):
        r = subprocess.run([sys.executable, os.path.join(ROOT, "replay.py"), str(tmp_path / name)],
                           capture_output=True, text=True, cwd=ROOT)
        assert r.returncode == 2 and "not found" in r.stderr and "Traceback" not in r.stderr
    assert list(tmp_path.iterdir()) == []


def test_streamlit_app_runs_headless_in_demo_mode(monkeypatch):
    from streamlit.testing.v1 import AppTest
    monkeypatch.setenv("ATLAS_WARM", "1200")
    monkeypatch.chdir(ROOT)
    at = AppTest.from_file(os.path.join(ROOT, "app.py"), default_timeout=120).run()
    assert not at.exception
    assert any(m.label == "Shadow T" for m in at.metric)


def _app(monkeypatch, **cfg):
    import config
    from streamlit.testing.v1 import AppTest
    for k, v in cfg.items():
        monkeypatch.setattr(config, k, v)
    monkeypatch.setenv("ATLAS_WARM", "40")
    monkeypatch.chdir(ROOT)
    return AppTest.from_file(os.path.join(ROOT, "app.py"), default_timeout=120).run()


def test_app_applies_station_height_and_preset_from_the_environment(monkeypatch):
    at = _app(monkeypatch, STATION_HEIGHT_M="250", TWIN_PRESET="lite")
    assert not at.exception
    tw = at.session_state["twin"]
    assert tw.height_m == 250.0 and tw.cfg.hampel_window == 5
    assert at.sidebar.selectbox(key="preset").value == "lite"


def test_app_closes_the_old_source_when_the_session_restarts(monkeypatch):
    import serial_manager
    closed = []
    monkeypatch.setattr(serial_manager.SimSource, "close", lambda self: closed.append(self), raising=False)
    at = _app(monkeypatch)
    assert not at.exception and closed == []
    at.sidebar.selectbox(key="preset").select("lite").run()
    assert not at.exception and len(closed) == 1
