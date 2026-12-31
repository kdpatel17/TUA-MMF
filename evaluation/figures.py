"""Draw the figures used in docs/ from the measured results.   python -m evaluation.figures [slip step factors live two_cars slope axles remote witness hub long_delay]"""
from __future__ import annotations

import json
import pickle
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import matplotlib
import numpy as np

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from evaluation.data import CACHE, RESULTS, comma2k19, nuscenes, split
from evaluation.run_clock import PAIRS, job
from evaluation.run_slip import BINS

OUT = Path(__file__).resolve().parent.parent / "docs" / "figures"
BLUE, ORANGE, INK, MUTED, GRID = "#257de0", "#f47230", "#191919", "#666666", "#e6e6e6"
plt.rcParams.update({"font.family": "Segoe UI", "font.size": 10, "axes.edgecolor": GRID, "axes.labelcolor": MUTED,
                     "xtick.color": MUTED, "ytick.color": MUTED, "text.color": INK, "axes.spines.top": False,
                     "axes.spines.right": False, "axes.spines.left": False, "axes.grid": True, "axes.grid.axis": "y",
                     "grid.color": GRID, "grid.linewidth": 1, "xtick.major.size": 0, "ytick.major.size": 0,
                     "axes.axisbelow": True, "axes.titlesize": 11, "axes.titleweight": "semibold", "axes.titlelocation": "left"})


def line(ax, x, y, color, label, at=-1, dy=8, marker=True):
    ax.plot(x, y, color=color, lw=2, solid_capstyle="round", label=label,
            marker="o" if marker else None, ms=8, mec="white", mew=1.5)
    ax.annotate(label, (x[at], y[at]), textcoords="offset points", xytext=(0, dy), color=INK, ha="right" if at == -1 else "center",
                va="bottom" if dy > 0 else "top", fontsize=9.5)


def slip_figure():
    d = json.loads((RESULTS / "slip.json").read_text())
    fig, (a, b) = plt.subplots(1, 2, figsize=(10, 3.9), constrained_layout=True)
    x = [f"{lo}–{hi}" for lo, hi in zip(BINS, BINS[1:])]
    q = d["native_lag"]["test"]
    line(a, range(5), q["wheel"]["by_speed"], BLUE, "raw wheel speed")
    line(a, range(5), q["slip corrected"]["by_speed"], ORANGE, "slip-corrected")
    a.set(title="Wheel speed looks early, and more so when faster", xlabel="mean speed of the recording (m/s)",
          ylabel="apparent wheel lead over GNSS pose (ms)", ylim=(-15, 125), xlim=(-0.3, 4.3))
    a.set_xticks(range(5), x)
    c = d["control_vs_raw_gnss"]
    line(b, range(4), c["wheel"]["by_speed_quartile"], BLUE, "wheel speed")
    line(b, range(4), c["imu"]["by_speed_quartile"], ORANGE, "accelerometer", dy=-10)
    b.set(title="The accelerometer shows no such drift", xlabel="recordings grouped by speed quartile",
          ylabel="lead over raw GNSS Doppler (ms)", ylim=(100, 320), xlim=(-0.3, 3.3))
    b.set_xticks(range(4), ["slowest", "2nd", "3rd", "fastest"])
    fig.savefig(OUT / "slip.png", dpi=170)


def step_figure():
    slip, models = pickle.loads(CACHE.joinpath("models.pkl").read_bytes())
    clock = json.loads((RESULTS / "clock.json").read_text())
    mini = nuscenes("nuscenes")
    seen = {r["name"] for r in mini}
    data = {("nuscenes", "camera yaw rate"): split([r for r in nuscenes("nuscenes_trainval01") if r["name"] not in seen])[1] + mini,
            ("comma2k19", "fused pose speed"): split([r for r in comma2k19() if np.std(r["pose_v"]) > 0.5])[1]}
    fig, axes = plt.subplots(1, 2, figsize=(10, 3.9), constrained_layout=True, sharey=True)
    with ProcessPoolExecutor(6) as ex:
        for ax, ((ds, name), recs), end, title in zip(axes, data.items(), (9, 28), ("Camera clock (nuScenes)", "GNSS-pose clock (comma2k19)")):
            key, kind, _, w, s = PAIRS[ds][name]
            args = [(r, key, kind, slip[ds], models[ds, name], models.get((ds, name, "plain")), w, s) for r in recs]
            res = [o for o in ex.map(job, args, chunksize=4) if o]
            grid = np.arange(-3, end + 0.01, 0.1)
            for m, color, label in (("window", BLUE, "sliding window"), ("ours", ORANGE, "this work")):
                const = 1e-3 * clock[f"{ds} | {name}"]["rows"][f"dev/{m}"]["latency_ms"]
                E = []
                for o in res:
                    h = o[0.1][m + " live"]
                    if len(h) and h[0, 0] < o[0.1]["mid"] - 3:
                        j = np.searchsorted(h[:, 0], o[0.1]["mid"] + grid, side="right") - 1
                        j = np.maximum(j, 0)
                        stale = (h[j, 0] < o[0.1]["mid"]) & (grid >= 0)  # last output is from before the step
                        E.append(np.abs(h[j, 1] - const - 0.1 * stale) * 1e3)
                line(ax, grid, np.median(E, 0), color, label, dy=20 if m == "window" else 7, marker=False)
            ax.axvline(0, color=MUTED, lw=1.5, ls=(0, (4, 2.7)))
            ax.annotate("100 ms clock step", (0, 121), textcoords="offset points", xytext=(5, 0), color=MUTED, fontsize=9.5)
            ax.set(title=title, xlabel="seconds since the step", ylim=(0, 130), xlim=(-3, end))
    axes[0].set_ylabel("median absolute offset error (ms)")
    fig.savefig(OUT / "step.png", dpi=170)


def sideways(ax, rows):
    """Horizontal chart with one named row per entry, first one on top."""
    ax.set_yticks(range(len(rows)), rows)
    ax.set_ylim(len(rows) - 0.5, -0.6)
    ax.tick_params(axis="y", labelcolor=INK)
    ax.grid(axis="y", visible=False)
    ax.grid(axis="x", visible=True)


def factors_figure():
    """How much each timing error costs, and what is left after the repair."""
    q = json.loads((RESULTS / "factors.json").read_text())["tracking"]
    names = {"constant offset, stamp too new": "constant offset, stamp {:g} ms too new", "constant offset, stamp too old": "constant offset, stamp {:g} ms too old",
             "clock step": "clock step of +{:g} ms", "data older, stamps regular": "data {:g} ms older, stamps regular",
             "position in the sweep": "position in the sweep, ±{:g} ms", "jitter": "jitter, std {:g} ms", "drift": "drift of {:g} ms in a scene",
             "late, stamp right": "{:g} ms later, stamp right", "messages lost": "{:g} % of messages lost"}
    rows = sorted(q["factors"].items(), key=lambda x: -x[1]["practical_ignored"])
    fig, ax = plt.subplots(figsize=(10, 4.7), constrained_layout=True)
    top = max(o["practical_ignored"] for _, o in rows) * 1e3
    for i, (f, o) in enumerate(rows):
        for dy, key, color in ((-0.17, "practical_ignored", BLUE), (0.17, "practical_corrected", ORANGE)):
            x = 1e3 * o[key]
            ax.barh(i + dy, max(x, 0.0), height=0.3, color=color, label=None if i else {"practical_ignored": "stamps trusted", "practical_corrected": "this work"}[key])
            ax.annotate(f"{x:.1f}", (max(x, 0.0), i + dy), textcoords="offset points", xytext=(5, 0), va="center", color=INK, fontsize=9)
    sideways(ax, [names[f].format(o["practical_size"] * (100 if f == "messages lost" else 1000)) for f, o in rows])
    ax.set(title="Errors that all messages share do the damage", xlim=(0, 1.08 * top),
           xlabel=f"rise in position RMSE (mm), on top of {1e3 * q['clean_rmse']:.0f} mm without timing error")
    ax.legend(frameon=False, loc="lower right")
    fig.savefig(OUT / "factors.png", dpi=170)


def live_figure():
    """Every event against every method: where does each one fail?"""
    methods = {"window": "sliding\nwindow", "arrival times only (Olson 2010)": "arrival\ntimes only", "motion only": "motion\nonly",
               "motion, stamped on arrival": "motion,\nstamped on\narrival", "both, with arrival times": "this work"}
    events = {"nothing": "no event", "clock step +100 ms": "clock step, 100 ms ahead", "clock step -100 ms": "clock step, 100 ms back",
              "1 s of messages lost": "messages lost for 1 s", "1 s of messages stuck, then a burst": "messages stuck for 1 s, then a burst",
              "transport 100 ms slower": "transport 100 ms slower", "data 100 ms older, stamps regular": "data 100 ms older, stamps regular"}
    shades = matplotlib.colors.LinearSegmentedColormap.from_list("blue", ["#f3f8fe", "#a9cdf6", BLUE, "#0f4f9a"])
    fig, axes = plt.subplots(1, 2, figsize=(10, 4.3), constrained_layout=True, sharey=True)
    for ax, (ds, pair, title) in zip(axes, (("nuscenes", "camera yaw rate", "Camera (nuScenes)"), ("comma2k19", "fused pose speed", "GNSS pose (comma2k19)"))):
        d = json.loads((RESULTS / f"uncertain_{ds}.json").read_text())[pair]
        z = np.array([[d[e][m]["mean_ms"] for m in methods] for e in events])
        ax.pcolormesh(np.arange(len(methods) + 1) - 0.5, np.arange(len(events) + 1) - 0.5, z, cmap=shades, vmin=0, vmax=100, edgecolor="white", lw=2)
        for (i, j), x in np.ndenumerate(z):
            ax.text(j, i, f"{x:.0f}" if x >= 10 else f"{x:.1f}", ha="center", va="center", color="white" if x > 45 else INK,
                    weight="semibold" if j == len(methods) - 1 else "normal")
        ax.set(title=f"{title}, {d['nothing']['n']} recordings", xlim=(-0.5, len(methods) - 0.5), ylim=(len(events) - 0.5, -0.5))
        ax.set_xticks(range(len(methods)), methods.values(), color=INK, fontsize=9)
        ax.set_yticks(range(len(events)), events.values(), color=INK)
        ax.xaxis.tick_top()
        ax.grid(False)
        ax.spines["bottom"].set_visible(False)
    fig.supxlabel("mean timing error per message in the 10 s after the event (ms)", color=MUTED, fontsize=10)
    fig.savefig(OUT / "live.png", dpi=170)


def two_cars_figure():
    """Wheel lead by speed on both cars, held-out half (docs/04)."""
    cars = {"First car (Toyota RAV4)": "slip.json", "Second car (Honda Civic)": "second_car/onboard/wheel_slip.json"}
    fig, axes = plt.subplots(1, 2, figsize=(10, 3.9), constrained_layout=True, sharey=True)
    for ax, (title, file) in zip(axes, cars.items()):
        q = json.loads((RESULTS / file).read_text())["native_lag"]["test"]
        for key, color, label in (("wheel", BLUE, "raw wheel speed"), ("slip corrected", ORANGE, "slip-corrected")):
            y = np.array(q[key]["by_speed"])
            top = int(np.nanargmax(y))
            line(ax, np.arange(5), y, color, label, at=1 if key == "slip corrected" else -1 if top == 4 else top)
        ax.set(title=f"{title}, {q['n']} recordings", xlabel="mean speed of the recording (m/s)", xlim=(-0.3, 4.3))
        ax.set_xticks(range(5), [f"{lo}–{hi}" for lo, hi in zip(BINS, BINS[1:])])
    axes[0].set_ylabel("apparent wheel lead over GNSS pose (ms)")
    lo, hi = axes[0].get_ylim()
    axes[0].set_ylim(lo - 5, hi + 12)  # room for the labels
    fig.savefig(OUT / "two_cars.png", dpi=170)


def slope_figure():
    """How strongly the wheels follow the road slope, against what a clock error and slip would give (docs/04)."""
    cars = {"First car (Toyota RAV4)": "slope.json", "Second car (Honda Civic)": "second_car/own/slope.json"}
    kinds = {"wheel, all drives": ("measured against {}", BLUE, BLUE), "imitated clock error": ("a clock error would give", MUTED, "white"),
             "imitated slip": ("slip would give", MUTED, "white")}
    refs = ("fused pose", "raw GNSS")
    fig, axes = plt.subplots(1, 2, figsize=(10, 3.7), constrained_layout=True, sharex=True, sharey=True)
    for ax, (title, file) in zip(axes, cars.items()):
        d = json.loads((RESULTS / file).read_text())
        rows = [(r, k) for r in refs for k in kinds]
        for i, (r, k) in enumerate(rows):
            o, (_, color, face) = d[r][k]["on road slope"], kinds[k]
            lo, hi = 1e3 * np.array(o["ci"])
            ax.plot([lo, hi], [i, i], color=color, lw=2, solid_capstyle="round")
            ax.plot(1e3 * o["kappa"], i, "o", ms=8, mfc=face, mec=color, mew=1.5)
            ax.annotate(f"{1e3 * o['kappa']:.1f}", (max(hi, 1e3 * o["kappa"]), i), textcoords="offset points", xytext=(9, 0), va="center", color=INK, fontsize=9.5)
        sideways(ax, [kinds[k][0].format(r) for r, k in rows])
        ax.axvline(0, color=MUTED, lw=1)
        ax.axhline(2.5, color=GRID, lw=1)
        ax.set(title=title, xlim=(-0.4, 5.2), xlabel="constant on the road slope, 95 % interval (0.001 s²/m)")
    fig.savefig(OUT / "slope.png", dpi=170)


def axles_figure():
    """Front against rear wheels on the first car: slip, and what it does to the window search (docs/01)."""
    d = json.loads((RESULTS / "slope.json").read_text())
    rows = {"rear wheels": "rear wheels alone", "mean of all wheels": "wheel, all drives", "front wheels": "front wheels alone"}
    fig, (a, b) = plt.subplots(1, 2, figsize=(10, 2.9), constrained_layout=True, sharey=True)
    for i, (name, key) in enumerate(rows.items()):
        o, e = d["fused pose"][key]["on road slope"], d["clock error by wheels used"][name]["fused pose speed"]
        lo, hi = 1e3 * np.array(o["ci"])
        a.plot([lo, hi], [i, i], color=BLUE, lw=2, solid_capstyle="round")
        a.plot(1e3 * o["kappa"], i, "o", ms=8, color=BLUE)
        a.annotate(f"{1e3 * o['kappa']:.1f}", (hi, i), textcoords="offset points", xytext=(9, 0), va="center", color=INK, fontsize=9.5)
        b.plot([e["window+anchor"], e["window"]], [i, i], color=GRID, lw=2, zorder=1)
        for m, color, label, side in (("window", BLUE, "raw wheel speed", 1), ("window+anchor", ORANGE, "with slip correction and accelerometer", -1)):
            b.plot(e[m], i, "o", ms=8, color=color, label=None if i else label)
            b.annotate(f"{e[m]:.0f}", (e[m], i), textcoords="offset points", xytext=(9 * side, 0), va="center", ha="left" if side > 0 else "right", color=INK, fontsize=9.5)
    for ax in (a, b):
        sideways(ax, list(rows))
    a.set(title="Same message, but the front wheels slip more", xlim=(0, 4.6), xlabel="slip constant on the road slope, 95 % interval (0.001 s²/m)")
    b.set(title="More slip, more error in the window search", xlim=(0, 85), ylim=(2.6, -1.0), xlabel="mean error of the clock offset (ms)")
    b.legend(frameon=False, loc="upper right", ncols=2, fontsize=9, handletextpad=0.2, columnspacing=1.0)
    fig.savefig(OUT / "axles.png", dpi=170)


def remote_figure():
    """Messages of another vehicle: every situation against every method."""
    d = json.loads((RESULTS / "remote.json").read_text())
    methods = {"raw stamps": "stamps\ntrusted", "TUA as it is": "TUA\nas it is", "TUA + guard (C)": "TUA\n+ guard", "arrival times only (Olson 2010)": "arrival\ntimes only",
               "remote clock (B, C, E)": "remote\nclock", "true times": "true times\n(limit)"}
    names = {"ideal: 10 Hz, steady delay": "10 Hz, steady delay", "dynamic rate, steady delay": "dynamic rate", "late and out of order": "dynamic rate, late, out of order",
             "bursts after a jam": "bursts after a jam", "stamps 120 ms ahead (early)": "stamps 120 ms ahead", "stamps 120 ms behind": "stamps 120 ms behind",
             "clock jumps 100 ms ahead": "clock jumps 100 ms ahead", "clock jumps 100 ms back": "clock jumps 100 ms back",
             "network 100 ms slower for good": "network 100 ms slower for good", "smallest delay 100 ms above belief": "smallest delay wrong by 100 ms"}
    shades = matplotlib.colors.LinearSegmentedColormap.from_list("blue", ["#f3f8fe", "#a9cdf6", BLUE, "#0f4f9a"])
    z = np.array([[d[c]["rows"][m]["rmse"] for m in methods] for c in names])
    fig, ax = plt.subplots(figsize=(8.6, 5.0), constrained_layout=True)
    ax.pcolormesh(np.arange(len(methods) + 1) - 0.5, np.arange(len(names) + 1) - 0.5, z, cmap=shades, vmin=0, vmax=4, edgecolor="white", lw=2)
    for (i, j), x in np.ndenumerate(z):
        ax.text(j, i, f"{x:.2f}", ha="center", va="center", color="white" if x > 1.9 else INK, weight="semibold" if j == 4 else "normal")
    ax.axhline(3.5, color=MUTED, lw=1)
    ax.axhline(8.5, color=MUTED, lw=1)
    ax.set(ylim=(len(names) - 0.5, -0.5))
    for y, text in ((1.5, "clock right"), (6, "clock or network\nnot as expected"), (9, "wrong belief")):
        ax.annotate(text, (1.01, y), xycoords=("axes fraction", "data"), va="center", color=MUTED, fontsize=9)
    ax.set_xticks(range(len(methods)), methods.values(), color=INK, fontsize=9)
    ax.set_yticks(range(len(names)), names.values(), color=INK)
    ax.xaxis.tick_top()
    ax.grid(False)
    ax.spines["bottom"].set_visible(False)
    fig.supxlabel(f"position RMSE of an object reported by another vehicle (m), {d['late and out of order']['drives']} held-out drives", color=MUTED, fontsize=10)
    fig.savefig(OUT / "remote.png", dpi=170)


def witness_figure():
    """The second witness: clock error of four methods, and what the witness says has changed (docs/06)."""
    d = json.loads((RESULTS / "witness.json").read_text())["cases"]
    names = {"clock jumps 100 ms back": ("clock 100 ms back", "clock"), "clock back, only V itself shared": ("  … only the sender itself is shared", "clock"),
             "clock back, nothing shared for 4 s": ("  … nothing shared for 4 s", "clock"), "clock jumps 100 ms ahead": ("clock 100 ms ahead", "clock"),
             "network 100 ms slower": ("network 100 ms slower", "network"), "position jumps 1.5 m": ("position jumps 1.5 m", "position"),
             "nothing happens": ("nothing happens", "None"), "stamps 120 ms ahead": ("stamps 120 ms ahead all along", "None"),
             "smallest delay 100 ms above belief": ("smallest delay wrong by 100 ms", "None")}
    full = "**witness: objects and arrival times**"
    methods = {"stamps trusted": ("stamps trusted", MUTED, "white", 6), "arrival times (Olson)": ("arrival times only", ORANGE, ORANGE, 8),
               "objects only": ("shared objects only", MUTED, MUTED, 6), full: ("witness: both", BLUE, BLUE, 9)}
    y = np.arange(len(names)) + 0.6 * (np.arange(len(names)) > 5)
    fig, (a, b) = plt.subplots(1, 2, figsize=(10.4, 4.9), constrained_layout=True, sharey=True, gridspec_kw=dict(width_ratios=[1.5, 1]))
    for i, c in zip(y, names):
        q = [d[c]["rows"][m]["ms_after"] for m in methods]
        a.plot([min(q), max(q)], [i, i], color=GRID, lw=2, zorder=1)
        for (label, color, face, size), v in zip(methods.values(), q):
            a.plot(v, i, "o", ms=size, mfc=face, mec=color, mew=1.5, label=None if i else label, zorder=3 if color == BLUE else 2)
        a.annotate(f"{q[-1]:.0f}", (q[-1], i), textcoords="offset points", xytext=(0, 8), ha="center", color=INK, fontsize=9.5)
        said, left = d[c]["rows"][full]["said"], 0.0
        right, undecided = said[names[c][1]], said["None"] if names[c][1] != "None" else 0.0
        for v, color, ink, label in ((right, BLUE, "white", "right"), (undecided, GRID, INK, "undecided"), (1 - right - undecided, MUTED, "white", "wrong")):
            b.barh(i, v, 0.62, left=left, color=color, edgecolor="white", lw=2, label=None if i else label)
            if v > 0.055:
                b.text(left + v / 2, i, f"{100 * v:.0f}", ha="center", va="center", color=ink, fontsize=9)
            left += v
    a.set_yticks(y, [n for n, _ in names.values()], color=INK)
    a.set(ylim=(y[-1] + 0.6, -1.3), xlim=(-3, 135), xlabel="mean clock error in the 5 s after the event (ms)", title="Clock error")
    b.set(xlim=(0, 1), xticks=[], xlabel="share of the scenes (%)", title="What the witness says has changed")
    for ax in (a, b):
        ax.grid(False)
        ax.spines["bottom"].set_visible(False)
        ax.legend(frameon=False, loc="upper center", ncols=4, fontsize=9, handletextpad=0.2, columnspacing=0.9, handlelength=1.2)
    a.grid(True, axis="x")
    fig.savefig(OUT / "witness.png", dpi=170)


def hub_figure():
    """The hub: what an unchecked own clock does to others, and what other senders say about a sender without objects (docs/07)."""
    town, link = json.loads((RESULTS / "hub.json").read_text())["town"]["rows"], json.loads((RESULTS / "hub_start.json").read_text())["link"]
    cases = {"nothing happens": "nothing happens", "clock jumps 100 ms back": "its clock jumps 100 ms back", "network 100 ms slower": "network 100 ms slower", "position jumps 1.5 m": "its position jumps 1.5 m"}
    events = {"its clock goes 100 ms back": "its clock jumps\n100 ms back", "network 100 ms slower for all": "network 100 ms\nslower for all", "network 100 ms slower for this sender alone": "… for this\nsender alone"}
    left = {"arrival times only": (MUTED, MUTED, 6, "arrival times (Olson)"), "own stamps believed": (ORANGE, ORANGE, 8, "own 60 ms ahead, believed"),
            "own clock checked first": (BLUE, BLUE, 9, "own 60 ms ahead, checked"), "own clock right": (MUTED, "white", 6, "own clock right, believed")}
    right = {"arrival times only": (MUTED, MUTED, 6, "arrival times (Olson)"), "alone": (ORANGE, ORANGE, 8, "RemoteClock"), "with two others": (BLUE, BLUE, 9, "hub"), "told the cause": (MUTED, "white", 6, "told the cause")}
    fig, (a, b) = plt.subplots(1, 2, figsize=(10.8, 3.9), constrained_layout=True)
    for i, c in enumerate(cases):
        v = [town[key][c]["ms"] for *_, key in left.values()]
        a.plot([min(v), max(v)], [i, i], color=GRID, lw=2, zorder=1)
        for (label, (color, face, size, _)), x in zip(left.items(), v):
            a.plot(x, i, "o", ms=size, mfc=face, mec=color, mew=1.5, label=None if i else label, zorder=4 if face == "white" else 3 if color == BLUE else 2)
        a.annotate(f"{v[2]:.0f}", (v[2], i), textcoords="offset points", xytext=(0, 9), ha="center", color=INK, fontsize=9.5)
    for i, e in enumerate(events):  # one line per method: mean and range over the clock errors at the start
        for k, (label, (color, face, size, key)) in enumerate(right.items()):
            v, y = [r["after"][key] for r in link[e].values()], i + 0.2 * (k - 1.5)
            b.plot([min(v), max(v)], [y, y], color=color, lw=2, alpha=0.45, solid_capstyle="round", zorder=1)
            b.plot(np.mean(v), y, "o", ms=size - 1, mfc=face, mec=color, mew=1.5, label=None if i else label, zorder=3)
            if key == "hub":
                b.annotate(f"{np.mean(v):.0f}", (max(v), y), textcoords="offset points", xytext=(7, 0), va="center", color=INK, fontsize=9.5)
    a.set(ylim=(len(cases) - 0.5, -1.15), xlabel="clock error of the sender, mean of the scene (ms)", title="Own clock 60 ms ahead, sender reports objects")
    b.set(ylim=(len(events) - 0.5, -0.95), xlabel="clock error of the sender in the 20 s after the event (ms)", title="Sender without objects: clock or network?")
    for ax, rows in ((a, cases), (b, events)):
        ax.set_yticks(range(len(rows)), rows.values(), color=INK)
        ax.set_xlim(-3, 112 if ax is b else 78)
        ax.grid(False)
        ax.grid(True, axis="x")
        ax.spines["bottom"].set_visible(False)
        ax.legend(frameon=False, loc="upper center", ncols=4, fontsize=9, handletextpad=0.2, columnspacing=0.9, handlelength=1.2)
    fig.savefig(OUT / "hub.png", dpi=170)


def long_delay_figure():
    """Messages that come seconds late: is the time still found, and how much is the message still worth (docs/08)?"""
    rows = json.loads((RESULTS / "long_delay.json").read_text())["town"]["rows"]
    get = lambda way, n, key: [(0.0, rows["as usual|0.0"][n][key])] + [(float(k.split("|")[1]), r[n][key]) for k, r in rows.items() if k.startswith(way + "|")]
    hubs = {"hub, as it is": (ORANGE, ORANGE, 8), "hub, other settings": (BLUE, BLUE, 8), "hub, late=15": (INK, "white", 6)}
    fig, axes = plt.subplots(1, 3, figsize=(12.6, 3.9), constrained_layout=True)
    for ax, way, title in zip(axes, ("always slow", "clock behind, network as usual"), ("The message is slow", "The clock is behind (looks the same)")):
        for n, (color, face, size) in hubs.items():
            x, y = zip(*get(way, n, "wrong"))
            ax.plot(x, [100 * v for v in y], color=color, lw=2, marker="o", ms=size, mfc=face, mec=color, mew=1.5, label="hub, option late=15" if "late" in n else n, zorder=4 if face == "white" else 3)
        ax.set(title=title, ylim=(-4, 105), ylabel="scenes with a wrong time (%)")
    a = axes[2]
    for n, name, color, face, style, mark, size in (("arrival taken as capture time", "delay ignored", MUTED, MUTED, ":", "o", 8), ("hub, as it is", "hub, as it is", ORANGE, ORANGE, "-", "o", 8),
                                                    ("hub, late=15", "hub, option late=15", INK, "white", "-", "o", 6), ("true clock, then position", "true time known", MUTED, MUTED, "none", "x", 11)):
        x, y = zip(*get("always slow", n, "rmse"))
        a.plot(x, y, color=color, lw=2, ls=style, marker=mark, ms=size, mfc=face, mec=color, mew=1.5, label=name, zorder=4 if face == "white" else 3)
    a.axhline(3.5, color=MUTED, lw=1, zorder=1)
    a.annotate("width of a lane", (5.1, 3.5), textcoords="offset points", xytext=(0, 3), ha="right", color=MUTED, fontsize=9)
    a.set(title="What the message is still worth", ylabel="position error of its object (m)", ylim=(-1.1, None))
    for ax in axes:
        ax.set(xlabel="seconds on top of the usual 0.16 s", xlim=(-0.15, 5.2), xticks=range(6))
        ax.legend(frameon=False, loc="center right" if ax is axes[1] else "upper left", bbox_to_anchor=(0, 0, 1, 1 if ax is a else 0.96), fontsize=9, handlelength=1.6)
    fig.savefig(OUT / "long_delay.png", dpi=170)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for name in sys.argv[1:] or ("slip", "step", "factors", "live", "two_cars", "slope", "axles", "remote", "witness", "hub", "long_delay"):
        globals()[f"{name}_figure"]()
