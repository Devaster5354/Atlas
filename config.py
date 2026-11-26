"""Runtime settings (environment) and twin tuning (dataclass + presets)."""
from __future__ import annotations

import os
from dataclasses import dataclass, replace

try:                                        # optional local file that keeps the key out of version control
    from secrets_local import OPENWEATHER_API_KEY as API_KEY
except ImportError:
    API_KEY = os.getenv("OPENWEATHER_API_KEY", "")

SERIAL_PORT = os.getenv("SERIAL_PORT", "COM5")
SERIAL_BAUD = int(os.getenv("SERIAL_BAUD", "115200"))
DB_FILE = os.getenv("DB_FILE", "atlas.db")
CITY = os.getenv("CITY", "Patiala")
LAT = float(os.getenv("LAT", "30.34"))          # Patiala, used for the solar model
LON = float(os.getenv("LON", "76.39"))
STATION_HEIGHT_M = os.getenv("STATION_HEIGHT_M")   # optional; auto-estimated when unset
TWIN_PRESET = os.getenv("TWIN_PRESET", "full")


@dataclass(frozen=True)
class TwinConfig:
    # ---- sampling -------------------------------------------------------
    dt: float = 2.0                 # s between packets (firmware period)
    warmup_s: float = 900.0         # detectors are muted while the board self-heats / MQ135 stabilises

    # ---- validity ranges (BMP280 operating range, 12-bit ADC) -----------
    t_range: tuple = (-40.0, 85.0)
    p_range: tuple = (300.0, 1100.0)
    aq_range: tuple = (0.0, 4095.0)

    # ---- outlier rejection (Hampel) --------------------------------------
    hampel_window: int = 11
    hampel_k: float = 3.0
    floor_t: float = 0.05           # degC, ~ 5 x BMP280 LSB
    floor_p: float = 0.05           # hPa
    floor_aq: float = 8.0           # ADC counts

    # ---- scalar Kalman (random walk) -------------------------------------
    kq_t: float = 2e-5
    kr_t: float = 1e-3
    kq_p: float = 1e-5
    kr_p: float = 1e-3
    kq_aq: float = 4.0
    kr_aq: float = 400.0

    # ---- thermal coupling regime ------------------------------------------
    gate_regime: bool = True        # False = ablation: the sensor is always treated as coupled
    regime_tau_s: float = 300.0
    regime_abs_c: float = 6.0       # |offset| above this cannot be self-heating -> decoupled
    coupling_tau_s: float = 3600.0  # EW window of the sensor-vs-reference regression
    coupling_min_var: float = 0.25  # degC^2 of reference variation needed to observe coupling
    coupling_burn_s: float = 3600.0  # the EW regression is not trusted before this much data
    coupling_low: float = 0.4       # slope below this = sensor does not follow the outdoor air
    coupling_high: float = 0.6
    coupling_grace_s: float = 7200.0  # after this long, run the reference-residual detector even if weather was too flat to observe coupling
    regime_enter_s: float = 600.0
    regime_exit_s: float = 300.0

    # ---- compensation (only while coupled) ---------------------------------
    comp_mode: str = "complementary"    # "complementary" | "beta_pull" (adaptive-gain pull to the reference, ablation) | "none"
    offset_tau_s: float = 1800.0        # reference low-pass time constant
    offset_clip_c: float = 1.5          # innovation clip, robust to API steps
    beta0: float = 0.3                  # beta_pull mode only
    beta_mu: float = 0.0005
    beta_bounds: tuple = (0.1, 0.5)
    use_radiation: bool = True
    kappa_rad: float = 0.001            # degC per W/m^2 at calm wind (prior)
    wind_v0: float = 2.0
    t_bias: float = 0.0                 # one-off calibration offset (degC) subtracted from every reading

    # ---- temperature residual detector (CUSUM on own baseline) --------------
    baseline_tau_s: float = 900.0
    scale_tau_s: float = 1800.0
    scale_floor_c: float = 0.15         # own-baseline residuals (decoupled space)
    scale_floor_coupled_c: float = 0.5  # reference residuals: the API is coarse (10-min hold, regional)
    cusum_stride_s: float = 30.0        # decimation removes the autocorrelation of the 2 s stream
    cusum_k: float = 0.5
    cusum_h: float = 8.0                # decoupled (own-baseline) residuals
    cusum_h_coupled: float = 20.0       # coupled residuals vs the coarse reference

    # ---- forecast ------------------------------------------------------------
    holt_alpha: float = 0.05
    holt_beta: float = 0.01
    holt_phi: float = 0.99
    horizon_s: float = 600.0
    heat_threshold_c: float = 35.0
    outdoor_heat_c: float = 40.0

    # ---- pressure --------------------------------------------------------------
    tendency_window_s: float = 1800.0
    storm_tendency_hpa_3h: float = -3.6
    watch_tendency_hpa_3h: float = -1.6
    height_cal_samples: int = 150       # valid reference samples used to self-calibrate the station height

    # ---- air quality -------------------------------------------------------------
    aq_baseline_window_s: float = 7200.0
    aq_baseline_q: float = 0.10
    aq_event_z: float = 4.0
    aq_event_n: int = 15
    aq_rise_min_frac: float = 0.04      # also require >= 4 % rise over the baseline
    rh_coeff: float = 0.005             # AQ_c = AQ / (1 + rh_coeff (RH-50))
    use_rh_correction: bool = True

    # ---- health ---------------------------------------------------------------------
    stuck_n: int = 30                   # identical raw values in a row (pressure, air quality)
    stuck_n_t: int = 300                # same for temperature: 0.01 C quantisation repeats for minutes in a still room
    spike_window: int = 150
    spike_rate_limit: float = 0.2
    gap_factor: float = 3.0             # packet gap > gap_factor * dt counts as a dropout
    drift_theta_c: float = 0.8
    drift_slow_tau_s: float = 14400.0


PRESETS = {
    # everything on: used for the paper's main results
    "full": TwinConfig(),
    # cheaper variant for small hosts: shorter Hampel window, no radiation model,
    # coarser CUSUM stride (the sorted-list AQ baseline is replaced by a shorter window)
    "lite": TwinConfig(hampel_window=5, use_radiation=False, cusum_stride_s=60.0,
                       aq_baseline_window_s=1800.0),
    # ablations, used by the benchmark
    "no_gate": TwinConfig(gate_regime=False),
    "beta_pull": TwinConfig(comp_mode="beta_pull"),
    "no_hampel": TwinConfig(hampel_window=3, hampel_k=1e9, floor_t=1e9, floor_p=1e9, floor_aq=1e9),
    "no_radiation": TwinConfig(use_radiation=False),
}


def get_preset(name: str) -> TwinConfig:
    try:
        return PRESETS[name]
    except KeyError as exc:
        raise ValueError(f"unknown preset {name!r}; choose from {sorted(PRESETS)}") from exc


def with_overrides(cfg: TwinConfig, **kw) -> TwinConfig:
    return replace(cfg, **kw)
