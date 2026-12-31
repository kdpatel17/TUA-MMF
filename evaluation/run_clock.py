"""Offset estimation, step following and step detection on every local recording.

    python -m evaluation.run_clock          fit all settings on the dev split, then score
    python -m evaluation.run_clock keep     score with the settings already in the cache

Protocol (from the project notes): inject 120 ms + 300 ppm + 5 ms jitter on the remote
stamps, and optionally a 50/100/200 ms step at the midpoint. Score every excited window
after three accepted ones, at the same instants for all methods. The injected fault is
known exactly; each sensor pair also has an unknown constant latency, which is taken as
one number per method and pair, the median error on the dev split. Models are fitted on dev.
"""
from __future__ import annotations

import json
import pickle
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from evaluation.baseline import lag_search, windowed_clock
from evaluation.calibration import calibrate_std, fit_pair, fit_slip
from evaluation.data import CACHE, RESULTS, comma2k19, nuscenes, split
from tuahub import AlignmentTracker, ReferenceSpeed, PairModel, SlipModel

METHODS = ("window", "window+anchor", "filter, plain wheel", "ours, no blending", "ours")
STEPS = (0.0, 0.05, 0.1, 0.2)
TEMPER = 0.25  # the tracker's default, chosen on dev

# pair -> (remote stream, reference kind, start model, window, stride)
PAIRS = {
    "comma2k19": {
        "fused pose speed": ("pose_v", "speed", PairModel(0.02, 0.02, support_s=0.05, gain_std=0.05, block_s=0.2), 10, 2),
        "raw GNSS speed": ("ublox_v", "speed", PairModel(0.02, 0.02, support_s=0.05, gain_std=0.05, block_s=1.0), 10, 2),
    },
    "nuscenes": {
        "localisation yaw rate": ("pose_w", "yaw", PairModel(0.003, 0.001, support_s=0.02, block_s=0.1), 6, 1),
        "camera yaw rate": ("cam_w", "yaw", PairModel(0.003, 0.004, support_s=0.083, block_s=0.0), 6, 1),
        "LiDAR yaw rate": ("lidar_w", "yaw", PairModel(0.006, 0.006, support_s=0.05, block_s=0.2), 6, 1),
        "radar speed": ("radar_v", "speed", PairModel(0.03, 0.03, support_s=0.05, gain_std=0.05, block_s=1.0), 6, 1),
    },
}


def remote(r, key):
    return r[key[:-2] + "_t"], r[key]


def reference(r, kind, slip):
    """The plain sensor used by the baseline, and the anchor used by the new method."""
    if kind == "yaw":
        return (r["imu_t"], r["imu_w"]), (r["imu_t"], r["imu_w"])
    plain = (r["wheel_t"], r["wheel_v"])
    return plain, ReferenceSpeed(slip).run(*plain, r["acc_t"], r["acc_x"])


def waiting_time(kind, model):
    """Seconds after its stamp before a remote sample can be used live (all methods are charged for this)."""
    anchor = ReferenceSpeed(SlipModel(0.0)).delay_s if kind == "speed" else 0.0
    return anchor, anchor + 0.52 + 0.5 * model.width_s  # offset range + half a cell + half a sample


def fault(t, step, seed=0):
    th = 0.12 + 3e-4 * (t - t[0]) + step * (t >= 0.5 * (t[0] + t[-1]))
    return t + th + np.random.default_rng(seed).normal(0, 0.005, len(t))


def job(a):
    r, key, kind, slip, model, plain_model, window, stride = a
    t, y = remote(r, key)
    plain, anchor = reference(r, kind, slip)
    if len(t) < 50 or len(anchor[0]) < 200 or np.std(y) < 1e-6:
        return None
    out = dict(group=r["group"], name=r["name"], speed=float(np.mean(r["wheel_v"])),
               duration=float(t[-1] - t[0]))
    out["native"] = lag_search(*plain, t[10:-10], y[10:-10])[0]
    anchor_wait, wait = waiting_time(kind, model)
    truth = lambda s, step: 0.12 + 3e-4 * (s - 0.12 - t[0]) + step * (s - 0.12 >= 0.5 * (t[0] + t[-1]))
    for step in STEPS:
        s = fault(t, step)
        o = np.argsort(s)
        base = windowed_clock(*plain, s[o], y[o], window, stride)
        same = windowed_clock(*anchor, s[o], y[o], window, stride) if kind == "speed" else base
        rec = {}
        k = (base[:, 6] >= 0.5) & (base[:, 7] > 3) if len(base) else np.zeros(0, bool)
        ends = base[k, 0]
        now = lambda h: 0.12 + 3e-4 * (h - t[0]) + step * (h >= 0.5 * (t[0] + t[-1]))
        full = lambda h, est, std: np.c_[h, est - now(h), std]  # error against the offset at that moment
        rec["window"] = np.c_[ends, base[k, 2] - truth(base[k, 1], step), base[k, 3]]
        got = base[base[:, 7] > 0] if len(base) else np.zeros((0, 8))
        rec["window live"] = full(got[:, 0], got[:, 2], got[:, 3])
        if len(same) and kind == "speed":
            j = np.clip(np.searchsorted(same[:, 0], ends - anchor_wait + 1e-6) - 1, 0, len(same) - 1)
            rec["window+anchor"] = np.c_[ends, same[j, 2] - truth(same[j, 1], step), same[j, 3]]
            got = same[same[:, 7] > 0]
            rec["window+anchor live"] = full(got[:, 0] + anchor_wait, got[:, 2], got[:, 3])
        runs = {"ours": AlignmentTracker(model, temper=TEMPER).run(*anchor, s, y),
                "ours, no blending": AlignmentTracker(model, temper=TEMPER, blend_rate_hz=0.0).run(*anchor, s, y)}
        if plain_model:
            runs["filter, plain wheel"] = AlignmentTracker(plain_model, temper=TEMPER).run(*plain, s, y)
        for m, run in runs.items():
            late = wait - anchor_wait if m == "filter, plain wheel" else wait
            rec[m + " live"] = full(run[:, 0] + late, run[:, 1], run[:, 2]) if len(run) else np.zeros((0, 3))
            if len(run) and len(ends):
                j = np.clip(np.searchsorted(run[:, 0] + late, ends) - 1, 0, len(run) - 1)  # only what is usable by then
                rec[m] = np.c_[ends, run[j, 1] - truth(run[j, 0], step), run[j, 2]]
        run = runs["ours"]
        mid = 0.5 * (t[0] + t[-1])
        rec["mid"], rec["start"] = mid, t[0]
        rec["alarms"] = run[run[:, 3] > 0, 0] + wait - mid  # when the alarm is raised, not which sample caused it
        if step == 0:  # both must be at most about 1 for the false-alarm bound to hold
            log_l = np.clip(run[run[:, 0] > t[0] + 6.0, 4], -60, 60) if len(run) else np.zeros(0)
            ok = len(log_l) > 5
            rec["mean_L"] = float(np.mean(np.exp(log_l))) if ok else np.nan
            rec["mean_L_tempered"] = float(np.mean(np.exp(TEMPER * log_l))) if ok else np.nan
        out[step] = rec
    return out


def fit_model(logs, start):
    return calibrate_std(logs, fit_pair(logs, start, 35)[0])


def bootstrap(delta, group, n=2000):
    u, inv = np.unique(group, return_inverse=True)
    rng = np.random.default_rng(0)
    s, c = np.bincount(inv, delta), np.bincount(inv)
    i = rng.integers(0, len(u), (n, len(u)))
    return np.percentile(s[i].sum(1) / c[i].sum(1), [2.5, 97.5])


def usable_after(o, m, limit=0.02):
    """Seconds from the start of the recording until the method first reports a std below ``limit``."""
    h = o[0.0].get(m + " live", np.zeros((0, 3)))
    k = np.flatnonzero(h[:, 2] < limit)
    return h[k[0], 0] - o[0.0]["start"] if len(k) else np.inf


def recovered_after(o, m, step, limit=0.02):
    """Seconds from the step until the live error is back within ``limit`` of its own pre-step level, for good."""
    h, mid = o[step].get(m + " live", np.zeros((0, 3))), o[step]["mid"]
    before = h[h[:, 0] < mid]
    after = h[h[:, 0] >= mid]
    if not len(before) or not len(after):
        return np.inf
    bad = np.flatnonzero(np.abs(after[:, 1] - before[-1, 1]) > limit)
    if len(bad) == 0:
        return 0.0
    return after[bad[-1] + 1, 0] - mid if bad[-1] + 1 < len(after) else np.inf


def summarise(dev, test, methods=METHODS):
    rows = {}
    methods = [m for m in methods if any(len(o[0.0].get(m, [])) for o in dev)]
    const = {m: np.median(np.concatenate([o[0.0][m][:, 1] for o in dev if len(o[0.0].get(m, []))])) for m in methods}
    for part, recs in (("dev", dev), ("test", test)):
        use = [o for o in recs if all(len(o[0.0].get(m, [])) for m in methods)]
        g = np.array([o["group"] for o in use])
        rm = {m: np.array([1e3 * np.sqrt(np.mean((o[0.0][m][:, 1] - const[m]) ** 2)) for o in use]) for m in methods}
        for m in methods:
            e = np.concatenate([o[0.0][m][:, 1] for o in use]) - const[m]
            z = e / np.concatenate([o[0.0][m][:, 2] for o in use])
            row = dict(n=len(use), latency_ms=1e3 * const[m], mean=rm[m].mean(), median=np.median(rm[m]),
                       pooled=1e3 * np.sqrt(np.mean(e**2)), over100=int((rm[m] > 100).sum()),
                       z_rms=np.sqrt(np.mean(z**2)), cov95=np.mean(np.abs(z) < 1.96))
            if m != "window":
                d = rm[m] - rm["window"]
                row["delta"], row["ci"] = d.mean(), bootstrap(d, g).tolist()
            nat = np.array([1e3 * np.sqrt(np.mean((o[0.0][m][:, 1] - o["native"]) ** 2)) for o in use])
            row["mean_vs_recording_native"], row["median_vs_recording_native"] = nat.mean(), np.median(nat)
            for step in STEPS[1:]:
                q = [abs(o[step][m][-1, 1] - o[0.0][m][-1, 1]) < 0.02 for o in use if len(o[step].get(m, []))]
                row[f"followed_{int(step * 1e3)}"] = np.mean(q)
            row["usable_after_s"] = np.median([usable_after(o, m) for o in recs])
            for step in STEPS[1:]:
                w = [recovered_after(o, m, step) for o in recs]
                row[f"recovery_s_{int(step * 1e3)}"] = np.median(w)
            rows[f"{part}/{m}"] = {k: (v if isinstance(v, (int, list)) else float(v)) for k, v in row.items()}
        hit = lambda o, st: len(o[st]["alarms"]) and o[st]["alarms"][0] > 0  # first alarm comes after the step
        hours = sum(o["duration"] for o in recs) / 3600
        rows[f"{part}/detector"] = dict(
            n=len(recs), hours=float(hours), false_alarm=float(np.mean([len(o[0.0]["alarms"]) > 0 for o in recs])),
            mean_L=float(np.nanmean([o[0.0]["mean_L"] for o in recs])),
            mean_L_tempered=float(np.nanmean([o[0.0]["mean_L_tempered"] for o in recs])),
            alarms_total=int(sum(len(o[0.0]["alarms"]) for o in recs)),
            **{f"detected_{int(q * 1e3)}": float(np.mean([bool(hit(o, q)) for o in recs])) for q in STEPS[1:]},
            **{f"delay_{int(q * 1e3)}": float(np.median([o[q]["alarms"][0] for o in recs if hit(o, q)] or [np.nan]))
               for q in STEPS[1:]})
    return rows


def main(settings="fit"):
    RESULTS.mkdir(exist_ok=True, parents=True)
    comma = [r for r in comma2k19() if np.std(r["pose_v"]) > 0.5]
    mini = nuscenes("nuscenes")
    seen = {r["name"] for r in mini}
    trainval = [r for r in nuscenes("nuscenes_trainval01") if r["name"] not in seen]
    cd, ct = split(comma)
    nd, nt = split(trainval)
    slip, models = pickle.loads(CACHE.joinpath("models.pkl").read_bytes()) if settings == "keep" else ({}, {})
    if settings == "fit":
        slip["comma2k19"], _ = fit_slip([(r["wheel_t"], r["wheel_v"], r["acc_t"], r["acc_x"], r["pose_t"], r["pose_v"]) for r in cd])
    if settings == "fit" and nd:
        slip["nuscenes"], _ = fit_slip([(r["wheel_t"], r["wheel_v"], r["acc_t"], r["acc_x"], r["radar_t"], r["radar_v"])
                                             for r in nd if len(r["radar_t"]) > 60 and np.std(r["wheel_v"]) > 0.5])
    print({k: v.kappa for k, v in slip.items()}, flush=True)
    out = {"slip_kappa": {k: v.kappa for k, v in slip.items()}}
    with ProcessPoolExecutor(7) as ex:
        fits = {}
        for ds, dev in (("comma2k19", cd), ("nuscenes", nd)) if settings == "fit" else ():
            for name, (key, kind, md, w, s) in PAIRS[ds].items():
                if not dev:
                    continue
                pick = [r for r in dev if len(remote(r, key)[0]) > 60 and np.std(remote(r, key)[1]) > 1e-3][:: 6 if ds == "comma2k19" else 2]
                logs = [(*reference(r, kind, slip[ds])[1], *remote(r, key)) for r in pick]
                fits[ds, name] = ex.submit(fit_model, logs, md)
                if kind == "speed":  # ablation: same filter, wheel speed without the anchor
                    fits[ds, name, "plain"] = ex.submit(fit_model, [(*reference(r, kind, slip[ds])[0], *remote(r, key)) for r in pick], md)
        for k, f in fits.items():
            models[k] = f.result()
        for ds, sets in (("comma2k19", dict(dev=cd, test=ct)), ("nuscenes", dict(dev=nd, test=nt + mini))):
            if not sets["dev"]:
                continue
            for name, (key, kind, _, w, s) in PAIRS[ds].items():
                t0 = time.time()
                res = {p: [o for o in ex.map(job, [(r, key, kind, slip[ds], models[ds, name], models.get((ds, name, "plain")), w, s) for r in recs], chunksize=4) if o]
                       for p, recs in sets.items()}
                rows = summarise(res["dev"], res["test"])
                out[f"{ds} | {name}"] = dict(model=vars(models[ds, name]), rows=rows)
                if ds == "nuscenes":  # the 10-scene set on its own, so all three datasets are reported
                    m = [o for o in res["test"] if o["name"] in seen]
                    out[f"{ds} | {name}"]["mini"] = {k: v for k, v in summarise(res["dev"], m).items() if k.startswith("test")}
                print(f"\n== {ds} | {name}  ({time.time() - t0:.0f}s) {models[ds, name]}", flush=True)
                for k, v in rows.items():
                    print(f"  {k:19s}", {a: ([round(x, 1) for x in b] if isinstance(b, list) else round(b, 2)) for a, b in v.items()}, flush=True)
    (RESULTS / "clock.json").write_text(json.dumps(out, indent=1))
    CACHE.joinpath("models.pkl").write_bytes(pickle.dumps((slip, models)))


if __name__ == "__main__":
    main(*sys.argv[1:])
