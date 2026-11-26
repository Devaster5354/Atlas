"""Atlas digital-shadow dashboard (Streamlit).

    streamlit run app.py                      # opens on the built-in demo scenario (no hardware needed)
    ATLAS_SOURCE=serial streamlit run app.py  # live ESP32 on SERIAL_PORT

Sources: Demo scenario | Live serial | Replay file.  The twin (twin.py) runs in packet
time, so demos can run faster than real time.  Environment overrides for automation:
ATLAS_SOURCE (demo|serial), ATLAS_WARM (packets to pre-run), ATLAS_ENV (ac|open).
"""
from __future__ import annotations

import os
import tempfile
import time
from collections import deque

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

import config
import storage
import weather
from replay import load_packets
from scenarios import MODES, Injector
from serial_manager import ReplaySource, SerialSource, SimSource
from twin import twin_from_env

st.set_page_config(page_title="Atlas Digital Shadow", layout="wide", initial_sidebar_state="expanded")
st.markdown("""
<style>
.block-container {padding-top: 1.2rem;}
.panel {border-radius: 12px; padding: 10px 16px; margin-bottom: 10px; border-left: 5px solid #22c55e;
        background: rgba(127,127,127,0.14);}
.panel.warn {border-left-color: #f59e0b;}
.panel.alert {border-left-color: #ef4444;}
.panel.info {border-left-color: #38bdf8;}
.chip {display:inline-block; padding:2px 10px; border-radius:999px; font-size:0.8rem; margin-right:6px;
       background: rgba(127,127,127,0.25);}
</style>
""", unsafe_allow_html=True)

HIST = 1800                      # samples kept for plotting (1 h at 2 s)
STATE_STYLE = {"NORMAL": ("", "System stable"), "WARMUP": ("info", "Warming up: change detectors muted"),
               "HEAT_RISK": ("warn", "Heat risk"), "POLLUTION": ("warn", "Air-quality event"),
               "COOLING_LOST": ("alert", "Cooling lost"), "STORM_RISK": ("alert", "Storm risk"),
               "ANOMALY": ("alert", "Anomaly")}


# ----------------------------------------------------------------------------- session
def new_session(source_name: str, preset: str, env: str, upload=None):
    old = st.session_state.get("src")
    if old is not None:
        old.close()                                   # release the serial port before a new reader opens it
    st.session_state.twin = twin_from_env(preset)
    st.session_state.hist = deque(maxlen=HIST)
    st.session_state.events = deque(maxlen=200)
    st.session_state.inj = Injector()
    st.session_state.last_state = None
    st.session_state.truth = deque(maxlen=HIST)
    st.session_state.latest = None
    if source_name == "Live serial":
        st.session_state.src = SerialSource()
    elif source_name == "Replay file" and upload is not None:
        suffix = os.path.splitext(upload.name)[1] or ".txt"
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as f:
            f.write(upload.getvalue())
        try:
            packets = load_packets(f.name)
        finally:
            os.unlink(f.name)
        st.session_state.src = ReplaySource(packets, per_poll=20)
    else:
        st.session_state.src = SimSource(env=env, per_poll=20)
    st.session_state.cfg_key = (source_name, preset, env, getattr(upload, "name", None))
    warm = int(os.getenv("ATLAS_WARM", "0"))
    if warm and source_name == "Demo scenario":
        for _ in range(warm // 20):
            step(log=False)


def step(log: bool = True):
    s = st.session_state
    src, tw = s.src, s.twin
    w = weather.fetch() if isinstance(src, SerialSource) else None
    for p in src.poll():
        p = weather.enrich(s.inj.apply(p), w)
        if p.get("new_run"):                          # the source restarted (demo wrap, looped replay)
            s.hist.clear()
            s.truth.clear()
            s.last_state = None
        r = tw.update(p)
        truth = getattr(src, "truth", {})
        r["t_true"] = truth.get("t_true") if isinstance(src, SimSource) else None
        s.hist.append(r)
        s.latest = r
        key = (r["state"], tuple(f for f in r["flags"] if f.startswith(("STUCK", "NOISY", "REF_", "REGIME", "OFFSET"))))
        if key != s.last_state:
            s.events.append({"t": r["t_elapsed"] / 60.0, "state": r["state"], "flags": ", ".join(r["flags"]),
                             "note": "; ".join(r["messages"])})
            s.last_state = key
        if log and s.get("log_db"):
            storage.insert({**r, "ts": r.get("ts", time.time())})


# ----------------------------------------------------------------------------- sidebar
with st.sidebar:
    st.header("Atlas")
    default_src = "Live serial" if os.getenv("ATLAS_SOURCE") == "serial" else "Demo scenario"
    source_name = st.radio("Data source", ["Demo scenario", "Live serial", "Replay file"], key="source",
                           index=["Demo scenario", "Live serial", "Replay file"].index(default_src))
    env = st.selectbox("Scenario site", ["ac", "open"], index=0 if os.getenv("ATLAS_ENV", "ac") == "ac" else 1,
                       format_func=lambda x: "Air-conditioned room" if x == "ac" else "Outdoor / ventilated",
                       disabled=source_name != "Demo scenario", key="env")
    upload = st.file_uploader("Serial log / CSV / atlas.db", type=["txt", "log", "csv", "db"]) if source_name == "Replay file" else None
    presets = list(dict.fromkeys(["full", "lite", "no_gate", "beta_pull"] +
                                 ([config.TWIN_PRESET] if config.TWIN_PRESET in config.PRESETS else [])))
    preset = st.selectbox("Preset", presets, key="preset",
                          index=presets.index(config.TWIN_PRESET) if config.TWIN_PRESET in presets else 0, help=
                          "full = context-aware model; lite = cheaper; no_gate / beta_pull = ablations that switch off the regime gate or use an adaptive-gain update")
    st.session_state.log_db = st.checkbox("Log to SQLite (atlas.db)", value=source_name == "Live serial")
    mode = st.selectbox("What-if scenario", MODES, key="mode")
    if st.button("Restart"):
        st.session_state.pop("cfg_key", None)
    st.caption(f"{config.CITY} | serial {config.SERIAL_PORT} @ {config.SERIAL_BAUD}")

want = (source_name, preset, env, getattr(upload, "name", None))
if st.session_state.get("cfg_key") != want:
    if not (source_name == "Replay file" and upload is None):
        new_session(source_name, preset, env, upload)
if "twin" not in st.session_state:
    st.info("Upload a serial log, CSV or atlas.db to replay it through Atlas.")
    st.stop()
st.session_state.inj.set_mode(mode)


# ----------------------------------------------------------------------------- views
def df_hist() -> pd.DataFrame:
    h = list(st.session_state.hist)
    if not h:
        return pd.DataFrame()
    df = pd.DataFrame(h)
    df["min"] = df["t_elapsed"] / 60.0
    return df.iloc[::max(1, len(df) // 600)]


def layout(fig, h=330, **kw):
    fig.update_layout(template="plotly_dark", height=h, margin=dict(l=10, r=10, t=30, b=10),
                      legend=dict(orientation="h", y=1.12), **kw)
    return fig


def gauge(v, title, lo, hi, steps=None):
    g = {"axis": {"range": [lo, hi]}}
    if steps:
        g["steps"] = steps
    f = go.Figure(go.Indicator(mode="gauge+number", value=v, title={"text": title}, gauge=g))
    f.update_layout(template="plotly_dark", height=210, margin=dict(l=20, r=20, t=70, b=10))
    return f


@st.fragment(run_every=1.0)
def live():
    step()
    r = st.session_state.latest
    if r is None:
        st.write("Waiting for data ...")
        return
    src = st.session_state.src
    cls, text = STATE_STYLE.get(r["state"], ("", r["state"]))
    chips = f"<span class='chip'>regime: {r['regime']}</span><span class='chip'>health {r['health_score']:.0f}</span>" \
            f"<span class='chip'>{src.status}</span>"
    if r.get("ref_ok") is False:
        chips += "<span class='chip'>reference offline</span>"
    msg = " &middot; ".join(r["messages"]) if r["messages"] else ""
    st.markdown(f"<div class='panel {cls}'><b>{r['state']}</b> &mdash; {text}<br>{chips}<br>{msg}</div>",
                unsafe_allow_html=True)

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Sensor T", f"{r['temp']:.2f} °C")
    c2.metric("Shadow T", f"{r['comp_temp']:.2f} °C", f"{r['temp_rate_per_min']:+.2f} °C/min")
    c3.metric("Outdoor reference", f"{r['ext_temp']:.1f} °C" if r.get("ref_ok") else "offline",
              f"offset {r['offset_fast']:+.1f} °C" if r.get("offset_fast") is not None else None, delta_color="off")
    c4.metric("Forecast +10 min", f"{r['pred_temp']:.2f} °C")
    d1, d2, d3 = st.columns(3)
    d1.metric("Station pressure", f"{r['pressure']:.2f} hPa")
    d2.metric("Sea level", f"{r['p_sea_level']:.1f} hPa" if r.get("p_sea_level") else "calibrating",
              f"{r['tendency_3h']:+.1f} hPa/3 h" if r.get("tendency_3h") is not None else None, delta_color="off")
    d3.metric("Air quality (ADC)", f"{r['aq_filt']:.0f}", f"{100 * r['aq_rel']:+.1f} % vs clean baseline" if r.get("aq_baseline") else r["aq_label"],
              delta_color="off")

    g1, g2, g3 = st.columns(3)
    g1.plotly_chart(gauge(r["comp_temp"], "Shadow temperature (°C)", 0, 50), width="stretch", key="g1")
    g2.plotly_chart(gauge(r["pressure"], "Station pressure (hPa)", 900, 1100), width="stretch", key="g2")
    g3.plotly_chart(gauge(r["aq_filt"], "MQ135 (ADC)", 0, 4095, steps=[
        {"range": [0, 1500], "color": "#14532d"}, {"range": [1500, 2500], "color": "#854d0e"},
        {"range": [2500, 4095], "color": "#7f1d1d"}]), width="stretch", key="g3")

    df = df_hist()
    tabs = st.tabs(["Temperature", "Pressure", "Air quality", "Shadow internals", "Events & health", "Map"])
    with tabs[0]:
        f = go.Figure()
        f.add_trace(go.Scatter(x=df["min"], y=df["temp"], name="sensor (raw)", mode="markers", marker=dict(size=3, opacity=0.5)))
        f.add_trace(go.Scatter(x=df["min"], y=df["comp_temp"], name="shadow estimate", line=dict(width=3)))
        f.add_trace(go.Scatter(x=df["min"], y=df["ext_temp"].where(df["ref_ok"]), name="outdoor reference", line=dict(dash="dot")))
        if df["t_true"].notna().any():
            f.add_trace(go.Scatter(x=df["min"], y=df["t_true"], name="ground truth", line=dict(color="#a3e635", width=1)))
        fc = st.session_state.twin.forecast(10)
        if fc:
            t0 = df["min"].iloc[-1]
            f.add_trace(go.Scatter(x=[t0] + [t0 + p["t_s"] / 60 for p in fc], y=[r["comp_temp"]] + [p["temp"] for p in fc],
                                   name="forecast", line=dict(dash="dash", color="#f472b6")))
        f.update_xaxes(title="minutes since start")
        st.plotly_chart(layout(f), width="stretch", key="t_main")
    with tabs[1]:
        f = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.6, 0.4], vertical_spacing=0.08)
        f.add_trace(go.Scatter(x=df["min"], y=df["pressure"], name="station"), row=1, col=1)
        f.add_trace(go.Scatter(x=df["min"], y=df["p_sea_level"], name="sea level (reduced)"), row=1, col=1)
        f.add_trace(go.Scatter(x=df["min"], y=df["ext_press"].where(df["ref_ok"]), name="API (sea level)", line=dict(dash="dot")), row=1, col=1)
        f.add_trace(go.Scatter(x=df["min"], y=df["tendency_3h"], name="3-h tendency (hPa)"), row=2, col=1)
        cfg = st.session_state.twin.cfg
        f.add_hline(y=cfg.storm_tendency_hpa_3h, line_dash="dash", line_color="#ef4444", row=2, col=1)
        f.add_hline(y=cfg.watch_tendency_hpa_3h, line_dash="dot", line_color="#f59e0b", row=2, col=1)
        st.plotly_chart(layout(f, 420), width="stretch", key="t_p")
        h = r["altitude_m"]
        st.caption(f"Tendency class: {r['tendency_label']} | station height "
                   f"{'not yet known' if h is None else f'{h:.0f} m'} ({r['height_source']})")
    with tabs[2]:
        f = go.Figure()
        f.add_trace(go.Scatter(x=df["min"], y=df["aq"], name="raw (10-pt mean)", mode="markers", marker=dict(size=3, opacity=0.5)))
        f.add_trace(go.Scatter(x=df["min"], y=df["aq_corr"], name="filtered / corrected", line=dict(width=3)))
        f.add_trace(go.Scatter(x=df["min"], y=df["aq_baseline"], name="clean baseline (10th pct)", line=dict(dash="dot")))
        st.plotly_chart(layout(f), width="stretch", key="t_aq")
        st.caption("Humidity correction applied: %s. The relative index is judged against the sensor's own clean baseline, "
                   "not against absolute ppm (MQ135 is uncalibrated)." % ("yes (outdoor RH)" if r["aq_rh_applied"] else "no (indoor RH unknown)"))
    with tabs[3]:
        f = make_subplots(rows=3, cols=1, shared_xaxes=True, vertical_spacing=0.07,
                          subplot_titles=("offset to reference (fast) and learned offset", "residual", "CUSUM level (>= 1 alarms)"))
        f.add_trace(go.Scatter(x=df["min"], y=df["offset_fast"], name="sensor - reference"), row=1, col=1)
        f.add_trace(go.Scatter(x=df["min"], y=df["offset"], name="learned offset (coupled only)"), row=1, col=1)
        f.add_trace(go.Scatter(x=df["min"], y=df["residual"], name="residual"), row=2, col=1)
        f.add_trace(go.Scatter(x=df["min"], y=df["cusum"], name="CUSUM"), row=3, col=1)
        f.add_hline(y=1.0, line_dash="dash", line_color="#ef4444", row=3, col=1)
        st.plotly_chart(layout(f, 520), width="stretch", key="t_int")
        cpl = r.get("coupling")
        st.caption(f"Regime {r['regime']} | coupling coefficient {'n/a' if cpl is None else f'{cpl:.2f}'} "
                   "(slope of sensor temperature on reference temperature; ~1 = follows outdoor air, ~0 = decoupled)")
    with tabs[4]:
        a, b, c = st.columns(3)
        a.metric("Health score", f"{r['health_score']:.0f}/100", r["health"], delta_color="off")
        b.metric("Spike rate", f"{100 * r['spike_rate']:.1f} %")
        c.metric("Dropouts", st.session_state.twin.dropouts)
        ev = pd.DataFrame(list(st.session_state.events)[::-1])
        st.dataframe(ev if not ev.empty else pd.DataFrame(columns=["t", "state", "flags", "note"]),
                     width="stretch", hide_index=True)
    with tabs[5]:
        lat = r.get("lat") or config.LAT
        lon = r.get("lon") or config.LON
        st.map(pd.DataFrame({"lat": [lat], "lon": [lon]}), zoom=9)


st.title("Atlas: context-aware digital shadow of the ESP32 weather station")
live()
