"""Atlas -- a context-aware digital shadow of the ESP32 weather station.

Atlas ingests the firmware packet (see parser.py) once per sample and keeps a
small virtual model of the monitored space:

    validate -> Hampel -> scalar Kalman -> coupling regime -> compensation
             -> residual CUSUM -> damped-Holt forecast -> pressure tendency
             -> AQ baseline -> health -> state fusion

Design rule (the lesson of the air-conditioned test room): the outdoor
reference may only *correct* the sensor while the sensor is thermally coupled
to it.  When the room is decoupled (air conditioning, heat source) the offset
to the reference is a property of the space, not an error, so Atlas learns
it, stops pulling the reading towards the reference, and watches for changes
relative to the space's own baseline instead.
"""
from __future__ import annotations

import math
from collections import deque
from typing import Deque, Dict, List, Optional

from atmos import (global_irradiance, radiation_error, sea_level_pressure,
                   station_height_from_reference)
from config import TwinConfig, get_preset
import config as runtime
from filters import (EMA, MEANABS_TO_SIGMA, Cusum, Hampel, HoltDamped, Kalman1D,
                     SlidingQuantile, WindowSlope, median)

SEVERITY = ["ANOMALY", "STORM_RISK", "COOLING_LOST", "HEAT_RISK", "POLLUTION", "NORMAL"]

_alpha = EMA.alpha_from_tau


def twin_from_env(preset: Optional[str] = None, **kw) -> "AtlasTwin":
    """Build a twin from the runtime settings (``TWIN_PRESET`` and ``STATION_HEIGHT_M``)."""
    height = kw.pop("station_height_m", None)
    if height is None and runtime.STATION_HEIGHT_M not in (None, ""):
        try:
            height = float(runtime.STATION_HEIGHT_M)
        except ValueError:
            raise ValueError("STATION_HEIGHT_M must be a number of metres, got %r" % (runtime.STATION_HEIGHT_M,)) from None
    return AtlasTwin(get_preset(preset or runtime.TWIN_PRESET), station_height_m=height, **kw)


class AtlasTwin:
    """Per-sample update cost is O(1) in the window length except for the
    sorted-list quantile used by the air-quality baseline."""

    def __init__(self, cfg: Optional[TwinConfig] = None, preset: str = "full",
                 lat: Optional[float] = None, lon: Optional[float] = None,
                 station_height_m: Optional[float] = None):
        self.cfg = cfg or get_preset(preset)
        self._ctor = dict(cfg=self.cfg, lat=lat, lon=lon, station_height_m=station_height_m)
        c = self.cfg
        self.lat = runtime.LAT if lat is None else lat
        self.lon = runtime.LON if lon is None else lon
        self.n = 0
        self.t = 0.0                      # seconds since start (sum of dt)
        self.last_ts: Optional[float] = None

        # --- channel filters -------------------------------------------------
        self.h_t = Hampel(c.hampel_window, c.hampel_k, c.floor_t)
        self.h_p = Hampel(c.hampel_window, c.hampel_k, c.floor_p)
        self.h_aq = Hampel(c.hampel_window, c.hampel_k, c.floor_aq)
        self.k_t = Kalman1D(c.kq_t, c.kr_t)
        self.k_p = Kalman1D(c.kq_p, c.kr_p)
        self.k_aq = Kalman1D(c.kq_aq, c.kr_aq)

        # --- thermal coupling regime -----------------------------------------------
        self.off_fast = EMA(_alpha(c.dt, c.regime_tau_s))
        self._cm = {"mf": None, "mr": None, "var": 0.0, "cov": 0.0}
        self.coupling: Optional[float] = None       # EW slope of sensor temperature on reference temperature
        self._dec_on = 0.0
        self._dec_off = 0.0
        self._decoupled = False
        self.regime = "COUPLED"
        self.offset = 0.0                  # learned sensor-minus-reference offset (coupled only)
        self.offset_n = 0
        self.offset_slow = EMA(_alpha(c.dt, c.drift_slow_tau_s))
        self.beta = c.beta0
        self.drift_time = 0.0

        # --- temperature residual detector ---------------------------------------------
        self.mu = EMA(_alpha(c.dt, c.baseline_tau_s))
        self.sigma = EMA(_alpha(c.dt, c.scale_tau_s))
        self.cusum_own = Cusum(c.cusum_k, c.cusum_h)
        self.cusum_ref = Cusum(c.cusum_k, c.cusum_h_coupled)
        self.cusum = self.cusum_ref
        self._last_wind: Optional[float] = None
        self._last_clouds: Optional[float] = None
        self._blk_sum = 0.0
        self._blk_t = 0.0
        self.temp_alarm = 0               # +1 rise, -1 drop, 0 none
        self._alarm_clear = 0
        self._alarm_time = 0.0

        # --- forecast --------------------------------------------------------------------
        self.holt = HoltDamped(c.holt_alpha, c.holt_beta, c.holt_phi)

        # --- pressure -------------------------------------------------------------------------
        n_win = max(3, int(round(c.tendency_window_s / c.dt)))
        self.slope_p = WindowSlope(n_win)
        self.height_m: Optional[float] = station_height_m
        self.height_source = "config" if station_height_m is not None else "pending"
        self._height_samples: List[float] = []
        self._storm_run = 0

        # --- air quality ----------------------------------------------------------------------
        self.aq_stride = max(1, int(round(10.0 / c.dt)))
        self.aq_q = SlidingQuantile(max(30, int(c.aq_baseline_window_s / (self.aq_stride * c.dt))))
        self._aq_event_run = 0
        self.aq_event = False
        self._aq_regime = "COUPLED"

        # --- health -------------------------------------------------------------------------------
        self._same: Dict[str, int] = {"t": 0, "p": 0, "aq": 0}
        self._last_raw: Dict[str, Optional[float]] = {"t": None, "p": None, "aq": None}
        self.spikes: Deque[int] = deque(maxlen=c.spike_window)
        self.dropouts = 0
        self._dropout_hold = 0.0

        self._was_warm = True
        self.state = "WARMUP"
        self.flags: List[str] = []
        self.messages: List[str] = []

    def reset(self) -> None:
        """Forget everything and start a fresh warm-up (same configuration)."""
        self.__init__(**self._ctor)

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _ok(v, lo, hi) -> bool:
        return v is not None and not (isinstance(v, float) and math.isnan(v)) and lo <= v <= hi

    def _track_stuck(self, key: str, v: float) -> None:
        last = self._last_raw[key]
        self._same[key] = self._same[key] + 1 if last is not None and v == last else 0
        self._last_raw[key] = v

    # ------------------------------------------------------------------ main step
    def update(self, d: Dict) -> Dict:
        if d.get("new_run"):                 # the source started a new, unrelated recording or scenario
            self.reset()
        c = self.cfg
        ts = d.get("ts")
        if ts is not None and self.last_ts is not None:
            dt = min(max(ts - self.last_ts, 0.1), 120.0)
        else:
            dt = c.dt
        if ts is not None:
            self.last_ts = ts
        gap = dt > c.gap_factor * c.dt
        if gap:
            self.dropouts += 1
            self._dropout_hold = 30.0
        elif self._dropout_hold > 0:
            self._dropout_hold = max(0.0, self._dropout_hold - dt)
        self.n += 1
        self.t += dt
        warm = self.t < c.warmup_s

        flags: List[str] = []
        msgs: List[str] = []

        # ---- 1. validation ---------------------------------------------------------------
        t_raw, p_raw, aq_raw = d.get("temp"), d.get("pressure"), d.get("aq")
        t_ok = self._ok(t_raw, *c.t_range)
        p_ok = self._ok(p_raw, *c.p_range)
        aq_ok = self._ok(aq_raw, *c.aq_range)
        ext_t, ext_p, ext_h = d.get("ext_temp"), d.get("ext_press"), d.get("ext_hum")
        # firmware sends zeros when WiFi/API failed; host may also say so explicitly
        ref_ok = bool(d.get("ext_ok", True)) and self._ok(ext_t, -60.0, 65.0) and self._ok(ext_p, 300.0, 1100.0)
        if not (t_ok and p_ok and aq_ok):
            flags.append("INVALID_READING")

        if t_ok:
            self._track_stuck("t", t_raw)
        if p_ok:
            self._track_stuck("p", p_raw)
        if aq_ok:
            self._track_stuck("aq", aq_raw)

        # ---- 2. temperature: Hampel -> Kalman ----------------------------------------------------
        if t_ok:
            t_in = t_raw - c.t_bias
            t_h, t_out = self.h_t.update(t_in)
            t_f = self.k_t.update(t_h, missing=t_out)
            self.spikes.append(1 if t_out else 0)
        else:
            t_f = self.k_t.x if self.k_t.x is not None else float("nan")
            t_out = False
        # ---- 3. pressure ----------------------------------------------------------------------------
        if p_ok:
            p_h, p_out = self.h_p.update(p_raw)
            p_f = self.k_p.update(p_h, missing=p_out)
        else:
            p_f = self.k_p.x if self.k_p.x is not None else float("nan")
            p_out = False
        # ---- 4. air quality --------------------------------------------------------------------------
        if aq_ok:
            a_h, a_out = self.h_aq.update(aq_raw)
            aq_f = self.k_aq.update(a_h, missing=a_out)
        else:
            aq_f = self.k_aq.x if self.k_aq.x is not None else float("nan")

        # ---- 5. thermal coupling regime ----------------------------------------------------------------
        a_dt = lambda tau: _alpha(dt, tau)
        offset_now = (t_f - ext_t) if (ref_ok and t_ok) else None
        if offset_now is not None:
            self.off_fast.alpha = a_dt(c.regime_tau_s)
            of = self.off_fast.update(offset_now)
            # coupling coefficient: EW regression slope of sensor on reference
            cm = self._cm
            if not warm:                                   # boot self-heating would bias the regression
                if cm["mf"] is None:
                    cm["mf"], cm["mr"] = t_f, ext_t
                else:
                    a = a_dt(c.coupling_tau_s)
                    df, dr = t_f - cm["mf"], ext_t - cm["mr"]
                    cm["mf"] += a * df
                    cm["mr"] += a * dr
                    cm["var"] = (1 - a) * (cm["var"] + a * dr * dr)
                    cm["cov"] = (1 - a) * (cm["cov"] + a * df * dr)
            ready = self.t > c.warmup_s + c.coupling_burn_s
            self.coupling = (cm["cov"] / cm["var"]) if (cm["var"] > c.coupling_min_var and ready) else None
            if c.gate_regime:
                cpl = self.coupling
                enter = abs(of) > c.regime_abs_c or (cpl is not None and cpl < c.coupling_low)
                leave = abs(of) < c.regime_abs_c and cpl is not None and cpl > c.coupling_high
                if abs(of) > c.regime_abs_c and not self._decoupled:
                    # an offset this large cannot be self-heating: no persistence needed
                    self._decoupled, self._dec_on, self._dec_off = True, 0.0, 0.0
                elif not self._decoupled:
                    self._dec_on = self._dec_on + dt if enter else 0.0
                    if self._dec_on >= c.regime_enter_s:
                        self._decoupled, self._dec_on, self._dec_off = True, 0.0, 0.0
                else:
                    self._dec_off = self._dec_off + dt if leave else 0.0
                    if self._dec_off >= c.regime_exit_s:
                        self._decoupled, self._dec_on, self._dec_off = False, 0.0, 0.0
            self.regime = "COUPLED" if not self._decoupled else ("COOLED" if of < 0 else "HEATED")
        else:
            of = self.off_fast.x
        coupled = self.regime == "COUPLED"

        # ---- 6. radiation term and compensation ------------------------------------------------------------
        ghi = 0.0
        rad = 0.0
        if c.use_radiation and coupled and t_ok and ts is not None:
            wind = d.get("ext_wind") if d.get("ext_wind") is not None else self._last_wind
            clouds = d.get("ext_clouds") if d.get("ext_clouds") is not None else self._last_clouds
            if d.get("ext_wind") is not None:
                self._last_wind = d["ext_wind"]
            if d.get("ext_clouds") is not None:
                self._last_clouds = d["ext_clouds"]
            ghi = d.get("ghi")
            if ghi is None:
                ghi = global_irradiance(ts, self.lat, self.lon, clouds)
            rad = radiation_error(ghi, wind, c.kappa_rad, c.wind_v0)
        y = t_f - rad if t_ok else t_f

        if not warm and self._was_warm:
            self.offset_n = min(self.offset_n, 30)       # forget most of the boot self-heating transient
        self._was_warm = warm
        learn = ref_ok and t_ok and coupled and c.comp_mode != "none"
        if learn and c.comp_mode == "complementary":
            innov = y - ext_t - self.offset
            if self.offset_n > 30:
                innov = max(-c.offset_clip_c, min(c.offset_clip_c, innov))
            gain = max(a_dt(c.offset_tau_s), 1.0 / (self.offset_n + 1))
            self.offset += gain * innov
            self.offset_n += 1
            self.offset_slow.update(self.offset)
        elif learn and c.comp_mode == "beta_pull":
            e = ext_t - y
            self.beta = float(min(max(self.beta + c.beta_mu * e, c.beta_bounds[0]), c.beta_bounds[1]))

        if t_ok:
            if coupled and c.comp_mode == "complementary":
                t_comp = y - self.offset
            elif coupled and c.comp_mode == "beta_pull" and ref_ok:
                t_comp = y + self.beta * (ext_t - y)
            else:
                t_comp = t_f
        else:
            t_comp = t_f

        # ---- 7. temperature residual detector ---------------------------------------------------------------------
        mu = self.mu.x
        if mu is None and t_ok:
            self.mu.update(t_f)
            mu = t_f
        residual = None
        detect_t = False
        if t_ok:
            if coupled and ref_ok and c.comp_mode == "complementary":
                residual = y - ext_t - self.offset          # innovation w.r.t. the reference
                # run only while the sensor is known to follow the reference (or after a long grace period
                # in which the weather was too flat to tell)
                known = (self.coupling is not None and self.coupling > c.coupling_high) or \
                        (self.coupling is None and self.t > c.coupling_grace_s)
                detect_t = self.offset_n > 60 and known
            elif not coupled:
                residual = t_f - mu                         # change w.r.t. the space's own baseline
                detect_t = True
        sig = self.sigma.x if self.sigma.x is not None else c.scale_floor_c
        sig_eff = max(sig, c.scale_floor_coupled_c if coupled else c.scale_floor_c)
        if residual is not None and self.temp_alarm == 0:
            self.sigma.alpha = a_dt(c.scale_tau_s)
            self.sigma.update(abs(residual) * MEANABS_TO_SIGMA)
        if t_ok and self.temp_alarm == 0:
            self.mu.alpha = a_dt(c.baseline_tau_s)
            self.mu.update(t_f)

        want = self.cusum_ref if coupled else self.cusum_own
        if want is not self.cusum:
            self.cusum.reset()
            self.cusum = want
            self.temp_alarm = 0
            self._blk_sum = self._blk_t = 0.0
        alarm_changed = False
        if residual is not None and not warm and detect_t:
            self._blk_sum += residual * dt
            self._blk_t += dt
            if self._blk_t >= c.cusum_stride_s:
                z = (self._blk_sum / self._blk_t) / sig_eff
                self._blk_sum = self._blk_t = 0.0
                pos, neg = self.cusum.update(z)
                if self.temp_alarm == 0:
                    if pos or neg:
                        self.temp_alarm = 1 if pos else -1
                        self._alarm_clear = 0
                        self._alarm_time = 0.0
                        alarm_changed = True
                else:
                    self._alarm_time += c.cusum_stride_s
                    self._alarm_clear = self._alarm_clear + 1 if abs(z) < 1.0 else 0
                    if self._alarm_clear >= 3 or self._alarm_time > 1800.0:
                        self.cusum.reset()
                        self.temp_alarm = 0
                        if self._alarm_time > 1800.0 and t_ok:
                            self.mu.x = t_f                    # accept the new level as the baseline
        elif warm or not detect_t:
            self.cusum.reset()
            self._blk_sum = self._blk_t = 0.0
            if self.temp_alarm:
                self.temp_alarm = 0

        # ---- 8. forecast ---------------------------------------------------------------------------------------------
        if t_ok:
            self.holt.update(t_comp)
        h_steps = max(1, int(round(c.horizon_s / c.dt)))
        t_pred = self.holt.forecast(h_steps)
        if t_pred is None:
            t_pred = t_comp
        t_rate_min = self.holt.trend * 60.0 / c.dt          # degC / min

        # ---- 9. pressure: tendency, sea-level reduction, station height ----------------------------------------------
        slope = self.slope_p.update(p_f) if p_ok else None
        tend3 = slope * (10800.0 / c.dt) if slope is not None else None   # hPa per 3 h
        p_rate_h = slope * 3600.0 / c.dt if slope is not None else 0.0     # hPa per hour
        t_col = ext_t if ref_ok else t_f                                    # reduction uses the outdoor air column
        if self.height_m is None and ref_ok and p_ok:
            self._height_samples.append(station_height_from_reference(p_f, ext_p, t_col))
            if len(self._height_samples) >= c.height_cal_samples:
                self.height_m = median(self._height_samples)
                self.height_source = "auto"
                self._height_samples = []
        p_sl = sea_level_pressure(p_f, self.height_m, t_col) if (self.height_m is not None and p_ok) else None
        p_resid = (p_sl - ext_p) if (p_sl is not None and ref_ok) else None
        storm_now = bool(tend3 is not None and tend3 <= c.storm_tendency_hpa_3h)
        self._storm_run = self._storm_run + 1 if storm_now else 0
        storm = self._storm_run >= max(1, int(round(60.0 / c.dt))) and not warm
        if tend3 is None:
            tend_label = "LEARNING"
        elif tend3 <= c.storm_tendency_hpa_3h:
            tend_label = "FALLING QUICKLY"
        elif tend3 <= c.watch_tendency_hpa_3h:
            tend_label = "FALLING"
        elif tend3 >= -c.watch_tendency_hpa_3h:
            tend_label = "RISING"
        else:
            tend_label = "STEADY"

        # ---- 10. air quality baseline and event ---------------------------------------------------------------------------
        if self.regime != self._aq_regime:             # context changed: the humidity correction and the clean level change with it
            self._aq_regime = self.regime
            self.aq_q = SlidingQuantile(self.aq_q.window)
            self._aq_event_run = 0
            self.aq_event = False
        rh_ok = ref_ok and ext_h is not None and 0.0 < ext_h <= 100.0
        rh_applied = bool(c.use_rh_correction and coupled and rh_ok)
        aq_c = aq_f / (1.0 + c.rh_coeff * (ext_h - 50.0)) if (rh_applied and aq_ok) else aq_f
        aq_state = "LEARNING"
        aq_z = 0.0
        aq_rel = 0.0
        q10 = None
        if aq_ok:
            if self.n % self.aq_stride == 0 and not self.aq_event:
                self.aq_q.update(aq_c)
            if len(self.aq_q) >= 60:
                q10 = self.aq_q.quantile(c.aq_baseline_q)
                q25, q50, q75 = (self.aq_q.quantile(x) for x in (0.25, 0.5, 0.75))
                sig_aq = max(c.floor_aq, (q75 - q25) / 1.349)
                aq_z = (aq_c - q50) / sig_aq
                aq_rel = aq_c / q10 - 1.0 if q10 else 0.0
                aq_state = "OK"
                hit = aq_z > c.aq_event_z and aq_rel > c.aq_rise_min_frac
                self._aq_event_run = self._aq_event_run + 1 if hit else 0
                if self._aq_event_run >= c.aq_event_n:
                    self.aq_event = True
                elif self.aq_event and not hit and aq_z < c.aq_event_z * 0.5:
                    self.aq_event = False
        if math.isnan(aq_f):
            aq_label = "Unknown"
        else:
            aq_label = "Clean" if aq_f < 1500 else ("Moderate" if aq_f < 2500 else "Poor")

        # ---- 11. health ----------------------------------------------------------------------------------------------------------
        # Temperature is quantised to 0.01 C and can repeat for minutes in a still room, so it needs a much
        # longer run than the noisy pressure and air-quality channels before it counts as frozen.
        stuck_limit = {"t": c.stuck_n_t, "p": c.stuck_n, "aq": c.stuck_n}
        stuck = [k for k in ("t", "p", "aq") if self._same[k] >= stuck_limit[k]]
        spike_rate = (sum(self.spikes) / len(self.spikes)) if len(self.spikes) >= 30 else 0.0
        noisy = spike_rate > c.spike_rate_limit
        offset_drift = False
        if (coupled and c.comp_mode == "complementary" and self.offset_n > 3600 / c.dt and self.offset_slow.x is not None
                and self.coupling is not None and self.coupling > c.coupling_high):
            if abs(self.offset - self.offset_slow.x) > c.drift_theta_c:
                self.drift_time += dt
            else:
                self.drift_time = 0.0
            offset_drift = self.drift_time > 600.0
        else:
            self.drift_time = 0.0
        score = 100.0
        score -= 40.0 * len(stuck)
        score -= 25.0 if "INVALID_READING" in flags else 0.0
        score -= 30.0 if noisy else 0.0
        score -= 20.0 if offset_drift else 0.0
        score -= 10.0 if not ref_ok else 0.0
        score -= 10.0 if self._dropout_hold > 0 else 0.0
        score = max(0.0, score)
        health = "GOOD" if score >= 80 else ("DEGRADED" if score >= 50 else "FAULT")
        if stuck:
            health = "STUCK" if health != "FAULT" else "FAULT"

        # ---- 12. state fusion --------------------------------------------------------------------------------------------------------
        if stuck:
            flags.append("STUCK_" + "+".join(s.upper() for s in stuck))
        if noisy:
            flags.append("NOISY")
        if offset_drift:
            flags.append("OFFSET_DRIFT")
        if not ref_ok:
            flags.append("REF_OFFLINE")
        if self._dropout_hold > 0:
            flags.append("DROPOUT")
        active = set()
        if stuck or noisy or offset_drift or "INVALID_READING" in flags:
            active.add("ANOMALY")
        if self.temp_alarm:
            flags.append("TEMP_SHIFT_UP" if self.temp_alarm > 0 else "TEMP_SHIFT_DOWN")
            if coupled:
                active.add("ANOMALY")
                msgs.append("Sensor deviates from the outdoor reference beyond its learned offset")
            elif self.temp_alarm > 0:
                active.add("COOLING_LOST" if self.regime == "COOLED" else "ANOMALY")
                msgs.append("Temperature rising against the space's own baseline"
                            + (" - cooling may have stopped (AC off?)" if self.regime == "COOLED" else ""))
        if storm:
            active.add("STORM_RISK")
            msgs.append("Pressure falling quickly (%.1f hPa/3 h)" % tend3)
        if (t_pred is not None and not math.isnan(t_pred) and t_pred > c.heat_threshold_c and not warm):
            active.add("HEAT_RISK")
            msgs.append("Forecast %.1f C within %d min" % (t_pred, c.horizon_s // 60))
        if self.aq_event and not warm:          # the MQ135 is still pre-heating during warm-up
            active.add("POLLUTION")
            msgs.append("Air-quality signal %.0f %% above the clean baseline" % (100 * aq_rel))
        if ref_ok and ext_t is not None and ext_t >= c.outdoor_heat_c:
            flags.append("OUTDOOR_HEAT")
        if self.regime != "COUPLED":
            flags.append("REGIME_" + self.regime)
            msgs.append("Sensor decoupled from outdoor air (offset %+.1f C): reference correction paused" % (of if of is not None else float("nan")))
        for s in SEVERITY:
            if s in active:
                state = s
                break
        else:
            state = "NORMAL"
        if warm and state == "NORMAL":
            state = "WARMUP"
        flags.extend(sorted(active - {state}) if state != "NORMAL" else [])
        if state not in ("NORMAL", "WARMUP"):
            flags.insert(0, state)
        self.state, self.flags, self.messages = state, flags, msgs

        anomaly_score = max(self.cusum.level, abs(aq_z) / max(c.aq_event_z, 1e-9) if aq_state == "OK" else 0.0,
                            1.0 if (stuck or noisy) else 0.0)
        out = dict(d)
        out.update({
            "comp_temp": t_comp, "beta": self.beta, "state": state, "health": health, "pred_temp": t_pred,
            "anomaly_score": anomaly_score,
            "temp_filt": t_f, "t_rad": rad, "ghi": ghi, "regime": self.regime, "offset": self.offset,
            "offset_fast": of, "coupling": self.coupling, "ref_ok": ref_ok, "residual": residual,
            "temp_alarm": self.temp_alarm, "cusum": self.cusum.level,
            "temp_rate_per_min": t_rate_min, "pressure_rate_per_h": p_rate_h, "tendency_3h": tend3,
            "tendency_label": tend_label, "p_sea_level": p_sl, "p_resid": p_resid,
            "altitude_m": self.height_m, "height_source": self.height_source,
            "aq_filt": aq_f, "aq_corr": aq_c, "aq_state": aq_state, "aq_z": aq_z, "aq_rel": aq_rel,
            "aq_label": aq_label, "aq_baseline": q10, "aq_rh_applied": rh_applied,
            "health_score": score, "spike_rate": spike_rate, "outlier": bool(t_out),
            "flags": list(flags), "messages": list(msgs), "warmup": warm, "t_elapsed": self.t,
        })
        return out

    # --------------------------------------------------------------------- what-if
    def forecast(self, minutes: float = 10.0, step_s: float = 30.0) -> List[Dict[str, float]]:
        """Predicted temperature (damped Holt) and pressure (tendency) path for the dashboard."""
        c = self.cfg
        out = []
        if self.holt.level is None:
            return out
        p0 = self.k_p.x
        n = int(minutes * 60 / step_s)
        slope_now = self.slope_p.current if self.slope_p.ready else 0.0
        for i in range(1, n + 1):
            steps = max(1, int(round(i * step_s / c.dt)))
            out.append({"t_s": i * step_s, "temp": self.holt.forecast(steps),
                        "pressure": (p0 + slope_now * steps) if p0 is not None else None})
        return out
