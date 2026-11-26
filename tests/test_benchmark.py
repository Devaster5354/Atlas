import os

import benchmark


def test_raw_results_never_overwrite_the_summary():
    assert benchmark.raw_path("out/results.json") == os.path.join("out", "results_raw.json")
    assert benchmark.raw_path("results") == "results_raw.json"
    assert benchmark.raw_path("results") != "results"


def test_only_current_systems_are_benchmarked():
    assert set(benchmark.RMSE_SYSTEMS) == {"raw", "full", "no_gate", "beta_pull", "no_radiation", "no_hampel", "lite"}
    assert set(benchmark.DETECT_SYSTEMS) == {"full", "lite"}
    assert not hasattr(benchmark, "_load_v1")


def test_summary_of_all_nan_metric_is_nan_and_silent():
    import math
    import warnings
    runs = [{"kind": "ac_s12", "systems": {"full": {"rmse": 2.0, "regime_first_s": float("nan")}}},
            {"kind": "ac_s12", "systems": {"full": {"rmse": 3.0, "regime_first_s": float("nan")}}}]
    with warnings.catch_warnings():
        warnings.simplefilter("error")                      # any RuntimeWarning fails the test
        out = benchmark.summarise(runs)
    assert math.isnan(out["ac_s12"]["full"]["regime_first_s"])
    assert out["ac_s12"]["full"]["rmse_mean"] == 2.5


def test_summary_ignores_nan_entries_when_some_are_valid():
    runs = [{"kind": "ac_s6", "systems": {"full": {"rmse": 1.0, "regime_first_s": float("nan")}}},
            {"kind": "ac_s6", "systems": {"full": {"rmse": 1.0, "regime_first_s": 4000.0}}},
            {"kind": "ac_s6", "systems": {"full": {"rmse": 1.0, "regime_first_s": 6000.0}}}]
    assert benchmark.summarise(runs)["ac_s6"]["full"]["regime_first_s"] == 5000.0
