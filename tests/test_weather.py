import sys
import types

import pytest

import weather


class FakeResponse:
    def __init__(self, temp):
        self._t = temp

    def raise_for_status(self):
        pass

    def json(self):
        return {"main": {"temp": self._t, "humidity": 40, "pressure": 1000}, "wind": {"speed": 2.0},
                "clouds": {"all": 10}, "coord": {"lat": 30.3, "lon": 76.4}, "weather": [{"main": "Clear"}]}


@pytest.fixture(autouse=True)
def clean_cache():
    weather.reset_cache()
    yield
    weather.reset_cache()


def install(monkeypatch, get):
    monkeypatch.setitem(sys.modules, "requests", types.SimpleNamespace(get=get))


def test_failing_api_is_not_hammered_every_second(monkeypatch):
    calls = []

    def get(*a, **k):
        calls.append(1)
        raise ConnectionError("down")

    install(monkeypatch, get)
    for _ in range(20):                       # the dashboard asks once per second
        assert weather.fetch(api_key="k") is None
    assert len(calls) == 1


def test_cache_is_per_city(monkeypatch):
    install(monkeypatch, lambda url, params=None, timeout=None: FakeResponse(10.0 if params["q"] == "A" else 20.0))
    assert weather.fetch("A", api_key="k")["temp"] == 10.0
    assert weather.fetch("B", api_key="k")["temp"] == 20.0
    assert weather.fetch("A", api_key="k")["temp"] == 10.0


def test_last_good_value_is_kept_when_the_api_fails_later(monkeypatch):
    state = {"ok": True}

    def get(url, params=None, timeout=None):
        if state["ok"]:
            return FakeResponse(11.0)
        raise ConnectionError("down")

    install(monkeypatch, get)
    assert weather.fetch(api_key="k", ttl=0.0)["temp"] == 11.0
    state["ok"] = False
    assert weather.fetch(api_key="k", ttl=0.0)["temp"] == 11.0


def test_missing_key_returns_nothing_and_makes_no_request(monkeypatch):
    install(monkeypatch, lambda *a, **k: pytest.fail("no request expected"))
    monkeypatch.setattr(weather.config, "API_KEY", "")
    assert weather.fetch() is None
