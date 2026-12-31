"""Slip or clock error? The slope of the road decides.

    python -m evaluation.run_slope

Uphill the wheels push harder, so with slip they turn a little faster than the car moves, also at constant speed.
A clock error cannot know whether the road goes up or down. The regression

    wheel speed - true speed  =  k1 * v * acceleration  +  k2 * v * g * sin(road slope)  +  scale * v  +  offset * acceleration

therefore separates them: slip needs k1 = k2 = kappa, a clock error that grows with speed needs k2 = 0. The slope comes
from the climb rate of the satellite-based pose, so the accelerometer is not used. The same regression runs on two
imitated wheel signals made from the recorded drives, one with such a clock error and one with slip. They show whether
the test can tell the two apart on these roads.

Where the speeds of the single wheels were recorded, there is a second test: front against rear wheels. Both are in the
same message, so a clock error would hit them alike. The driven axle slips more when pushing, the front one also when
braking. This also shows how far one gets by simply using the wheels that roll freely.
"""
from __future__ import annotations

import glob
import json
import os
import pickle
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

import numpy as np

from evaluation.calibration import fit_slip
from evaluation.data import CACHE, RESULTS, ROOT, comma2k19, split
from evaluation.run_clock import PAIRS, job, summarise
from evaluation.run_slip import control, logs, slope
from tuahub.onboard.wheel_slip import box_mean

G, WINDOW, SMOOTH, SLOWEST, KAPPA = 9.81, 0.3, 1.0, 5.0, 0.002  # m/s², s, s, m/s, s²/m of the imitations
AXLES = {"front wheels": slice(0, 2), "rear wheels": slice(2, 4)}
TERMS, FORCE = ("on acceleration", "on road slope"), ("when pushing", "when braking")


def extras(path):
    """Sine of the road slope over time, from the pose velocity and the local direction 'up'. Single wheel speeds, if recorded."""
    p = path.replace("\\", "/").rstrip("/") + "/"
    try:
        place = np.radians(np.median(np.load(p + "processed_log/GNSS/live_gnss_ublox/value")[:, :2], axis=0))
    except FileNotFoundError:
        return None
    (north, east), V, t = place, np.load(p + "global_pose/frame_velocities"), np.load(p + "global_pose/frame_times")
    up = np.array([np.cos(north) * np.cos(east), np.cos(north) * np.sin(east), np.sin(north)])
    sine = V @ up / np.maximum(np.linalg.norm(V, axis=1), 1.0)
    out, w = dict(road=(t, box_mean(t, sine, t, SMOOTH))), p + "processed_log/CAN/wheel_speed/"
    if os.path.exists(w + "value"):
        time, first = np.unique(np.load(w + "t"), return_index=True)
        out["wheels"] = time, np.load(w + "value")[first]  # front left, front right, rear left, rear right
    return "/".join(p.split("/")[-3:-1]), out


def columns(r, ref, lead):
    """The four terms and the speed difference, both without their mean over the recording."""
    stamp, y = r[ref + "_t"][20:-20], r[ref + "_v"][20:-20]
    t, wheel = stamp - lead, lambda x: np.interp(x, r["wheel_t"], r["wheel_v"])
    v, sine = wheel(t), np.interp(t, *r["road"])
    if ref == "ublox":
        y = y / np.sqrt(1 - sine**2)  # the receiver reports the horizontal speed
    acceleration = (wheel(t + WINDOW / 2) - wheel(t - WINDOW / 2)) / WINDOW
    k = v > SLOWEST
    X, e = np.c_[v * acceleration, v * G * sine, v, acceleration][k], (v - y)[k]
    return (X - X.mean(0), e - e.mean()) if k.sum() >= 60 else None


def solve(q, names, n=1000):
    """Least squares over (columns, values, drive) of all recordings, with 95% intervals from resampling whole drives."""
    N, c = np.array([X.T @ X for X, _, _ in q]), np.array([X.T @ e for X, e, _ in q])
    k = np.linalg.solve(N.sum(0), c.sum(0))
    u, inv = np.unique([g for *_, g in q], return_inverse=True)
    i = np.random.default_rng(0).integers(0, len(u), (n, len(u)))
    w = np.array([np.bincount(x, minlength=len(u))[inv] for x in i], float)
    b = np.linalg.solve(np.einsum("bn,nij->bij", w, N), np.einsum("bn,ni->bi", w, c)[..., None])[..., 0]
    ci = np.percentile(b, [2.5, 97.5], axis=0)
    return k, dict(recordings=len(q), drives=len(u), **{s: dict(kappa=k[j], ci=ci[:, j].tolist()) for j, s in enumerate(names)})


def fit(recs, ref):
    """Both constants from the difference between wheels and satellites."""
    lead = 0.0
    for _ in range(6):  # the offset term is of first order only, so repeat with moved stamps
        q = [(*x, r["group"]) for r in recs if len(r[ref + "_t"]) >= 100 for x in [columns(r, ref, lead)] if x]
        k, out = solve(q, TERMS)
        lead += k[3]
        if abs(k[3]) < 1e-5:
            break
    return dict(out, offset_ms=1e3 * lead)


def axles(recs):
    """Front minus rear wheel speed: the same two constants, and one each for pushing and braking."""
    parts, force = [], []
    for r in recs:
        t, w = r["wheels"]
        at = t[20:-20:2]
        mean = lambda x: np.interp(x, t, w.mean(1))
        v, hill = mean(at), G * np.interp(at, *r["road"])
        acceleration = (mean(at + WINDOW / 2) - mean(at - WINDOW / 2)) / WINDOW
        d, f, k = box_mean(t, w[:, :2].mean(1) - w[:, 2:].mean(1), at, WINDOW), acceleration + hill, v > SLOWEST
        if k.sum() >= 100:
            flat = lambda *x: np.column_stack(x)[k] - np.column_stack(x)[k].mean(0)
            y = flat(d)[:, 0]
            parts.append((flat(v * acceleration, v * hill, v), y, r["group"]))
            force.append((flat(v * np.maximum(f, 0), v * np.minimum(f, 0), v), y, r["group"]))
    return {**solve(parts, TERMS)[1], **solve(force, FORCE)[1]}


def only(r, axle):
    """The same drive, with the mean speed of one axle as wheel speed."""
    t, w = r["wheels"]
    return dict(r, wheel_t=t, wheel_v=w[:, AXLES[axle]].mean(1))


def clock_errors(halves):
    """Error of the clock offset if only one axle is used. Each choice gets its own slip constant from the development
    half, everything else is set as in ``run_clock``."""
    models, out = pickle.loads(CACHE.joinpath("models.pkl").read_bytes())[1], {}
    with ProcessPoolExecutor(7) as ex:
        for name in ("mean of all wheels", *AXLES):
            half = [[{k: v for k, v in (only(r, name) if name in AXLES else r).items() if k not in ("wheels", "road")} for r in q] for q in halves.values()]
            slip, _ = fit_slip(logs(half[0], "pose"))
            out[name] = {"kappa": slip.kappa}
            for pair, (key, kind, _, window, stride) in PAIRS["comma2k19"].items():
                setting = slip, models["comma2k19", pair], models.get(("comma2k19", pair, "plain")), window, stride
                rows = summarise(*([o for o in ex.map(job, [(r, key, kind, *setting) for r in q], chunksize=4) if o] for q in half))
                out[name][pair] = {m: rows["test/" + m]["mean"] for m in ("window", "window+anchor", "ours")}
                out[name][pair]["offset seen by the window"] = rows["dev/window"]["latency_ms"]
            print(f"{name:20s} kappa {1e3 * slip.kappa:.2f} | " + " | ".join(f"{p}: " + ", ".join(f"{m} {x:.1f} ms" for m, x in v.items()) for p, v in out[name].items() if p != "kappa"), flush=True)
    return out


def imitate(r, slip):
    """The same drive with an invented wheel signal: slip, or a clock error of KAPPA * speed."""
    t, true = r["wheel_t"], lambda x: np.interp(x, r["pose_t"], r["pose_v"])
    v = true(t)
    return dict(r, wheel_v=v * (1 + KAPPA * box_mean(r["acc_t"], r["acc_x"], t, WINDOW)) if slip else true(t + KAPPA * v))


def quick_changes(sets):
    """The control of ``run_slip`` on the real and the imitated wheels: how much should its lead grow with speed?"""
    out = {}
    with ProcessPoolExecutor(7) as ex:
        for name in ("wheel, all drives", "imitated clock error", "imitated slip"):
            q = [{k: v for k, v in r.items() if k not in ("wheels", "road")} for r in sets[name]]
            c = [x for x in ex.map(control, q, chunksize=4) if x and x["wheel"][1] > 0.6 and abs(x["wheel"][0]) < 490]
            b, ci = slope(*(np.array(x) for x in zip(*((x["speed"], x["wheel"][0], x["group"]) for x in c))))
            late = [x for x in c if x["pose"][1] > 0.6 and x["wheel"][0] - x["pose"][0] < -100]
            out[name] = dict(recordings=len(c), slope_ms_per_mps=b, ci=ci, wheel_late_by_100_ms=len(late), late_ms=[round(x["pose"][0] - x["wheel"][0]) for x in late], late_speed=[round(x["speed"], 1) for x in late])
            print(f"control of run_slip, {name:20s} lead grows by {b:+.2f} [{ci[0]:+.2f}, {ci[1]:+.2f}] ms per m/s | {len(c)} recordings | wheel more than 100 ms late: {out[name]['late_ms']} at {out[name]['late_speed']} m/s")
    return out


def main():
    with ThreadPoolExecutor(8) as ex:
        more = dict(x for x in ex.map(extras, sorted(glob.glob(str(ROOT / "comma2k19/Chunk_*/*/*/")))) if x)
    recs = [dict(r, **more[r["name"]]) for r in comma2k19() if np.std(r["pose_v"]) > 0.5 and r["name"] in more]
    halves = dict(zip(("development half", "held-out half"), split(recs)))
    sets = {"wheel, all drives": recs, **{f"wheel, {k}": q for k, q in halves.items()},
            "imitated clock error": [imitate(r, False) for r in recs], "imitated slip": [imitate(r, True) for r in recs]}
    single = all("wheels" in r for r in recs)
    if single:
        sets.update({f"{a} alone": [only(r, a) for r in recs] for a in AXLES})
    slopes = np.concatenate([r["road"][1] for r in recs])
    out = {"road_slope_percent_5_50_95": (100 * np.percentile(slopes, [5, 50, 95])).tolist()}
    print("road slope in %, 5th, 50th, 95th percentile:", np.round(out["road_slope_percent_5_50_95"], 1))
    for ref, name in (("pose", "fused pose"), ("ublox", "raw GNSS")):
        out[name] = {s: fit(q, ref) for s, q in sets.items()}
    if single:
        out["front minus rear"] = {s: axles(q) for s, q in {"all drives": recs, **halves}.items()}
    for name, group in out.items():
        for s, o in group.items() if isinstance(group, dict) else ():
            print(f"{name:16s} {s:24s}" + "".join(f" | {k} {1e3 * o[k]['kappa']:+.2f} [{1e3 * o[k]['ci'][0]:+.2f}, {1e3 * o[k]['ci'][1]:+.2f}]" for k in TERMS + FORCE if k in o)
                  + f" (1e-3 s²/m) | {o['recordings']} recordings, {o['drives']} drives")
    out["control of run_slip"] = quick_changes(sets)
    if single:
        out["clock error by wheels used"] = clock_errors(halves)
    (RESULTS / "slope.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
