"""Processing time of every live call, one thread, measured on real streams.

    python -m evaluation.run_latency
"""
from __future__ import annotations

import gc
import json
import pickle
import platform
from time import perf_counter_ns

import numpy as np

from evaluation.baseline import lag_search
from evaluation.data import CACHE, RESULTS, comma2k19, nuscenes
from evaluation.run_clock import fault
from tuahub import AlignmentTracker, DelayedFuser, ReferenceSpeed, StampMonitor


def timed(store, f, *a, **k):
    t0 = perf_counter_ns()
    r = f(*a, **k)
    store.append((perf_counter_ns() - t0) * 1e-3)
    return r


def clock_stream(tracker, anchor, streams):
    """Feed a whole recording in arrival order; returns microseconds per call by input type.

    A tracker that checks the stamps also gets the arrival times, and is asked for the clock after every message.
    """
    cost = {k: [] for k in streams}
    if tracker.stamps:
        cost["now"] = []
    events = sorted((t, i, k) for k, (arrive, *_) in streams.items() for i, t in enumerate(arrive))
    for arrive, i, k in events:
        _, s, x = streams[k]
        if k == "remote":
            timed(cost[k], tracker.push_remote, s[i], x[i], *([arrive] if tracker.stamps else []))
            if tracker.stamps:
                timed(cost["now"], tracker.now)
        elif anchor is None:
            timed(cost[k], tracker.push_reference, s[i], x[i])
        else:
            def step(push=anchor.push_wheel if k == "wheel" else anchor.push_accel):
                for t, v in push(s[i], x[i]):
                    tracker.push_reference(t, v)
            timed(cost[k], step)
    return cost


def stats(x):
    x = np.asarray(x)
    return dict(n=len(x), mean=round(float(x.mean()), 1), **{f"p{q}": round(float(np.percentile(x, q)), 1) for q in (50, 95, 99)}, max=round(float(x.max()), 1))


def main():
    slip, models = pickle.loads(CACHE.joinpath("models.pkl").read_bytes())
    out = {"machine": platform.processor(), "unit": "microseconds per call"}
    gc.freeze()
    warm = nuscenes("nuscenes")[0]  # loads the compiled kernels, not timed
    for stamps in (None, StampMonitor()):
        clock_stream(AlignmentTracker(models["nuscenes", "camera yaw rate"], stamps=stamps), None,
                     dict(reference=(warm["imu_t"], warm["imu_t"], warm["imu_w"]), remote=(warm["cam_t"], warm["cam_t"], warm["cam_w"])))
    scenes = [r for r in nuscenes("nuscenes") if len(r["cam_t"]) > 60][:4]
    for label, checked in (("camera clock", False), ("camera clock with stamps checked", True)):
        total = {}
        for r in scenes:
            st = dict(reference=(r["imu_t"], r["imu_t"], r["imu_w"]), remote=(r["cam_t"] + 0.1, fault(r["cam_t"], 0.1), r["cam_w"]))
            tracker = AlignmentTracker(models["nuscenes", "camera yaw rate"], stamps=StampMonitor() if checked else None)
            for k, v in clock_stream(tracker, None, st).items():
                total.setdefault(k, []).extend(v)
        for k, what in (("reference", "IMU sample"), ("remote", "camera sample"), ("now", "clock for a new message")):
            if k in total:
                out[f"{label}, {what}"] = stats(total[k])
    alone = []
    for r in scenes:
        m = StampMonitor()
        for a, s in zip(r["cam_t"] + 0.1, fault(r["cam_t"], 0.1)):
            timed(alone, m.push, s, a)
    out["StampMonitor alone, one message"] = stats(alone)
    for label, checked in (("GNSS clock with anchor", False), ("GNSS clock with anchor and stamps checked", True)):
        total = {}
        for r in [r for r in comma2k19() if np.std(r["pose_v"]) > 1][:3]:
            st = dict(wheel=(r["wheel_t"], r["wheel_t"], r["wheel_v"]), accel=(r["acc_t"], r["acc_t"], r["acc_x"]),
                      remote=(r["pose_t"] + 0.1, fault(r["pose_t"], 0.1), r["pose_v"]))
            tracker = AlignmentTracker(models["comma2k19", "fused pose speed"], stamps=StampMonitor() if checked else None)
            for k, v in clock_stream(tracker, ReferenceSpeed(slip["comma2k19"]), st).items():
                total.setdefault(k, []).extend(v)
        for k, v in total.items():
            if k in ("remote", "now") or not checked:
                out[f"{label}, {'clock for a new message' if k == 'now' else k + ' sample'}"] = stats(v)
    old, r = [], [r for r in comma2k19() if np.std(r["pose_v"]) > 1][0]
    for a in np.arange(r["pose_t"][0] + 1, r["pose_t"][-1] - 11, 0.25):
        k = (r["pose_t"] >= a) & (r["pose_t"] < a + 10)
        timed(old, lag_search, r["wheel_t"], r["wheel_v"], r["pose_t"][k], r["pose_v"][k])
    out["baseline: one 10 s window search"] = stats(old)
    msgs = sorted([(t + 0.10, 0, t) for t in np.arange(0, 60, 0.1)] + [(t + 0.15, 1, t) for t in np.arange(0, 60, 1 / 12)])
    for _ in range(2):  # the first round loads the compiled kernels and is not counted
        rng, add, pred, f = np.random.default_rng(0), [], [], DelayedFuser(2, history_s=1.0)
        for arrive, src, t in msgs:
            z = np.array([10 * t, 0]) + rng.normal(0, 0.25, 2)
            timed(add, f.add, t, z, 0.0625 * np.eye(2), src, 0.0, 0.005 * src, jitter_std=0.002 * src)
            timed(pred, f.predict, arrive)
    out["fuser, add one late detection"], out["fuser, predict to now"] = stats(add), stats(pred)
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "latency.json").write_text(json.dumps(out, indent=1))
    for k, v in out.items():
        print(f"{k:66s} {v}")


if __name__ == "__main__":
    main()
