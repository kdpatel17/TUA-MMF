"""Which timing factor matters most, and how much of the damage can be repaired?

    python -m evaluation.run_factors tracking|offset dev      once; also learns the constants of part 2
    python -m evaluation.run_factors tracking|offset          held-out split

Part 1, tracking: one timing error at a time is put on the camera stamps of real nuScenes scenes.
Objects are tracked with camera and LiDAR (setup as in ``run_fusion``), first trusting the stamps,
then with the full chain. Every factor is tried at the same size (50 ms r.m.s.), which ranks the
*kind* of error, and at the size it has in practice, which ranks the *problem*.

Part 2, offset: what limits how well the offset itself can be found? One disturbance at a time on
comma2k19 (vehicle speed) and nuScenes (yaw rate of the camera).
"""
from __future__ import annotations

import json
import pickle
import sys
import zlib
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from evaluation.data import CACHE, RESULTS, comma2k19, split
from evaluation.run_clock import PAIRS, reference
from evaluation.run_fusion import CAMERA, LIDAR, START, Ego, clocks, load, objects, track
from evaluation.run_uncertain import CONSTANTS, delays, messages
from tuahub import AlignmentTracker, StampMonitor

# factor -> (size with equal r.m.s. of 50 ms, size in practice, where the practical size comes from)
FACTORS = {
    "constant offset, stamp too new": (0.05, 0.10, "stamped on arrival: GNSS receivers in comma2k19 deliver 160 ms (10 Hz) and 195 ms (5 Hz) after the satellite epoch"),
    "constant offset, stamp too old": (0.05, 0.10, "the same size with the other sign"),
    "clock step": (0.05, 0.10, "assumed: no clock step is known in these recordings; the frame-to-satellite time logged in comma2k19 does jump by whole frames (50 or 100 ms) between files"),
    "data older, stamps regular": (0.05, 0.10, "one more frame waiting in a buffer at 10 Hz"),
    "position in the sweep": (0.05, 0.025, "a 50 ms LiDAR sweep with one stamp (nuScenes): up to +-25 ms"),
    "jitter": (0.05, 0.010, "GNSS arrival times in comma2k19: std 9.7 ms"),
    "drift": (0.05, 0.001, "device clock of comma2k19: below 27 ppm on most routes, 1.6 ms per minute"),
    "late, stamp right": (0.05, 0.02, "GNSS arrival times in comma2k19: 95th percentile 21 ms"),
    "messages lost": (0.05, 0.01, "0.02-1.1 % of the messages in the three datasets (a share, not seconds)"),
}


def disturb(factor, size, t, rng):
    """Per message: stamp error, extra delay, whether it arrives, and how much older its content is."""
    u, zero, keep = (t - t[0]) / (t[-1] - t[0]), np.zeros(len(t)), np.ones(len(t), bool)
    half = np.sqrt(np.mean(u[u >= START / (t[-1] - t[0])] >= 0.5))  # r.m.s. of a unit step while scored
    size = size / half if factor in ("clock step", "data older, stamps regular") and size == 0.05 else size
    e = {"constant offset, stamp too new": zero + size, "constant offset, stamp too old": zero - size, "clock step": size * (u >= 0.5), "jitter": rng.normal(0, size, len(t)),
         "position in the sweep": zero + size,  # an object keeps its place in the sweep; the sign is drawn per object
         "drift": size * u / np.sqrt(np.mean(u[u >= START / (t[-1] - t[0])] ** 2))}.get(factor, zero)
    late = zero + size if factor == "late, stamp right" else zero
    keep = rng.random(len(t)) >= size if factor == "messages lost" else keep
    return e, late, keep, size * (u >= 0.5) if factor.startswith("data older") else zero


def tracking_job(a):
    r, scene, model, constants, pool = a
    t, behind, y = messages(r, "cam_w")
    base = np.maximum.accumulate(t + delays(len(t), zlib.crc32(r["name"].encode()), pool))
    data = {}
    for f, x in [("none", 0.0)] + [(f, x) for f, v in FACTORS.items() for x in v[:2]]:
        e, late, keep, older = disturb(f, x, t, np.random.default_rng(7))
        s, true, arrive = (t + e)[keep], t - older, np.maximum.accumulate((base + late)[keep])
        rate = np.interp(true - behind, t - behind, y) if older.any() else y
        est = clocks(r, model, s, behind[keep], rate[keep], arrive, true[keep], constants, ("both",), arrival_stamped=f == "jitter")
        data[f, x] = s, arrive, np.flatnonzero(keep), true, est
    ego, rng, out = Ego(scene["ego"]), np.random.default_rng(1), []
    for lo, hi, pos, vel in objects(scene, t[0], t[-1], rng):
        lidar = [(q + LIDAR["latency"], q, *ego.place(ego.see(pos(q), q, LIDAR, rng.normal(size=2)), q)) for q in np.arange(lo, hi, LIDAR["period"])]
        noise, side = rng.normal(size=(len(t), 2)), rng.choice([-1.0, 1.0])
        query = np.arange(max(lo + 2, t[0] + START), hi, 0.1)
        if len(query) < 10:
            continue
        rel = np.mean([np.linalg.norm(vel(q) - ego.velocity_at_object(q, pos(q))) for q in query])
        rec = dict(scene=r["name"], relative_speed=float(rel), only_lidar=track(ego, pos, query, lidar, [])[0])
        look = lambda true: {k: ego.see(pos(true[k]), true[k], CAMERA, noise[k]) for k in np.flatnonzero((true >= lo) & (true <= hi))}
        usual = look(t)
        for (f, x), (s, arrive, sent, true, est) in data.items():
            seen = look(true) if f.startswith("data older") else usual
            for how in ("ignored", "corrected"):
                cam = []
                for i, k in enumerate(sent):
                    if k not in seen:
                        continue
                    stamp, c = s[i], est["raw" if how == "ignored" else "both"][i]
                    if f == "position in the sweep":  # known from the geometry of the sensor, so the remedy is exact
                        stamp, c = t[k] + side * x, np.array([side * x * (how == "corrected"), 0.0, 0.0])
                    cam.append((arrive[i] + CAMERA["latency"], stamp, c, *ego.place(seen[k], stamp - c[0])))
                rec[f, x, how] = track(ego, pos, query, lidar, cam)[0]
        out.append(rec)
    return out


def tracking(part="test"):
    recs, scenes, model, constants, pool = load(part)
    with ProcessPoolExecutor(7) as ex:
        rows = [o for x in ex.map(tracking_job, [(r, scenes[r["name"]], model, constants, pool) for r in recs]) for o in x]
    v = np.array([o["relative_speed"] for o in rows])
    get = lambda key: np.array([o[key] for o in rows])
    clean = get(("none", 0.0, "ignored"))
    out = {"tracks": len(rows), "scenes": len({o["scene"] for o in rows}), "median_relative_speed": float(np.median(v)),
           "clean_rmse": float(clean.mean()), "lidar_only_rmse": float(get("only_lidar").mean()),
           "chain_without_any_fault": float((get(("none", 0.0, "corrected")) - clean).mean()), "factors": {}}
    print({k: x for k, x in out.items() if k != "factors"})
    for f, (same, real, source) in FACTORS.items():
        o = out["factors"][f] = {"practical_size": real, "source": source}
        for label, x in (("equal", same), ("practical", real)):
            for how in ("ignored", "corrected"):
                d = get((f, x, how)) - clean
                o[f"{label}_{how}"], o[f"{label}_{how}_fast"] = float(d.mean()), float(d[v > 5].mean())
        print(f"  {f:31s} rise in RMSE, mm | equal size: ignored {1e3 * o['equal_ignored']:6.1f} corrected {1e3 * o['equal_corrected']:6.1f}"
              f" | practical size {1e3 * real:g} ms: ignored {1e3 * o['practical_ignored']:6.1f} corrected {1e3 * o['practical_corrected']:6.1f}"
              f" | faster than 5 m/s: {1e3 * o['practical_ignored_fast']:6.1f} -> {1e3 * o['practical_corrected_fast']:6.1f}", flush=True)
    return out


DISTURBANCES = ("none", "tyre slip not corrected", "sensor noise doubled", "jitter 10 ms", "jitter 10 ms, stamps checked", "drift 300 ppm",
                "30 % of messages lost", "clock step 100 ms", "clock step 100 ms, stamps checked", "data 100 ms older, stamps checked")


def offset_job(a):
    r, key, kind, slip, model, plain_model, pool = a
    t, behind, y = messages(r, key)
    plain, anchor = reference(r, kind, slip)
    if len(t) < 100 or len(anchor[0]) < 200:
        return None
    rng = np.random.default_rng(zlib.crc32(r["name"].encode()))
    arrive, half = np.maximum.accumulate(t + delays(len(t), zlib.crc32(r["name"].encode()), pool)), 0.5 * (t[0] + t[-1])
    # how much the motion changes within a second: this is what carries information about a time offset
    out = dict(name=r["name"], excitation=float(np.std(np.diff(np.interp(np.arange(half, t[-1], 1.0), t, y)))))
    for d in DISTURBANCES:
        th, z, keep, md, ref = np.full(len(t), 0.12), y, np.ones(len(t), bool), model, anchor
        stamps = StampMonitor(arrival_stamped=d.startswith("jitter")) if "checked" in d else None
        if d.startswith("tyre slip"):
            if plain_model is None:
                continue
            md, ref = plain_model, plain
        elif d.startswith("sensor noise"):
            z = y + rng.normal(0, np.sqrt(3) * 1.4826 * np.median(np.abs(np.diff(y, 2))) / np.sqrt(6), len(y))
        elif d.startswith("jitter"):
            th = th + np.random.default_rng(1).normal(0, 0.01, len(t))
        elif d.startswith("drift"):
            th = th + 3e-4 * (t - t[0])
        elif d.startswith("30 %"):
            keep = rng.random(len(t)) >= 0.3
        elif d.startswith("clock step"):
            th = th + 0.1 * (t >= half)
        elif d.startswith("data"):
            z = np.interp(t - behind - 0.1 * (t >= half), t - behind, y)
        run = AlignmentTracker(md, stamps=stamps).run(*ref, (t + th)[keep], z[keep], arrive[keep] if stamps else None, behind[keep])
        after = run[:, 0] > half + 0.12 if len(run) else np.zeros(0, bool)
        if not after.any():
            return None
        truth = 0.12 + (3e-4 * (run[after, 0] - 0.12 - t[0]) if d.startswith("drift") else 0.1 * d.startswith(("clock step", "data")))
        out[d] = run[after, 1] - truth
    return out


def offset(part="test"):
    slip, models = pickle.loads(CACHE.joinpath("models.pkl").read_bytes())
    known = json.loads(CONSTANTS.read_text())
    recs, _, _, _, pool = load(part)
    dev, test = split([r for r in comma2k19() if np.std(r["pose_v"]) > 0.5])
    out = {}
    for name, use in ((("comma2k19", "fused pose speed"), dev[::2] if part == "dev" else test), (("nuscenes", "camera yaw rate"), recs)):
        key, kind, *_ = PAIRS[name[0]][name[1]]
        with ProcessPoolExecutor(7) as ex:
            rows = [o for o in ex.map(offset_job, [(r, key, kind, slip[name[0]], models[name], models.get((*name, "plain")), pool) for r in use], chunksize=2) if o]
        x = np.array([o["excitation"] for o in rows])
        calm, lively = x <= np.quantile(x, 1 / 3), x >= np.quantile(x, 2 / 3)
        print(f"\n== {' | '.join(name)}, {part}, {len(rows)} recordings")
        res = out[" | ".join(name)] = {"recordings": len(rows)}
        for d in DISTURBANCES:
            if d not in rows[0]:
                continue
            label = f"factors | {' | '.join(name)} | {'plain' if d.startswith('tyre') else 'anchor'}"
            if part == "dev" and d in DISTURBANCES[:2]:  # the constant latency of the pair, as seen with this reference
                known[label] = float(np.median([np.median(o[d]) for o in rows]))
            e = np.array([np.mean(np.abs(o[d] - known[label])) for o in rows]) * 1e3
            res[d] = dict(mean_ms=e.mean(), median_ms=float(np.median(e)), calm_third_ms=e[calm].mean(), lively_third_ms=e[lively].mean(), constant_ms=1e3 * known[label])
            print(f"  {d:36s} offset error mean {e.mean():6.1f} median {np.median(e):6.1f} ms | calmest third {e[calm].mean():6.1f}, liveliest {e[lively].mean():6.1f} | constant {1e3 * known[label]:.1f}", flush=True)
    if part == "dev":
        CONSTANTS.write_text(json.dumps(known, indent=1))
    return out


def main(what, part="test"):
    f = RESULTS / "factors.json"
    out = json.loads(f.read_text()) if f.exists() else {}
    out[what] = {"tracking": tracking, "offset": offset}[what](part)
    if part == "test":
        f.write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main(*sys.argv[1:])
