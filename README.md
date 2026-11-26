# Atlas: a context-aware digital shadow for an ESP32 weather station

Atlas is the software side of the paper *"Context-Aware Digital Shadow for a Low-Cost ESP32 Environmental Monitor
with Thermal-Regime Gating and a Real-Time Dashboard"*. The hardware is an ESP32 with a BMP280 (pressure,
temperature), an MQ135 (air-quality index) and an SSD1306 OLED. The firmware (`firmware/iot_final.ino`) sends one
line every two seconds at 115200 baud:

    DATA:T,P,AQ,extT,extRH,extP,alt,cond

`extT`, `extRH`, `extP` come from the OpenWeather API (queried at start-up and every 10 minutes). When Wi-Fi or the API
fails the firmware sends zeros for them and Atlas treats the reference as offline.

Atlas is a digital **shadow**: data flow from the node into the model automatically, and nothing is sent back to the
ESP32. In the taxonomy of Kritzinger et al. (2018) that is a shadow, not a full twin.

## What it does

For every packet Atlas runs this pipeline (`twin.py`, class `AtlasTwin`):

| Stage | What happens |
|---|---|
| Validate | Readings outside the BMP280 / 12-bit ADC ranges are rejected. |
| Clean | Hampel filter (11 samples, 3 scaled MADs) flags and replaces outliers; a scalar Kalman filter smooths each channel and skips its update on an outlier. |
| Regime | Decides whether the sensor shares the outdoor air (**coupled**, an open site) or not (**cooled** / **heated**, e.g. an air-conditioned room) from the offset to the reference and an exponentially weighted regression slope. |
| Compensate | While coupled, a complementary filter learns the sensor's offset to the reference (self-heating, radiation) and removes it. While decoupled, the reading is reported as measured. |
| Detect change | Two-sided CUSUM on 30-second block means: against the reference when coupled, against the room's own baseline when decoupled. Gives `COOLING_LOST` or `ANOMALY`. |
| Forecast | Damped-trend Holt model, 10 minutes ahead (`HEAT_RISK` above 35 °C). |
| Pressure | O(1) 30-minute regression slope, 3-hour tendency, sea-level reduction with a station height estimated from the first 150 reference samples, `STORM_RISK` at -3.6 hPa/3 h or faster for 60 s (watch level -1.6). |
| Air quality | Humidity-corrected index, sliding 10th-percentile baseline, robust z-score event detector (`POLLUTION`). |
| Health | Stuck channels, spike rate, dropouts, reference offline, score 0-100. |
| Fuse | One state per packet: `ANOMALY > STORM_RISK > COOLING_LOST > HEAT_RISK > POLLUTION > NORMAL`; `WARMUP` for the first 15 minutes. |

Warm-up mutes the temperature, pressure, forecast and air-quality event detectors (the board self-heats and the MQ135
pre-heats). The fault checks (invalid reading, stuck channel) stay active.

The dashboard (`app.py`, Streamlit) shows all of this live, with a built-in demo scenario, replay of recorded files,
what-if injection (heatwave, storm, pollution, AC off, spikes, frozen sensor, API outage), an SQLite log and CSV export.

## Quick start

```bash
pip install -r requirements.txt
streamlit run app.py                                           # demo scenario, no hardware needed
ATLAS_SOURCE=serial SERIAL_PORT=COM5 streamlit run app.py      # live ESP32
```

Settings are read from the environment (see `.env.example`) or, for the API key, from a local `secrets_local.py`
(`OPENWEATHER_API_KEY = "..."`, git-ignored):

`OPENWEATHER_API_KEY`, `SERIAL_PORT`, `SERIAL_BAUD`, `CITY`, `LAT`, `LON`, `DB_FILE`, `TWIN_PRESET`
(`full` | `lite` | `no_gate` | `beta_pull` | `no_radiation` | `no_hampel`), `STATION_HEIGHT_M` (optional, metres;
otherwise estimated), `ATLAS_SOURCE` (`demo` | `serial`), `ATLAS_ENV` (`ac` | `open`, demo only), `ATLAS_WARM`.

Without an API key the host falls back to the reference values the firmware sends. With a key the host also uses wind
and cloud cover for the radiation term. A failed request is not repeated for a minute, so a down API cannot stall
the dashboard.

## Replay your own recordings

```bash
python replay.py serial_log.txt        # Arduino serial-monitor capture with DATA: lines
python replay.py readings.csv          # columns temp,pressure,aq,ext_temp,ext_hum,ext_press[,ts]
python replay.py atlas.db              # database written by the dashboard (table atlas_readings)
python replay.py log.txt --preset lite --out replay.csv
```

The output CSV has the shadow temperature, offset, regime, sea-level pressure, tendency, state and health score.

## Reproduce the paper's results

```bash
python -m pytest -q tests                                                # 62 tests
python tools/e2e_serial_check.py                                           # pseudo-serial end-to-end run (Linux/macOS)
python benchmark.py --seeds 20 --first-seed 100 --out out/results.json    # about 5 minutes on two cores
python make_figures.py --out paper_assets                                  # figures and tables used in the paper
```

* The benchmark runs 6-hour days at 2 s (8 hours for drift) from the scenario generator in `sim.py`, which knows the
  ground truth. Hyper-parameters were tuned on seeds 0-9 (`--tune`); the reported numbers use seeds 100-119.
* A false alarm is any state other than `NORMAL`, `WARMUP` or `HEAT_RISK` in an event-free period after warm-up.
  Detection windows are 30 min (60 min for storms, 3 h for drift).
* `out/results.json` holds the numbers behind every table and figure, including the Hampel ablation on the spike scenario
  (0.648 vs 0.653 degC). The processing-time entries depend on the machine and vary from run to run (the paper reports
  about 45 us and 39 us per update, measured on a 2.1 GHz Xeon core).
* Everything is deterministic for a given seed; rerunning gives the same values.

## Calibration notes

* Let the board run 15 minutes before trusting any output; the MQ135 really needs a longer pre-heat.
* BMP280 self-heating on a breadboard is 1-3 °C. To remove it, compare once against a reference thermometer and set
  `t_bias` in `config.py` (°C subtracted from every reading).
* `regime_abs_c` (6 °C) and the coupling thresholds are the main knobs for other climates and rooms.
* Temperature is quantised to 0.01 °C and can repeat for minutes in a still room, so a frozen temperature channel is
  only declared after 300 identical samples; pressure and air quality use 30.

## Limitations

* Accuracy numbers come from the scenario generator (our own sensor and weather models), so they rank configurations
  against known ground truth; they are not absolute accuracy on hardware. Hardware checks so far are the open-air
  comparison with the OpenWeather reference and the air-conditioned laboratory logs; further sites and seasons are
  still to be covered.
* In an air-conditioned room Atlas reports the sensor temperature as measured; it cannot remove self-heating there and
  cannot tell an AC outage from a slow real fault by temperature alone.
* In mild weather (small offset) the regime is recognised late (about 80-130 min), and Atlas can be worse than the raw
  sensor until then.
* The sea-level reduction follows the hypsometric form of the WMO method without the humidity term.
* The firmware change (zeros on a failed reference update, Wi-Fi retry, averaging buffer primed with the first reading)
  was checked for syntax only; flash it and watch the serial output before relying on it.

## Layout

`twin.py` (model) · `filters.py` · `atmos.py` · `config.py` (settings and presets) · `parser.py` · `storage.py` ·
`weather.py` · `serial_manager.py` · `replay.py` · `sim.py` · `scenarios.py` · `benchmark.py` · `make_figures.py` ·
`app.py` · `firmware/` · `tools/` · `tests/` · `out/results.json`
