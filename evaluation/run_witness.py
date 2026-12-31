"""Was it the clock, the network or the position? A second witness for remote sources, on real town traffic.

    python -m evaluation.run_witness dev [cases]    development scenes (35 of 180): prints the comparison
    python -m evaluation.run_witness                held-out scenes

Another vehicle V sends what it sees, by the ETSI rules and per object. One object O is hidden from the own car and gets
scored. The others are the witness if the own car sees them too.

Real: the movement of all vehicles, at the same time and place (annotated nuScenes scenes, only those that nothing in
this project had used before), and which of them the own LiDAR hits. Simulated: noise, the position error of V, delays,
losses and the clock of V. So the exact answer is known for every message.
"""
from __future__ import annotations

import json
import mmap
import pickle
import re
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np
from scipy.interpolate import make_smoothing_spline

from evaluation.data import CACHE, RESULTS, ROOT, split
from evaluation.run_clock import bootstrap
from evaluation.silence import SendRule
from tuahub import DelayedFuser, EgoObjectTracks, RemoteClock, SharedObjectClock

META = ROOT / "nuscenes_trainval01" / "v1.0-trainval"
START, BEFORE = 5.0, 0.5  # seconds until scoring starts; the event happens at this share of the scene
OBJECT_STD, OWN_STD, OWN_LATENCY, SPEED_STD = 0.30, 0.25, 0.10, 0.30  # m, m, s, m/s
POSE_STD, POSE_WALK, HEADING_STD = 0.5, 0.1, np.radians(0.5)  # m, m per root second, rad: how well V knows where it is
RANGE, HITS, FOUND = 50.0, 5, 0.9  # m that V looks far, LiDAR points for the own car to see an object, share detected
LOSS, JITTER, DRIFT = 0.05, 0.002, 1e-4
LEAST, LEAST_KNOWN = (0.02, 0.08), (0.05, 0.02)
RULE = SendRule()
ACCEL = 1.5
# name: (constant clock error, event, smallest delay above belief, shared objects)
CASES = {
    "nothing happens": (0.0, None, 0.0, "all"),
    "stamps 120 ms ahead": (0.12, None, 0.0, "all"),
    "stamps 120 ms behind": (-0.12, None, 0.0, "all"),
    "clock jumps 100 ms ahead": (0.03, "ahead", 0.0, "all"),
    "clock jumps 100 ms back": (0.03, "back", 0.0, "all"),
    "network 100 ms slower": (0.03, "slower", 0.0, "all"),
    "position jumps 1.5 m": (0.03, "position", 0.0, "all"),
    "smallest delay 100 ms above belief": (0.0, None, 0.1, "all"),
    "clock back, only V itself shared": (0.03, "back", 0.0, "V"),
    "clock back, nothing shared for 4 s": (0.03, "back", 0.0, "gap"),
}
CAUSE = {"ahead": "clock", "back": "clock", "slower": "network", "position": "position", None: None}


# ---- real movement -------------------------------------------------------------------------------------------------
_BOX = re.compile(rb'"sample_token": "(\w+)",\s*"instance_token": "(\w+)",.*?"translation": \[\s*([-\d.e]+),\s*([-\d.e]+),.*?"num_lidar_pts": (\d+)', re.S)


def _boxes(a):
    lo, hi, vehicles, samples = a
    with open(META / "sample_annotation.json", "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        return [(s, i, float(x[3]), float(x[4]), int(x[5])) for x in _BOX.finditer(m, lo, hi)
                for s, i in [(x[1].decode(), x[2].decode())] if i in vehicles and s in samples]


def town():
    """Annotated vehicles (time, x, y, LiDAR points) of every nuScenes scene that no other study here has used."""
    f = CACHE / "town_scenes.pkl"
    if not f.exists():
        load = lambda n: json.loads((META / f"{n}.json").read_text())
        used = {n for k in ("nuscenes", "nuscenes_trainval01") for n in pickle.loads((CACHE / f"tracks_{k}.pkl").read_bytes())}
        scene, logs = {s["token"]: s for s in load("scene") if s["name"] not in used}, {x["token"]: x["logfile"] for x in load("log")}
        samples = {s["token"]: (s["scene_token"], s["timestamp"] * 1e-6) for s in load("sample") if s["scene_token"] in scene}
        kinds = {c["token"]: c["name"] for c in load("category")}
        vehicles = {i["token"] for i in load("instance") if kinds[i["category_token"]].startswith("vehicle.")}
        size = (META / "sample_annotation.json").stat().st_size
        with open(META / "sample_annotation.json", "rb") as g, mmap.mmap(g.fileno(), 0, access=mmap.ACCESS_READ) as m:
            cut = [0, *(m.find(b'{\n"token"', size * k // 6) for k in range(1, 6)), size]
        out = {}
        with ProcessPoolExecutor(6) as ex:
            for rows in ex.map(_boxes, [(a, b, vehicles, samples) for a, b in zip(cut, cut[1:])]):
                for s, i, *x in rows:
                    out.setdefault(samples[s][0], {}).setdefault(i, []).append((samples[s][1], *x))
        f.write_bytes(pickle.dumps([dict(name=scene[k]["name"], group=logs[scene[k]["log_token"]], tracks=[np.array(sorted(v)) for _, v in sorted(d.items())])
                                    for k, d in sorted(out.items(), key=lambda x: scene[x[0]]["name"])]))
    return pickle.loads(f.read_bytes())


def smooth(tr):
    """Position over time of one annotated vehicle, or None if the labels jump."""
    v = np.diff(tr[:, 1:3], axis=0) / np.diff(tr[:, 0])[:, None]
    if len(tr) < 6 or np.linalg.norm(np.diff(v, axis=0), axis=1).max() / 0.5 > 8.0:
        return None
    a = tr[0, 0]
    t = np.arange(0.0, tr[-1, 0] - a, 0.05)
    return a + t, np.array([make_smoothing_spline(tr[:, 0] - a, tr[:, i], lam=0.01)(t) for i in (1, 2)]).T


def meeting(a):
    """One pair of a scene: V and the hidden object O, two vehicles that move and are annotated for at least 14 s together."""
    k, s = a
    rng = np.random.default_rng([0, k])
    paths = [(i, p) for i, tr in enumerate(s["tracks"]) for p in [smooth(tr)] if p is not None]
    long = [(i, p) for i, p in paths if p[0][-1] - p[0][0] > 14 and np.hypot(*(p[1][-1] - p[1][0])) > 20]
    for a, b in rng.permutation([(a, b) for a in range(len(long)) for b in range(len(long)) if a != b]).tolist() if len(long) > 1 else []:
        v, o = long[a], long[b]
        t0, t1 = max(v[1][0][0], o[1][0][0]), min(v[1][0][-1], o[1][0][-1])
        if t1 - t0 >= 14:
            others = [(p, s["tracks"][i]) for i, p in paths if i not in (v[0], o[0]) and p[0][0] < t1 - 2 and p[0][-1] > t0 + 2]
            return dict(name=s["name"], group=s["group"], index=k, t0=t0, t1=t1, paths=[v[1], o[1], *(p for p, _ in others)],
                        hits=[s["tracks"][v[0]], None, *(tr for _, tr in others)])


def meetings():
    """All pairs, as (development half, held-out half). Halves are split by drive."""
    f = CACHE / "town_meetings.pkl"
    if not f.exists():
        with ProcessPoolExecutor(7) as ex:
            f.write_bytes(pickle.dumps([[r for r in ex.map(meeting, enumerate(half), chunksize=8) if r] for half in split(town())]))
    return pickle.loads(f.read_bytes())


def scenario(r, case, seed):
    """Messages of V in the order of receipt, and the detections of the own car. Object 0 is V itself, object 1 is O."""
    offset, change, above, shared = case
    rng, t0, T = np.random.default_rng([seed, 11]), r["t0"], r["t1"] - r["t0"]
    mid, m = BEFORE * T, len(r["paths"])
    grid = np.arange(0.0, T, 0.05)
    where = np.full((m, len(grid), 2), np.nan)
    for i, (t, x) in enumerate(r["paths"]):
        k = (grid + t0 >= t[0]) & (grid + t0 <= t[-1])
        where[i, k] = np.array([np.interp(grid[k] + t0, t, c) for c in x.T]).T
    speed = np.gradient(where, 0.05, axis=1)
    at = lambda q, a=where: a[:, min(int(q / 0.05), len(grid) - 2)] * (1 - q / 0.05 % 1) + a[:, min(int(q / 0.05), len(grid) - 2) + 1] * (q / 0.05 % 1)
    # what the own car sees
    own = []
    for q in np.arange(0.0, T - 0.1, 0.1):
        hit = np.array([h is not None and h[np.abs(h[:, 0] - q - t0).argmin(), 3] >= HITS for h in r["hits"]])
        p = at(q)
        k = np.flatnonzero(hit & ~np.isnan(p[:, 0]) & (rng.random(m) < FOUND))
        own.append((q, k, p[k] + rng.normal(0, OWN_STD, (len(k), 2))))
    # where V believes to be
    step = np.zeros((len(grid), 2))
    step[0] = rng.normal(0, POSE_STD, 2)
    step[1:] = rng.normal(0, POSE_WALK * np.sqrt(0.05), (len(grid) - 1, 2))
    pose, heading = np.cumsum(step, 0), rng.normal(0, HEADING_STD)
    if change == "position":
        a = rng.uniform(0, 2 * np.pi)
        pose[grid >= mid] += 1.5 * np.array([np.cos(a), np.sin(a)])
    # what V sends
    least, sent, msgs = rng.uniform(*LEAST) + above, {}, []
    for q in np.arange(rng.uniform(0, 0.1), T - 0.2, RULE.shortest):
        p, v = at(q), at(q, speed)
        see = np.flatnonzero(~np.isnan(p[:, 0]) & ~np.isnan(v[:, 0]) & ((np.hypot(*(p - p[0]).T) < RANGE) | (np.arange(m) < 2)))
        new = []
        for i in see:
            if i in sent:
                q0, p0, v0 = sent[i]
                s, s0 = np.hypot(*v[i]), np.hypot(*v0)
                turn = abs((np.arctan2(*v[i][::-1]) - np.arctan2(*v0[::-1]) + np.pi) % (2 * np.pi) - np.pi)
                if not (np.hypot(*(p[i] - p0)) > RULE.position or abs(s - s0) > RULE.speed or (min(s, s0) > 0.5 and turn > RULE.heading) or q - q0 > RULE.longest - 1e-6):
                    continue
            new.append(i)
            sent[i] = q, p[i], v[i]
        if not new or rng.random() < LOSS:
            continue
        shift = pose[int(q / 0.05)]
        new = np.array(new)
        d = p[new] - p[0]
        z = p[new] + shift + heading * np.c_[-d[:, 1], d[:, 0]] + rng.normal(0, OBJECT_STD, (len(new), 2)) * np.where(new == 0, 0.2, 1.0)[:, None]
        delay = least + rng.lognormal(np.log(0.08), 0.8) + 0.1 * (change == "slower" and q >= mid)
        theta = offset + DRIFT * q + rng.normal(0, JITTER) + (q >= mid) * {"ahead": 0.1, "back": -0.1}.get(change, 0.0)
        use = new != 1
        if shared == "V":
            use &= new == 0
        if shared == "gap":
            use &= not mid - 0.5 <= q < mid + 3.5
        msgs.append(dict(t=q, s=q + theta, a=q + delay, theta=theta, shared=z[use], v=v[new[use]] + rng.normal(0, SPEED_STD, (use.sum(), 2)), std=np.where(new[use] == 0, 0.1, OBJECT_STD), origin=p[0] + shift, pose=shift, turn=heading,
                         o=z[new == 1][0] if (new == 1).any() else None, ov=v[1] + rng.normal(0, SPEED_STD, 2)))
    msgs = sorted((x for x in msgs if x["a"] < T), key=lambda x: x["a"])
    return msgs, own, mid, T, lambda q: at(q)[1]


# ---- what each method believes -------------------------------------------------------------------------------------
class Arrivals:
    """Olson (2010) with the smallest delay known."""

    def __init__(self):
        self.best, self.last = -np.inf, 0.0

    def push(self, s, a):
        self.best, self.last = max(self.best - DRIFT * (a - self.last), s - a), a
        return self.best + LEAST_KNOWN[0], LEAST_KNOWN[1]


class Remote:
    def __init__(self):
        self.c = RemoteClock(None, LEAST_KNOWN)

    def push(self, s, a):
        self.c.push_remote(s, np.nan, a)
        c = self.c.now()
        return c.offset, c.std


class Stamps:
    def push(self, s, a):
        return 0.0, 0.0


FIXED = dict(use_clock=False, use_arrivals=False)  # shared objects only correct the position, as in CoMET
RAW, OLSON, POSE, RIVAL, ALONE, FULL, TRUE = ("stamps trusted", "arrival times (Olson)", "stamps trusted + position (CoMET idea)", "arrival times, then position",
                                              "objects only", "**witness: objects and arrival times**", "true clock and position")
# name: (clock found first, options of the witness)
ROWS = {RAW: (Stamps, None), OLSON: (Arrivals, None), "RemoteClock": (Remote, None), POSE: (Stamps, FIXED), RIVAL: (Arrivals, FIXED),
        "RemoteClock, then position": (Remote, FIXED), ALONE: (None, dict(use_arrivals=False)), FULL: (None, {}),
        "true clock, then position": ("true", FIXED), TRUE: ("true", None)}


def follow(name, msgs, own, mid, T, truth, options):
    """Run one method live. Position error of O at 10 Hz, clock error per message, and what it says about the change."""
    first, config = ROWS[name]
    clock = first() if callable(first) else None
    tracks, k = EgoObjectTracks(OWN_STD), 0
    w = None if config is None else SharedObjectClock(tracks, **{**options, **config})
    f, R = DelayedFuser(1, accel_std=ACCEL, history_s=3.0), np.eye(2) * OBJECT_STD**2
    i, sq, ne, ms, blame, last = 0, [], [], [], {}, {}
    for q in np.arange(0.1, T - 0.1, 0.1):
        while i < len(msgs) and msgs[i]["a"] <= q:
            m = msgs[i]
            i += 1
            while k < len(own) and own[k][0] + OWN_LATENCY <= m["a"]:
                tracks.push(*own[k])
                k += 1
            off, std = clock.push(m["s"], m["a"]) if clock else (m["theta"], 0.0) if first == "true" else (0.0, 0.0)
            z, C = m["o"], np.zeros((2, 2))
            if w is not None:
                c = w.push(m["s"] - off, m["a"], m["shared"], m["origin"], m["v"], m["std"])
                off += c.offset
                if z is not None:
                    z, C = w.correct_position(z, m["ov"])
                if m["a"] < mid + 3:
                    blame = w.change_probabilities(mid - 1.0)
                last = w.change_probabilities(mid - 1.0)
            elif name == TRUE and z is not None:
                d = z - m["origin"]
                z = z - m["pose"] - m["turn"] * np.array([-d[1], d[0]])
            ms.append((m["a"], 1e3 * (off - m["theta"])))
            if z is None:
                continue
            v = np.hypot(*m["ov"])
            if w is not None and v > 1:  # what is shared by all messages goes along the movement, as a clock error would
                u = m["ov"] / v
                across = np.array([-u[1], u[0]])
                std, C = np.sqrt(u @ C @ u + (std * v) ** 2) / v, (across @ C @ across) * np.outer(across, across)
            f.add(m["s"], z, R + C, 0, off, std, jitter_std=JITTER)
        if f.ready and q >= START:
            x, P = f.predict(q)
            e = x[:2] - truth(q)
            sq.append((q, e @ e))
            ne.append(e @ np.linalg.solve(P[:2, :2], e))
    sq, ms = np.array(sq), np.array(ms)
    late = lambda x: x[(x[:, 0] >= mid) & (x[:, 0] < mid + 5)]
    return dict(sq=float(sq[:, 1].mean()), after=float(late(sq)[:, 1].mean()), inside=float((np.array(ne) < 5.991).mean()), ms=float(np.abs(ms[ms[:, 0] >= START, 1]).mean()),
                ms_after=float(np.abs(late(ms)[:, 1]).mean()), blame=blame, last=last)


def job(a):
    r, case, options = a
    msgs, own, mid, T, truth = scenario(r, case, r["index"])
    out = {n: follow(n, msgs, own, mid, T, truth, options) for n in ROWS}
    n = [len(m["shared"]) for m in msgs]
    # how differently do the shared objects move? The witness lives on this
    q = np.array([k for m in msgs if mid - 3 <= m["t"] < mid + 3 for k in m["v"]]).reshape(-1, 2)
    return dict(differ=float(np.sqrt(((q - q.mean(0)) ** 2).sum(1).mean())) if len(q) else 0.0, moving=float((np.hypot(*q.T) > 1).sum() / 6), group=r["group"], rate=len(msgs) / T, shared=float(np.mean(n)), own=float(np.mean([len(k) for _, k, _ in own])), **out)


def summary(rows, change):
    g = np.array([r["group"] for r in rows])
    out = dict(scenes=len(rows), drives=len(set(g)), rate_hz=float(np.mean([r["rate"] for r in rows])), shared=float(np.mean([r["shared"] for r in rows])), rows={})
    for n in ROWS:
        q = [r[n] for r in rows]
        o = dict(rmse=float(np.sqrt(np.mean([x["sq"] for x in q]))), after=float(np.sqrt(np.mean([x["after"] for x in q]))),
                 **{k: float(np.mean([x[k] for x in q])) for k in ("inside", "ms", "ms_after")})
        for ref in (RAW, POSE, RIVAL):
            d = np.array([np.sqrt(x["sq"]) - np.sqrt(r[ref]["sq"]) for x, r in zip(q, rows)])
            o[f"vs {ref}"] = [float(d.mean()), *map(float, bootstrap(d, g))]
        if n in (ALONE, FULL):
            verdict = lambda b, p: max(b, key=b.get) if b and max(b.values()) >= p else None
            said, sure = ([verdict(x["blame"], p) for x in q] for p in (0.5, 0.9))
            o["sure"], o["sure and right"] = float(np.mean([x is not None for x in sure])), float(np.mean([x is not None and x == CAUSE[change] for x in sure]))
            o["right at the end"] = float(np.mean([verdict(x["last"], 0.5) == CAUSE[change] for x in q]))
            order = np.argsort([r["differ"] for r in rows])
            o["right by thirds of motion"] = [float(np.mean([said[i] == CAUSE[change] for i in k])) for k in np.array_split(order, 3)]
            o["said"] = {str(c): float(np.mean([x == c for x in said])) for c in ("clock", "network", "position", None)}
            o["right"] = o["said"][str(CAUSE[change])]
        out["rows"][n] = o
    return out


QUIET = ("nothing happens", "stamps 120 ms ahead", "stamps 120 ms behind", "smallest delay 100 ms above belief")
BACK = ("clock jumps 100 ms back", "clock back, only V itself shared", "clock back, nothing shared for 4 s")
EVENTS = ("clock jumps 100 ms ahead", "clock jumps 100 ms back", "network 100 ms slower", "position jumps 1.5 m")


def rules(out):
    """Written down on 2026-12-25, after the development scenes and before the held-out ones were looked at."""
    x = lambda case, row, key="rmse": out[case]["rows"][row][key]
    blamed = {c: 1 - x(c, FULL, "right") for c in QUIET}
    rival, comet = ({c: x(c, FULL, f"vs {ref}") for c in BACK} for ref in (RIVAL, POSE))
    halved = x(BACK[0], FULL, "ms_after") / x(BACK[0], RIVAL, "ms_after")
    right = {c: x(c, FULL, "right") for c in EVENTS}
    sure = sum(x(c, FULL, "sure and right") for c in EVENTS) / max(sum(x(c, FULL, "sure") for c in EVENTS), 1e-9)
    learnt = [x(QUIET[3], FULL) / x(QUIET[3], "true clock, then position") - 1, x(QUIET[3], FULL, "ms")]
    cost = x(QUIET[0], FULL) / x(QUIET[0], POSE) - 1
    alone = {c: [x(c, FULL, "ms_after"), x(c, ALONE, "ms_after")] for c in BACK}
    inside = {c: x(c, FULL, "inside") for c in out}
    return {
        "1 blames nobody in at least 95 % of the scenes in which nothing changes": (max(blamed.values()) <= 0.05, blamed),
        "2 clock back: better than arrival times, then position (95 % interval, all three cases)": (all(v[2] < 0 for v in rival.values()), rival),
        "3 clock back: better than trusted stamps + position (95 % interval, all three cases)": (all(v[2] < 0 for v in comet.values()), comet),
        "4 clock back: less than half the clock error of the arrival times in the 5 s after": (halved < 0.5, halved),
        "5 names the right cause in at least 75 % of the scenes, mean of the four events": (np.mean(list(right.values())) >= 0.75, right),
        "6 where it is 90 % sure, it is right in at least 95 % (four events)": (sure >= 0.95, sure),
        "7 learns the smallest delay: within 5 % of the true clock (position estimated too), clock error below 25 ms": (learnt[0] < 0.05 and learnt[1] < 25, learnt),
        "8 costs less than 2 % if nothing is wrong": (cost < 0.02, cost),
        "9 clock back: arrival times help the objects (smaller clock error than objects only, all three cases)": (all(a < b for a, b in alone.values()), alone),
        "10 at least 95 % inside the 95 % region in every case": (min(inside.values()) >= 0.95, inside),
    }


def show(out):
    for i, (n, s) in enumerate(out.items(), 1):
        print(f"{i:2d} {n:36s} {s['scenes']} scenes, {s['drives']} drives, {s['rate_hz']:.1f} messages/s, {s['shared']:.1f} objects per message | said: "
              + ", ".join(f"{k} {v:.2f}" for k, v in s["rows"][FULL]["said"].items()) + " | objects only: " + ", ".join(f"{k} {v:.2f}" for k, v in s["rows"][ALONE]["said"].items()))
    for key, title, f in (("rmse", "RMSE in m", "6.2f"), ("after", "RMSE in the 5 s after the event", "6.2f"), ("ms", "clock error in ms", "6.0f"),
                          ("ms_after", "clock error in the 5 s after the event", "6.0f"), ("inside", "share inside the 95 % region", "6.2f")):
        print(f"\n{title:42s}" + "".join(f"{i + 1:6d}" for i in range(len(out))))
        for r in ROWS:
            print(f"  {r:40s}" + "".join(format(s["rows"][r][key], f) for s in out.values()))


def main(part="test", only="", scenes="35", **options):
    began = time.time()
    dev, test = meetings()
    recs = dev if part == "dev" else test
    if part == "dev":
        recs = recs[:: max(1, len(recs) // int(scenes))]
    cases = {n: c for i, (n, c) in enumerate(CASES.items(), 1) if not only or str(i) in only.split(",")}
    todo = [(n, (r, c, options)) for n, c in cases.items() for r in recs]
    with ProcessPoolExecutor(7) as ex:
        done = list(ex.map(job, [x for _, x in todo], chunksize=4))
    out = {n: summary([r for (k, _), r in zip(todo, done) if k == n], c[1]) for n, c in cases.items()}
    show(out)
    print(f"\n{time.time() - began:.0f} s")
    if not only and not options:
        checks = {k: [bool(ok), n] for k, (ok, n) in rules(out).items()}
        for k, (ok, n) in checks.items():
            print("passed" if ok else "FAILED", "|", k, "|", json.dumps(n)[:260])
        (RESULTS / ("witness.json" if part == "test" else "witness_dev.json")).write_text(json.dumps(dict(cases=out, rules=checks), indent=1))
    return out


if __name__ == "__main__":
    main(*sys.argv[1:])
