# Atlas code audit: what was wrong, what changed, how it is tested

Scope: every file in the repository (model, filters, host, dashboard, replay, benchmark, firmware). Each fix below was
written test-first: the test failed on the original code, then passed after the change. The suite is `python -m pytest -q tests`
(62 tests).

## Bugs in the model

| # | Problem in the original | Effect | Fix | Regression test |
|---|---|---|---|---|
| 1 | A channel was "stuck" after 30 identical raw values. BMP280 temperature is quantised to 0.01 degC and does repeat for 60 s or more in a still room. | A healthy sensor in a quiet air-conditioned room was reported as frozen and the health score dropped. | Temperature needs 300 identical samples; pressure and air quality keep 30 (`config.stuck_n_t`). | `test_still_room_temperature_is_not_a_stuck_fault`, `test_temperature_frozen_alone_is_flagged_after_a_long_run`, `test_stuck_sensor_flagged` |
| 2 | The demo stream wrapped around to the start without telling the model. | The jump back in time was read as a real event and raised false alarms; the filters kept old state. | First packet of every new run carries `new_run=True`; `AtlasTwin.update` calls `reset()`. Replay does the same when looped. | `test_demo_stream_marks_the_start_of_every_new_run`, `test_new_run_flag_resets_the_model`, `test_looped_replay_marks_the_restart` |
| 3 | An invalid air-quality reading was labelled with the worst air-quality class. | A bad ADC read looked like heavy pollution. | An invalid value is labelled "Unknown". | `test_invalid_air_quality_is_labelled_unknown_not_poor` |
| 4 | The documentation said the event detectors are muted during warm-up, but the `POLLUTION` state could still be reported while the MQ135 was pre-heating. | Spurious `POLLUTION` in the first minutes. | `POLLUTION` is held back during the 15-minute warm-up like the other event states; fault checks (invalid, stuck) stay on. | `test_pollution_is_muted_during_warmup_and_reported_after_it` |
| 5 | `STATION_HEIGHT_M` and `TWIN_PRESET` were documented but never read. | Setting them in the environment did nothing. | New `twin_from_env()`; the dashboard uses it. | `test_twin_from_env_uses_station_height_and_preset`, `test_app_applies_station_height_and_preset_from_the_environment` |
| 6 | Dead code and constants left over from earlier versions (`Hysteresis`, `MAX_TEMP`/`MIN_TEMP`, `REFRESH_RATE`, unused result keys such as `temp_smooth` and `pressure_rate`, storage wrappers, `load_legacy`, the `legacy/` comparison folder). | Confusing, untested, and not part of the system the paper describes. | Removed. The benchmark compares only the current configurations. | `test_only_current_systems_are_benchmarked` |

## Bugs in the host (everything around the model)

| # | Problem in the original | Fix | Regression test |
|---|---|---|---|
| 7 | The reader thread died silently when `pyserial` was missing (status stayed "connecting" forever); `close()` only set a flag, so the port stayed open and the 2 s back-off could not be interrupted. | Missing `pyserial` is reported in the status; `close()` stops the thread and releases the port; the back-off returns at once when closed. | `test_missing_pyserial_is_reported_not_swallowed`, `test_close_releases_the_port_and_stops_the_thread`, `test_packets_arrive_with_a_timestamp`, `test_every_source_can_be_closed` |
| 8 | When the packet queue was full, dropping the oldest entry could raise if the dashboard emptied the queue at that moment; the generic error handler then closed the port and forced a reconnect. | `push_latest()` handles every ordering without raising. | `test_push_latest_drops_the_oldest_when_full`, `test_push_latest_survives_a_consumer_draining_the_queue_midway` |
| 9 | The dashboard never closed the previous packet source when the user restarted the session, leaving the serial port open. | The old source is closed first. | `test_app_closes_the_old_source_when_the_session_restarts` |
| 10 | Weather API: one global cache for all cities, and a failing API was retried on every dashboard refresh (stalls of several seconds each). | Cache per city; after a failure no new request for 60 s; the last good value is kept; a missing key makes no request at all. | `test_cache_is_per_city`, `test_failing_api_is_not_hammered_every_second`, `test_last_good_value_is_kept_when_the_api_fails_later`, `test_missing_key_returns_nothing_and_makes_no_request` |
| 11 | `replay.py` on a missing file created an empty output file and printed a traceback. | Clear message, exit code 2, nothing created. | `test_replay_cli_reports_a_missing_file_and_creates_nothing` |
| 12 | `insert_many` stored a NULL timestamp for rows without `ts`, while `insert` filled the current time. | One shared row builder for both. | `test_insert_many_fills_a_missing_timestamp`, `test_roundtrip_and_export` |
| 13 | `benchmark.py --out X` wrote the per-seed raw results to the same file as the summary, overwriting it. | Raw results go to `X_raw.json`. | `test_raw_results_never_overwrite_the_summary` |
| 14 | The CUSUM test contained `or True` and could never fail. | Replaced by a real run-length test (detects a shift, stays quiet on noise). | `test_cusum_detects_shift_and_ignores_noise` |
| 15 | `make_figures.py` wrote into a hard-coded sibling folder of the paper. | `--out DIR` option and selectable outputs (`day robust regime tables ablate`). | covered by the figure regeneration check below |
| 16b | `benchmark.py` printed a NumPy "Mean of empty slice" warning (an all-NaN metric, e.g. a regime that is never recognised) and wrote the absolute path of the machine it ran on into its log. | Quiet NaN-safe mean; the result is NaN as before. All 59 configuration summaries are identical before and after. | `test_summary_of_all_nan_metric_is_nan_and_silent`, `test_summary_ignores_nan_entries_when_some_are_valid` |
| 16 | The spike scenario was benchmarked without the Hampel-off variant, so the paper's with/without-Hampel RMSE (0.648 / 0.653 degC) could not be reproduced from the default run. | `benchmark.py` now includes `no_hampel` for the spike scenario. | `python benchmark.py --kinds spikes` gives 0.648 / 0.653 |

## Firmware (`firmware/iot_final.ino`)

| # | Problem in the original | Fix |
|---|---|---|
| 17 | After a failed weather update the old reference values were still sent, so the host believed a stale reference was live (the host reads zeros as "reference offline"). | Reference fields are cleared (zeros) on any failure: no Wi-Fi, HTTP error, bad JSON, missing fields. |
| 18 | Wi-Fi that was down at boot, or dropped later, was never retried; the API was only called when Wi-Fi had connected at start-up. | The API is called at boot regardless, refreshed every 10 min, and retried after 1 min while the reference is missing; `WiFi.reconnect()` is attempted. |
| 19 | The MQ135 averaging buffer started at zero, so the first ~20 s of air-quality values ramped up from zero (a false jump). | Buffer is primed with the first reading. |
| 20 | A missing BMP280 was ignored silently. | Prints "BMP280 not found - check wiring". |

**Firmware caveat.** The firmware was checked for syntax by compiling it against stub headers; it has not been flashed to a board in this
audit. Flash it and watch the serial monitor (reference fields should read zeros with Wi-Fi off and real values within a
few seconds with Wi-Fi on) before relying on it. The host side accepts both the old and new firmware.

## Checks that everything still reproduces

* Full benchmark re-run on held-out seeds 100-119: every number for the current configurations is identical to the original package's `out/results.json` (its legacy `v1` comparison was removed), plus the new Hampel-off entry for the spike scenario. Processing times are excluded: they depend on the machine and moved between 35 and 45 us per update across runs.
* Figures regenerated from `make_figures.py`: the three result figures are pixel-identical; tables identical except Table V (processing times, which depend on the machine).
* `tools/e2e_serial_check.py` (pseudo-serial port, 10 800 packets): all processed, the injected outage flagged after 506 s, no false non-NORMAL state outside it.
* Streamlit dashboard loads headless in demo mode and in replay mode without errors.

## Known limits left as they are (design, not bugs)

* In an air-conditioned room the sensor temperature is reported as measured; no self-heating correction is possible without an outdoor reference.
* Mild weather (offset below about 6 degC) delays regime recognition.
* `atmos.haurwitz_ghi` uses the 0.057 coefficient from the original paper (some libraries use 0.059; effect 0.2-0.6 %).
* The sea-level reduction omits the humidity term of the full WMO form (about 0.3 hPa at this site height).
