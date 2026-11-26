"""Regenerate every result figure / table of the paper.

    python make_figures.py [--out DIR] [day robust regime tables ablate]
                                                # writes DIR/figures/*.pdf|png and DIR/tables/*.tex (default: ./paper_assets)

Inputs : out/results.json (python benchmark.py --seeds 20 --first-seed 100)
         the simulator (single illustrative runs, fixed seeds)
All curves are simulator output with known ground truth, not hardware measurements.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from benchmark import run_system                      # noqa: E402
from sim import Event, Scenario, simulate             # noqa: E402

_ap = argparse.ArgumentParser(description=__doc__.split("Inputs")[0])
_ap.add_argument("parts", nargs="*", help="subset of: day robust regime tables ablate (default: all)")
_ap.add_argument("--out", default=os.path.join(HERE, "paper_assets"), help="output directory")
ARGS = _ap.parse_args()
OUT_FIG = os.path.abspath(os.path.join(ARGS.out, "figures"))
OUT_TAB = os.path.abspath(os.path.join(ARGS.out, "tables"))
os.makedirs(OUT_FIG, exist_ok=True)
os.makedirs(OUT_TAB, exist_ok=True)

# ---- palette (validated: blue/orange/aqua, all-pairs PASS; aqua is < 3:1 -> direct labels + linestyles) ----
BLUE, ORANGE, AQUA = "#2a78d6", "#eb6834", "#1baf7a"
INK, INK2, MUTED, GRID, AXIS = "#0b0b0b", "#52514e", "#898781", "#e1e0d9", "#c3c2b7"
CRIT, SERIOUS, WARN, NEUTRAL = "#d03b3b", "#ec835a", "#fab219", "#e1e0d9"
SURFACE = "#fcfcfb"

plt.rcParams.update({
    "font.family": "Liberation Serif", "font.size": 8, "axes.titlesize": 8, "axes.labelsize": 8,
    "xtick.labelsize": 8, "ytick.labelsize": 8, "legend.fontsize": 8,
    "axes.edgecolor": AXIS, "axes.linewidth": 0.6, "axes.labelcolor": INK2, "xtick.color": INK2, "ytick.color": INK2,
    "text.color": INK, "axes.facecolor": SURFACE, "figure.facecolor": "white", "savefig.facecolor": "white",
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.5, "axes.axisbelow": True,
    "xtick.major.size": 2.5, "ytick.major.size": 2.5, "xtick.major.width": 0.6, "ytick.major.width": 0.6,
    "legend.frameon": False, "pdf.fonttype": 42,
})

W2, W1 = 7.16, 3.45         # IEEE double / single column width, inches
DT = 2.0


def panel_label(ax, s, x=-0.02, y=1.04):
    ax.text(x, y, s, transform=ax.transAxes, fontsize=8, fontweight="bold", color=INK, va="bottom", ha="left")


def save(fig, name):
    fig.savefig(os.path.join(OUT_FIG, name + ".pdf"), bbox_inches="tight", pad_inches=0.02)
    fig.savefig(os.path.join(OUT_FIG, name + ".png"), dpi=600, bbox_inches="tight", pad_inches=0.02)
    plt.close(fig)
    print("wrote", name)


def segments(states):
    seg, start = [], 0
    for i in range(1, len(states) + 1):
        if i == len(states) or states[i] != states[start]:
            seg.append((states[start], start, i))
            start = i
    return seg


STATE_COL = {"NORMAL": NEUTRAL, "WARMUP": "#c3c2b7", "ANOMALY": CRIT, "COOLING_LOST": SERIOUS, "HEAT_RISK": WARN,
             "STORM_RISK": BLUE, "POLLUTION": "#6250d6", "SENSOR_FAULT": "#6250d6"}


# ======================================================================= Fig. A : AC-room outage day
def fig_ac_day(seed=105, t_out=9000.0, dur=1500.0):
    sc = Scenario("ac", seed=seed, events=[Event("ac_outage", t_out, dur)])
    packets, truths = simulate(sc)
    t = np.arange(len(packets)) * DT / 3600.0
    truth = np.array([x["t_true"] for x in truths])
    ref = np.array([p["ext_temp"] for p in packets])
    runs = {s: run_system(s, packets) for s in ("raw", "full")}
    fig = plt.figure(figsize=(W2, 2.75))
    gs = fig.add_gridspec(2, 1, height_ratios=[3.6, 0.95], hspace=0.16, left=0.065, right=0.995, top=0.88, bottom=0.12)
    ax = fig.add_subplot(gs[0])
    sl = slice(None, None, 3)
    ax.axvspan(t_out / 3600, (t_out + dur) / 3600, color="#ece9e1", zorder=0, lw=0)
    ax.plot(t[sl], ref[sl], color=MUTED, lw=0.8, ls=(0, (1, 1.6)), label="Outdoor reference (OpenWeather)")
    ax.plot(t[sl], np.array(runs["raw"]["temp"])[sl], color=AQUA, lw=2.6, alpha=0.55, solid_capstyle="butt", label="Raw BMP280")
    ax.plot(t[sl], truth[sl], color=INK, lw=0.9, label="True room temperature")
    ax.plot(t[sl], np.array(runs["full"]["temp"])[sl], color=BLUE, lw=1.1, label="Atlas")
    ax.set_xlim(0, t[-1]); ax.set_ylim(22, 43)
    ax.set_ylabel("Temperature (°C)")
    ax.tick_params(labelbottom=False)
    ax.text((t_out + dur / 2) / 3600, 42.4, "AC off, 25 min", ha="center", va="top", fontsize=8, color=INK2)
    h, l = ax.get_legend_handles_labels()
    order = [0, 1, 2, 3]
    fig.legend([h[i] for i in order], [l[i] for i in order], loc="upper center", ncol=4, bbox_to_anchor=(0.53, 1.01),
               columnspacing=2.2, handlelength=2.0, fontsize=8)
    panel_label(ax, "(a)", y=1.0, x=-0.055)

    ax2 = fig.add_subplot(gs[1], sharex=ax)
    for st, a, b in segments(runs["full"]["state"]):
        ax2.barh(0, (b - a) * DT / 3600, left=a * DT / 3600, height=0.8, color=STATE_COL.get(st, NEUTRAL), lw=0)
        if st == "COOLING_LOST" and (b - a) * DT > 300:
            ax2.text(b * DT / 3600 + 0.06, 0, f"COOLING LOST, flagged {a * DT - t_out:.0f} s after the outage began", ha="left",
                     va="center", fontsize=8, color=INK)
    ax2.barh(1, dur / 3600, left=t_out / 3600, height=0.8, color="#b9b7ab", lw=0)
    ax2.text((t_out + dur) / 3600 + 0.06, 1, "AC switched off (injected event)", ha="left", va="center", fontsize=8, color=INK)
    ax2.text(1.5, 0, "NORMAL", ha="center", va="center", fontsize=8, color=INK2)
    ax2.set_yticks([0, 1]); ax2.set_yticklabels(["Atlas", "Event"])
    ax2.set_ylim(1.5, -0.5)
    ax2.grid(False); ax2.spines["left"].set_visible(False); ax2.tick_params(axis="y", length=0)
    ax2.set_xlabel("Time (h)")
    panel_label(ax2, "(b)", y=0.92, x=-0.055)
    save(fig, "fig_ac_day")
    full = AtlasRun(packets)
    d = [i for i, r in enumerate(full) if "COOLING_LOST" in r["state"] and i * DT >= t_out]
    print("   outage detect delay (s):", (d[0] * DT - t_out) if d else None)


class AtlasRun(list):
    def __init__(self, packets):
        from config import get_preset
        from twin import AtlasTwin
        tw = AtlasTwin(get_preset("full"))
        super().__init__(tw.update(dict(p)) for p in packets)


# ======================================================================= Fig. B : robustness (3 panels)
def fig_robust(results):
    S = results["summary"]
    fig, axs = plt.subplots(1, 3, figsize=(W2, 2.4), gridspec_kw={"width_ratios": [1.1, 1.15, 1.0], "wspace": 0.36})
    # (a) RMSE bars
    ax = axs[0]
    envs = [("ac_normal", "AC room,\nhot day"), ("ac_s6", "AC\n−6 °C"), ("ac_s12", "AC\n−12 °C"), ("open_normal", "Open\nsite")]
    sysd = [("raw", "Raw sensor", AQUA, "...."), ("full", "Atlas", BLUE, "")]
    x = np.arange(len(envs)); bw = 0.38
    for j, (key, lab, col, hatch) in enumerate(sysd):
        m = [S[e][key]["rmse_mean"] for e, _ in envs]
        s = [S[e][key]["rmse_sd"] for e, _ in envs]
        ax.bar(x + (j - 0.5) * bw, m, bw * 0.92, yerr=s, color=col, edgecolor="white" if not hatch else col, hatch=hatch,
               lw=0.0, error_kw=dict(lw=0.6, capsize=1.2, ecolor=INK2), label=lab, zorder=3)
    ax.set_xticks(x); ax.set_xticklabels([n for _, n in envs], fontsize=8)
    ax.set_ylabel("Temperature RMSE (°C)")
    ax.legend(loc="upper right", handlelength=1.2)
    panel_label(ax, "(a)")
    ax.set_ylim(0, 4.3)

    # (b) storm tendency
    ax = axs[1]
    seed, t_storm = 100, 2.0 * 3600
    sc = Scenario("ac", seed=seed, events=[Event("storm", t_storm, 10800, 8.0)], duration_s=6 * 3600)
    packets, truths = simulate(sc)
    run = AtlasRun(packets)
    t = np.arange(len(packets)) * DT / 3600
    tend = np.array([np.nan if r["tendency_3h"] is None else r["tendency_3h"] for r in run])
    psl = np.array([x["p_sl"] for x in truths])
    k = int(1800 / DT)
    truth_tend = np.full(len(psl), np.nan)
    truth_tend[k:] = (psl[k:] - psl[:-k]) / 1800.0 * 10800.0
    sl = slice(None, None, 5)
    ax.plot(t[sl], truth_tend[sl], color=INK, lw=0.9, label="True (sea-level)")
    ax.plot(t[sl], tend[sl], color=BLUE, lw=1.2, label="Atlas estimate")
    ax.axhline(-3.6, color=CRIT, lw=0.7, ls=(0, (3, 2)))
    ax.axhline(-1.6, color=MUTED, lw=0.7, ls=(0, (3, 2)))
    ax.text(3.85, -3.75, "storm −3.6", ha="center", va="top", fontsize=8, color=INK2)
    ax.text(3.85, -1.75, "watch −1.6", ha="center", va="top", fontsize=8, color=INK2)
    det = [i for i, r in enumerate(run) if "STORM_RISK" in r["flags"] or r["state"] == "STORM_RISK"]
    if det:
        ax.axvline(det[0] * DT / 3600, color=BLUE, lw=0.6, ls=":")
        ax.text(det[0] * DT / 3600 + 0.28, -5.4, "storm risk\nflagged", fontsize=8, color=INK2, va="top", ha="left")
    ax.set_xlim(0, 6); ax.set_ylim(-13, 3)
    ax.set_xlabel("Time (h)"); ax.set_ylabel("3-h pressure change (hPa)")
    ax.legend(loc="upper center", handlelength=1.4, bbox_to_anchor=(0.6, 1.0))
    panel_label(ax, "(b)")
    print("   storm detect delay from onset (s):", det[0] * DT - t_storm if det else None)

    # (c) pollution
    ax = axs[2]
    seed, t_p = 100, 2.5 * 3600
    sc = Scenario("ac", seed=seed, events=[Event("pollution", t_p, 900, 0.15)])
    packets, truths = simulate(sc)
    run = AtlasRun(packets)
    t = np.arange(len(packets)) * DT / 60.0
    aq = np.array([p["aq"] for p in packets])
    base = np.array([r["aq_baseline"] if r["aq_baseline"] is not None else np.nan for r in run])
    sl = slice(None, None, 3)
    lo, hi = int((t_p - 1800) / DT), int((t_p + 2700) / DT)
    ax.axvspan(t_p / 60, (t_p + 900) / 60, color="#ece9e1", lw=0, zorder=0)
    ax.plot(t[lo:hi:2], aq[lo:hi:2], color=AQUA, lw=0.6, label="Raw MQ135")
    ax.plot(t[lo:hi:2], base[lo:hi:2], color=BLUE, lw=1.2, label="Atlas baseline")
    det = [i for i, r in enumerate(run) if r["state"] == "POLLUTION" and i * DT >= t_p]
    if det:
        ax.axvline(det[0] * DT / 60, color=BLUE, lw=0.6, ls=":")
        ax.annotate("POLLUTION\nflagged", xy=(det[0] * DT / 60, 2000), xytext=(122, 2160), fontsize=8, color=INK2,
                    va="bottom", arrowprops=dict(arrowstyle="-", lw=0.5, color=INK2))
    ax.set_xlim(t[lo], t[hi - 1]); ax.set_ylim(1780, 2420)
    ax.set_xlabel("Time (min)"); ax.set_ylabel("MQ135 reading (ADC counts)")
    ax.legend(loc="upper right", handlelength=1.4)
    panel_label(ax, "(c)")
    print("   pollution detect delay (s):", det[0] * DT - t_p if det else None)
    save(fig, "fig_robust")


# ======================================================================= Fig. C : regime evidence
def fig_regime(seed=100):
    cases = [("AC room, hot day", Scenario("ac", seed=seed), "-", 1.1),
             ("AC room, 12 °C milder", Scenario("ac", seed=seed, out_shift_c=-12.0), (0, (4, 1.5)), 1.1),
             ("Open site", Scenario("open", seed=seed), (0, (1, 1.2)), 1.5)]
    fig, axs = plt.subplots(2, 1, figsize=(W1, 2.9), sharex=True, gridspec_kw={"hspace": 0.16})
    for name, sc, ls, lw in cases:
        packets, _ = simulate(sc)
        run = AtlasRun(packets)
        t = np.arange(len(run)) * DT / 3600
        of = np.array([np.nan if r["offset_fast"] is None else r["offset_fast"] for r in run])
        cp = np.array([np.nan if r["coupling"] is None else r["coupling"] for r in run])
        axs[0].plot(t[::5], of[::5], color=INK, ls=ls, lw=lw, label=name)
        axs[1].plot(t[::5], cp[::5], color=INK, ls=ls, lw=lw)
    axs[0].axhspan(-6, 6, color="#ece9e1", lw=0, zorder=0)
    axs[0].axhline(-6, color=CRIT, lw=0.6, ls=(0, (3, 2))); axs[0].axhline(6, color=CRIT, lw=0.6, ls=(0, (3, 2)))
    axs[0].text(5.95, 6.6, "offset limit 6 °C", ha="right", fontsize=8, color=INK2)
    axs[0].set_ylabel("Fast offset (°C)")
    axs[0].set_ylim(-19, 8)
    axs[0].text(0.12, -14.2, "AC room, hot day", fontsize=8, color=INK, va="center")
    axs[0].annotate("AC room, 12 °C milder", xy=(5.45, -5.3), xytext=(5.95, -8.4), fontsize=8, color=INK, va="center", ha="right",
                    arrowprops=dict(arrowstyle="-", lw=0.5, color=INK2, shrinkA=2, shrinkB=1))
    axs[0].text(3.3, 4.3, "Open site", fontsize=8, color=INK, va="center")
    axs[0].tick_params(labelbottom=False)
    axs[1].axhline(0.4, color=CRIT, lw=0.6, ls=(0, (3, 2))); axs[1].axhline(0.6, color=MUTED, lw=0.6, ls=(0, (3, 2)))
    axs[1].text(5.95, 0.37, "decouple below 0.4", fontsize=8, color=INK2, va="top", ha="right")
    axs[1].text(5.95, 0.62, "recouple above 0.6", fontsize=8, color=INK2, va="bottom", ha="right")
    axs[1].set_ylabel("Thermal coupling"); axs[1].set_xlabel("Time (h)")
    axs[1].set_xlim(0, 6); axs[1].set_ylim(-0.6, 1.6)
    panel_label(axs[0], "(a)", x=-0.16); panel_label(axs[1], "(b)", x=-0.16)
    save(fig, "fig_regime")


def ablation_table(results):
    S = results["summary"]
    rows = [("Full Atlas", "full"), ("No regime gate", "no_gate"), ("Adaptive-gain update", "beta_pull"),
            ("No radiation term", "no_radiation"), ("No Hampel stage", "no_hampel"), ("Lite preset", "lite")]
    out = []
    for lab, key in rows:
        v = [S[k][key]["rmse_mean"] for k in ("ac_normal", "ac_s6", "ac_s12", "open_normal")]
        fa = S["ac_s12"][key]["fa_per_day_mean"]
        out.append(f"{lab} & " + " & ".join(f"{x:.2f}" for x in v) + f" & {fa:.1f} \\\\")
    C = ">{\\centering\\arraybackslash}p{0.44in}"
    hdr = ("\\begin{tabular}{@{}>{\\raggedright\\arraybackslash}p{0.85in}" + C * 5 + "@{}}\n\\toprule\n"
           " & \\multicolumn{3}{c}{AC room} & & False \\\\\n\\cmidrule(lr){2-4}\n"
           "Variant & hot day & 6\\,\\textdegree C milder & 12\\,\\textdegree C milder & Open site & alarms per day$^{\\mathrm{a}}$ \\\\\n\\midrule\n")
    with open(os.path.join(OUT_TAB, "tab_ablate.tex"), "w") as f:
        f.write(hdr + "\n".join(out) + "\n\\bottomrule\n\\end{tabular}\n")
    print("wrote ablation table")


# ======================================================================= tables
def fmt(x, d=2):
    return "--" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x:.{d}f}"


def tables(results):
    S, T = results["summary"], results["timing_us"]
    envs = ("ac_normal", "ac_s6", "ac_s12", "open_normal")
    rows = [("ac_normal", "AC room, hot day"), ("ac_s6", "AC room, \\SI{6}{\\degreeCelsius} milder"),
            ("ac_s12", "AC room, \\SI{12}{\\degreeCelsius} milder"), ("open_normal", "Open site")]
    lines = []
    for e, name in rows:
        r, a_ = round(S[e]["raw"]["rmse_mean"], 2), round(S[e]["full"]["rmse_mean"], 2)
        best = min(r, a_)
        cell = lambda v: f"\\textbf{{{v:.2f}}}" if v == best else f"{v:.2f}"
        lines.append(f"{name} & {cell(r)} & {cell(a_)} & {S[e]['full']['fa_per_day_mean']:.1f} \\\\")
    with open(os.path.join(OUT_TAB, "tab_rmse.tex"), "w") as f:
        f.write("\\begin{tabular}{@{}lccc@{}}\n\\toprule\n"
                " & \\multicolumn{2}{c}{RMSE (\\si{\\degreeCelsius})} & Atlas false \\\\\n\\cmidrule(lr){2-3}\n"
                "Scenario & Raw sensor & Atlas & alarms per day \\\\\n\\midrule\n" + "\n".join(lines) + "\n\\bottomrule\n\\end{tabular}\n")
    # detection table
    def row(label, key, sysk="full"):
        a = S[key][sysk]
        return (f"{label} & {100 * a['detect_rate']:.0f}\\% & {fmt(a['delay_median_s'], 0)} & {fmt(a['delay_p90_s'], 0)} \\\\")
    det = [row("AC outage, 25 min", "ac_outage"), row("Pollution, +15\\%", "pollution"),
           row("Frozen sensor", "stuck"), row("Bias step, +2\\,\\textdegree C", "bias_step"),
           row("Storm, 8\\,hPa in 3\\,h", "storm_severe"), row("Storm, 5\\,hPa in 3\\,h", "storm_moderate"),
           row("Drift, 0.5\\,\\textdegree C/h", "drift")]
    with open(os.path.join(OUT_TAB, "tab_detect.tex"), "w") as f:
        f.write("\\begin{tabular}{@{}l>{\\centering\\arraybackslash}p{0.5in}>{\\centering\\arraybackslash}p{0.6in}>{\\centering\\arraybackslash}p{0.95in}@{}}\n\\toprule\n"
                "Event & Detected & Median delay (s) & 90th-percentile delay (s) \\\\\n\\midrule\n" + "\n".join(det) + "\n\\bottomrule\n\\end{tabular}\n")
    with open(os.path.join(OUT_TAB, "tab_timing.tex"), "w") as f:
        f.write("\\begin{tabular}{@{}lcc@{}}\n\\toprule\n & Atlas (full) & Atlas (lite) \\\\\n\\midrule\n"
                f"Time per update (\\si{{\\micro\\second}}) & {T['full']:.0f} & {T['lite']:.0f} \\\\\n"
                f"Share of the two-second period & {100 * T['full'] * 1e-6 / 2:.4f}\\% & {100 * T['lite'] * 1e-6 / 2:.4f}\\% \\\\\n"
                "\\bottomrule\n\\end{tabular}\n")
    print("wrote tables")
    sp = S["spikes"]
    print("spikes:", {k: (round(v['rmse_mean'], 2), v.get('spike_recall'), v.get('spike_fp')) for k, v in sp.items()})


if __name__ == "__main__":
    with open(os.path.join(HERE, "out", "results.json")) as f:
        res = json.load(f)
    which = ARGS.parts or ["day", "robust", "regime", "tables", "ablate"]
    if "day" in which:
        fig_ac_day()
    if "robust" in which:
        fig_robust(res)
    if "regime" in which:
        fig_regime()
    if "tables" in which:
        tables(res)
    if "ablate" in which:
        ablation_table(res)
