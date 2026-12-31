"""Does better alignment improve object tracking, and is the reported covariance true?

    python -m evaluation.run_fusion

Real parts: annotated vehicle trajectories, ego motion, sensor time stamps, and the camera
clock offset, which is estimated live from the real camera and IMU yaw rates of the scene.
Simulated parts: the detections (truth + noise), so that the exact error is known, and the
clock fault (120 ms + 300 ppm + 5 ms jitter; at the midpoint optionally a 100 ms step of the
clock, or transport that takes 100 ms longer from then on).

A wrong camera stamp hurts twice, as in a real car: the object has moved, and the wrong ego
pose is used to bring the detection into the world frame.
"""
from __future__ import annotations

import json
import pickle
import sys
import zlib
from bisect import bisect_right
from concurrent.futures import ProcessPoolExecutor

import numpy as np
from scipy.interpolate import make_smoothing_spline

from evaluation.baseline import windowed_clock
from evaluation.data import CACHE, RESULTS, comma_times, nuscenes, split, vehicle_tracks
from evaluation.run_clock import bootstrap
from evaluation.run_uncertain import CONSTANTS, LEAST, Replay, add_frame_stamps, delays, event, messages
from tuahub import AlignmentTracker, DelayedFuser, StampMonitor

LIDAR = dict(period=0.1, latency=0.10, along=0.25, across=0.25)  # seconds, seconds, metres, metres
CAMERA = dict(latency=0.10, along=0.50, across=0.25)  # processing time, on top of the transport delay
# mode -> (whose clock estimate, tell shared from own error, wait for the slowest sensor)
MODES = {"lidar only": (None, True, False), "raw stamps": ("raw", True, False), "window clock": ("window", True, False),
         "motion": ("motion", True, False), "motion, stamped on arrival": ("arrival", True, False), "motion + stamps": ("both", True, False),
         "motion + stamps, all error per message": ("both", False, False),
         "motion + stamps, wait for slowest": ("both", True, True), "true stamps": ("true", True, False)}
TRACKS_PER_SCENE = 6
MAX_ACCEL = 8.0  # m/s^2; annotated tracks that exceed it contain labelling jumps, not motion
ACCEL = 1.5  # process noise of the tracker, chosen on dev
START = 8.0  # seconds before scoring starts, the same for all methods


def rot(a):
    c, s = np.cos(a), np.sin(a)
    return np.array([[c, -s], [s, c]])


class Ego:
    """Pose and velocity of the car over time, and what it sees of an object."""

    def __init__(self, e):
        self.t, self.x = e[:, 0].tolist(), np.c_[e[:, 1:4], np.gradient(e[:, 1:4], e[:, 0], axis=0)]

    def at(self, t):
        """x, y, yaw and their rates."""
        i = min(max(bisect_right(self.t, t) - 1, 0), len(self.t) - 2)
        u = min(max((t - self.t[i]) / (self.t[i + 1] - self.t[i]), 0.0), 1.0)
        return (1 - u) * self.x[i] + u * self.x[i + 1]

    def velocity_at_object(self, t, p):
        """Velocity of a point fixed to the car at world position p."""
        x = self.at(t)
        return np.array([x[3] - x[5] * (p[1] - x[1]), x[4] + x[5] * (p[0] - x[0])])

    def see(self, p, t, sensor, noise):
        """An object at ``p`` measured at true time ``t``: position and covariance in the car frame."""
        x = self.at(t)
        d = rot(-x[2]) @ (p - x[:2])
        u = d / max(np.hypot(*d), 1e-6)
        B, std = np.array([[u[0], -u[1]], [u[1], u[0]]]), np.array([sensor["along"], sensor["across"]])
        return d + B @ (noise * std), (B * std**2) @ B.T

    def place(self, seen, t):
        """The same measurement in the world frame, if it is believed to be from time ``t``."""
        x = self.at(t)
        Q = rot(x[2])
        return x[:2] + Q @ seen[0], Q @ seen[1] @ Q.T


def clocks(r, model, s, behind, y, arrive, true, constants, which, arrival_stamped=False, unstamped=None):
    """What each method knows about the camera clock when a message arrives: offset, shared std, own std.

    ``constants`` is what the estimates miss by on the dev split (true offset - estimate, see ``run_uncertain``).
    ``unstamped``: (behind, y) for the method that takes the time of arrival as the stamp.
    """
    imu, zero = (r["imu_t"], r["imu_w"]), 0.0 * s
    out = {"raw": np.c_[zero, zero, zero], "true": np.c_[s - true, zero, zero]}
    if "window" in which:
        o = np.argsort(s - behind)
        o = o[np.isfinite(y[o])]
        win = windowed_clock(*imu, (s - behind)[o], y[o], 6, 1)
        win = win[np.cumsum(win[:, 7] > 0) > 0] if len(win) else np.zeros((0, 8))
        j = np.searchsorted(win[:, 0], arrive, side="right") - 1
        x = np.c_[win[j, 2] + constants["window"], win[j, 3], zero] if len(win) else np.zeros((len(s), 3))
        x[j < 0] = 0.0, 0.3, 0.0
        out["window"] = x
    for m in ("motion", "arrival", "both"):
        if m in which:
            stamps = StampMonitor(arrival_stamped=arrival_stamped) if m == "both" else None
            data = (arrive, *unstamped) if m == "arrival" else (s, behind, y)
            x = Replay(AlignmentTracker(model, stamps=stamps), imu, 0.0, "arrival" if m == "both" else "").feed(*data, arrive, zero)
            unknown = np.isnan(x[:, 0])
            x[:, 0] += s - data[0]
            x[:, 0] += constants["tracker"]
            x[unknown] = 0.0, 0.3, 0.0
            out[m] = x
    return out


def objects(scene, t0, t1, rng):
    """Smoothed annotated trajectories that are long enough and free of labelling jumps."""
    keys = sorted(scene["tracks"])
    used = 0
    for i in rng.permutation(len(keys)):
        tr = scene["tracks"][keys[i]]
        lo, hi = max(tr[0, 0], t0 + 0.5), min(tr[-1, 0], t1 - 0.5)
        v = np.diff(tr[:, 1:], axis=0) / np.diff(tr[:, 0])[:, None]
        jump = np.linalg.norm(np.diff(v, axis=0), axis=1).max() / 0.5 > MAX_ACCEL
        if jump or hi - lo < 5 or hi - t0 < START + 2 or used >= TRACKS_PER_SCENE:
            continue
        used += 1
        a = tr[0, 0]
        px, py = (make_smoothing_spline(tr[:, 0] - a, tr[:, i], lam=0.01) for i in (1, 2))
        yield lo, hi, lambda t: np.array([float(px(t - a)), float(py(t - a))]), lambda t: np.array([float(px(t - a, 1)), float(py(t - a, 1))])


def track(ego, pos, query, lidar, camera, split_error=True, wait=0.0):
    """Run the tracker live. ``lidar``: (arrival, stamp, z, R); ``camera``: (arrival, stamp, clock, z, R)."""
    msgs = sorted([(m[0] + wait, 0, *m[1:]) for m in lidar] + [(m[0], 1, *m[1:]) for m in camera], key=lambda m: m[0])
    f = DelayedFuser(2, accel_std=ACCEL, history_s=1.0, consider=split_error)
    i, err, nees = 0, [], []
    for q in query:
        while i < len(msgs) and msgs[i][0] <= q:
            m = msgs[i]
            if m[1] == 0:
                f.add(m[2], m[3], m[4], 0)
            else:
                off, shared, own = m[3]
                f.add(m[2], m[4], m[5], 1, off, shared, frame_velocity=ego.velocity_at_object(m[2] - off, m[4]), jitter_std=own)
            i += 1
        if f.ready:
            x, P = f.predict(q)
            e = x[:2] - pos(q)
            err.append(e @ e)
            nees.append(e @ np.linalg.solve(P[:2, :2], e))
    return float(np.sqrt(np.mean(err))), float(np.mean(nees)), float(np.mean(np.array(nees) < 5.991))


def job(a):
    r, scene, model, name, constants, pool = a
    t, behind, y = messages(r, "cam_w")
    theta = 0.12 + 3e-4 * (t - t[0]) + np.random.default_rng(0).normal(0, 0.005, len(t))
    mid = 0.5 * (t[0] + t[-1])
    late = delays(len(t), zlib.crc32(r["name"].encode()), pool)
    s, behind, y, arrive, _, true, unstamped = event(name, t, behind, y, theta, t + late, mid, 0.1)
    arrive = np.maximum.accumulate(arrive)
    clock = clocks(r, model, s, behind, y, arrive, true, constants, ("window", "motion", "arrival", "both"), unstamped=unstamped)
    ego, rng, out = Ego(scene["ego"]), np.random.default_rng(1), []
    for lo, hi, pos, vel in objects(scene, t[0], t[-1], rng):
        lidar = [(q + LIDAR["latency"], q, *ego.place(ego.see(pos(q), q, LIDAR, rng.normal(size=2)), q)) for q in np.arange(lo, hi, LIDAR["period"])]
        noise = rng.normal(size=(len(s), 2))  # the same for every method
        query = np.arange(max(lo + 2, t[0] + START), hi, 0.1)
        if len(query) < 10:
            continue
        rel = np.mean([np.linalg.norm(vel(q) - ego.velocity_at_object(q, pos(q))) for q in query])
        rec = dict(scene=r["name"], relative_speed=float(rel))
        seen = {i: ego.see(pos(true[i]), true[i], CAMERA, noise[i]) for i in np.flatnonzero((true >= lo) & (true <= hi))}
        for mode, (who, split_error, wait) in MODES.items():
            cam = [(arrive[i] + CAMERA["latency"], s[i], clock[who][i], *ego.place(x, s[i] - clock[who][i, 0])) for i, x in seen.items()] if who else []
            rec[mode] = track(ego, pos, query, lidar, cam, split_error, LEAST[1] + CAMERA["latency"] - LIDAR["latency"] if wait else 0.0)
        out.append(rec)
    return out


def load(part="test"):
    """Held-out scenes with tracks, the camera model and constants, and the pool of real transport delays."""
    _, models = pickle.loads(CACHE.joinpath("models.pkl").read_bytes())
    constants = json.loads(CONSTANTS.read_text())["nuscenes | camera yaw rate"]
    pool = [np.clip(x - np.percentile(x, 1), 0, None) for d in comma_times()[::4] for x in [d["ublox_t"] - d["ublox_utc"]]]
    mini = nuscenes("nuscenes")
    seen = {r["name"] for r in mini}
    scenes = {**vehicle_tracks("nuscenes_trainval01"), **vehicle_tracks("nuscenes")}
    dev, test = split([r for r in nuscenes("nuscenes_trainval01") if r["name"] not in seen])
    add_frame_stamps(mini, "nuscenes")
    add_frame_stamps(dev + test, "nuscenes_trainval01")
    recs = dev if part == "dev" else test + mini
    recs = [r for r in recs if len(r["cam_t"]) > 60 and r["name"] in scenes and scenes[r["name"]]["tracks"]]
    return recs, scenes, models["nuscenes", "camera yaw rate"], constants, pool


def main(part="test"):
    recs, scenes, model, constants, pool = load(part)
    out = {}
    with ProcessPoolExecutor(7) as ex:
        for name in ("nothing", "clock step +100 ms", "transport 100 ms slower"):
            rows = [o for x in ex.map(job, [(r, scenes[r["name"]], model, name, constants, pool) for r in recs]) for o in x]
            v = np.array([o["relative_speed"] for o in rows])
            g = np.array([o["scene"] for o in rows])
            for label, k in (("all vehicles", v >= 0), ("relative speed above 5 m/s", v > 5)):
                key = f"{'no event' if name == 'nothing' else name} | {label}"
                out[key] = dict(tracks=int(k.sum()), scenes=len(set(g[k])))
                print(f"\n== {key}: {k.sum()} tracks, {len(set(g[k]))} scenes")
                ref = {b: np.array([o[b][0] for o in rows])[k] for b in ("lidar only", "motion")}
                for m in MODES:
                    q = np.array([o[m] for o in rows])[k]
                    d = {b: q[:, 0] - x for b, x in ref.items()}
                    out[key][m] = dict(rmse_mean=q[:, 0].mean(), rmse_median=float(np.median(q[:, 0])),
                                       nees=q[:, 1].mean(), nees_median=float(np.median(q[:, 1])), cov95=q[:, 2].mean(),
                                       **{f"vs {b}": dict(mean=x.mean(), ci=bootstrap(x, g[k]).tolist()) for b, x in d.items()})
                    print(f"  {m:40s} RMSE mean {q[:, 0].mean():.3f} median {np.median(q[:, 0]):.3f} m | NEES median {np.median(q[:, 1]):.2f}"
                          f" mean {q[:, 1].mean():5.2f} in 95 % region {q[:, 2].mean():.2f}"
                          + "".join(f" | vs {b} {x.mean():+.3f} {np.round(bootstrap(x, g[k]), 3)}" for b, x in d.items()), flush=True)
    if part == "test":
        (RESULTS / "fusion.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main(*sys.argv[1:])
