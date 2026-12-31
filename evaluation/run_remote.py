"""Messages from another vehicle: late, early, out of order and at a changing rate. How do TUA and its add-ons cope?

    python -m evaluation.run_remote fit        development drives: fits the constants
    python -m evaluation.run_remote dev        development drives: prints the comparison
    python -m evaluation.run_remote            held-out drives, with the same constants

Another vehicle V reports an object O that the own car cannot see. V sends by the ETSI rules: O moved by 4 m, changed its
speed by 0.5 m/s or its heading by 4 degrees, or one second has passed. Each message carries V's own speed, which the
own car also measures by radar. That is the shared motion from which the clock of V can be found.

Real: the movement of V and O (two different comma2k19 drives, 180 s each) and, for "steady" delays, how the transport
delay varies (GNSS receiver, measured against satellite time). Simulated: measurement noise, the longer delays, losses
and the clock of V. So the exact answer is known for every message.

``TUA`` is the original package (branch T-2-advanced-methods, read from TA_TUA or its usual folder), unchanged.
"""
from __future__ import annotations

import json
import os
import pickle
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
from scipy.interpolate import make_smoothing_spline

from evaluation.calibration import calibrate_std, fit_pair
from evaluation.data import CACHE, RESULTS, ROOT, comma_times, split
from evaluation.run_clock import bootstrap
from evaluation.silence import SendRule, use_silence
from tuahub import AlignmentTracker, ArrivalMonitor, DelayedFuser, PairModel, RemoteClock, StampMonitor, causal_offset
from tuahub.onboard._kernels import cv_predict

TUA_HOME = Path(os.environ.get("TA_TUA", "C:/personal/ChronoFusion_TA_Report"))
LENGTH, START, MID = 180.0, 60.0, 110.0  # seconds: one drive, scoring starts, the event happens
RADAR_STD, RADAR_LATENCY, REPORTED_STD = 0.10, 0.05, 0.05  # m/s, s, m/s
OBJECT_STD, OBJECT_SPEED_STD = 0.30, 0.30  # m, m/s: what V knows about O
LOSS, JITTER, DRIFT = 0.05, 0.002, 1e-4
LEAST = 0.02, 0.08  # smallest transport delay, drawn per drive; the methods only know "about 50 +- 20 ms"
LEAST_KNOWN = 0.05, 0.02
RULE = SendRule()
CONSTANTS = CACHE / "remote_constants.json"
# name: (sending, delay, constant clock error, event)
CASES = {
    "ideal: 10 Hz, steady delay": ("10 Hz", "steady", 0.0, None),
    "dynamic rate, steady delay": ("etsi", "steady", 0.0, None),
    "late and out of order": ("etsi", "late", 0.0, None),
    "bursts after a jam": ("etsi", "jams", 0.0, None),
    "stamps 120 ms ahead (early)": ("etsi", "late", 0.12, None),
    "stamps 120 ms behind": ("etsi", "late", -0.12, None),
    "clock jumps 100 ms ahead": ("etsi", "late", 0.03, "ahead"),
    "clock jumps 100 ms back": ("etsi", "late", 0.03, "back"),
    "network 100 ms slower for good": ("etsi", "late", 0.03, "slower"),
}
EXTRA = {  # the same clock step at other sending patterns
    "10 Hz, clock jumps ahead": ("10 Hz", "late", 0.03, "ahead"),
    "random times, clock jumps ahead": ("random", "late", 0.03, "ahead"),
    "smallest delay 100 ms above belief": ("etsi", "late", 0.0, "belief"),
}


# ---- real movement -------------------------------------------------------------------------------------------------
def drives():
    """Uninterrupted 180 s pieces of comma2k19 as smooth paths in metres: t, x, y, vx, vy at 20 Hz."""
    f = CACHE / "comma_paths.pkl"
    if f.exists():
        return pickle.loads(f.read_bytes())
    parts = {}
    for p in sorted((ROOT / "comma2k19").glob("Chunk_*/*/*/")):
        t, x, v = (np.load(p / "global_pose" / n) for n in ("frame_times", "frame_positions", "frame_velocities"))
        parts.setdefault(p.parent.name, []).append((t, x, v))
    out = []
    for route, segs in parts.items():
        segs.sort(key=lambda s: s[0][0])
        t, x, v = (np.concatenate(q) for q in zip(*segs))
        for i in np.split(np.arange(len(t)), np.flatnonzero(np.diff(t) > 0.2) + 1):
            for k in range(int((t[i[-1]] - t[i[0]]) // LENGTH)):
                j = i[(t[i] >= t[i[0]] + k * LENGTH) & (t[i] < t[i[0]] + (k + 1) * LENGTH)]
                up = x[j[0]] / np.linalg.norm(x[j[0]])
                east = np.cross([0, 0, 1.0], up)
                east /= np.linalg.norm(east)
                s = t[j] - t[j[0]]
                s, u = np.unique(s, return_index=True)
                vel = np.c_[v[j][u] @ east, v[j][u] @ np.cross(up, east)]
                sp = [make_smoothing_spline(s, vel[:, a], lam=1e-3) for a in (0, 1)]
                grid = np.arange(0, s[-1], 0.05)
                pos = [q.antiderivative()(grid) for q in sp]
                out.append(dict(group=route, name=f"{route}/{k}", t=grid, x=np.c_[pos[0], pos[1], sp[0](grid), sp[1](grid)]))
    f.write_bytes(pickle.dumps(out))
    return out


def at(d, q, cols=slice(None)):
    i = np.clip(((np.asarray(q) - d["t"][0]) / 0.05).astype(int), 0, len(d["t"]) - 2)
    u = ((q - d["t"][i]) / 0.05)[..., None]
    return ((1 - u) * d["x"][i] + u * d["x"][i + 1])[..., cols]


# ---- one scenario --------------------------------------------------------------------------------------------------
def send_times(kind, o, rng):
    if kind == "10 Hz":
        return np.arange(rng.uniform(0, 0.1), LENGTH - 1, 0.1)
    if kind == "random":
        t = np.cumsum(0.05 + rng.exponential(0.25, 4000))
        return t[t < LENGTH - 1]
    out, last = [], None
    for t in np.arange(rng.uniform(0, 0.1), LENGTH - 1, RULE.shortest):
        s = at(o, t)
        if last is not None:
            turn = abs((np.arctan2(s[3], s[2]) - np.arctan2(last[3], last[2]) + np.pi) % (2 * np.pi) - np.pi)
            moving = min(np.hypot(*s[2:]), np.hypot(*last[2:])) > 0.5
            if not (np.hypot(*(s[:2] - last[:2])) > RULE.position or abs(np.hypot(*s[2:]) - np.hypot(*last[2:])) > RULE.speed
                    or (moving and turn > RULE.heading) or t - out[-1] > RULE.longest - 1e-6):
                continue
        out.append(t)
        last = s
    return np.array(out)


def scenario(v, o, case, seed, pool):
    """All messages in the order of receipt, and the radar speed of V."""
    sending, delay, offset, change = case
    rng = np.random.default_rng([seed, 7])
    t = send_times(sending, o, rng)
    n = len(t)
    d = np.full(n, rng.uniform(*LEAST))
    if change == "belief":  # the methods assume 50 +- 20 ms
        d += 0.1
    if delay == "late":
        d += rng.lognormal(np.log(0.08), 0.8, n)
    else:
        d += np.concatenate([pool[i] for i in rng.permutation(len(pool))[: n // 200 + 1]])[:n]
    a = t + d
    if delay == "jams":
        for s in np.cumsum(rng.exponential(12.0, 40)):
            e = s + rng.uniform(0.3, 1.5)
            held = np.flatnonzero((a > s) & (a < e))
            a[held] = e + 1e-3 * np.arange(len(held))  # the queue is sent in order, one message per millisecond
    theta = offset + DRIFT * t + rng.normal(0, JITTER, n)
    if change in ("ahead", "back"):
        theta = theta + np.where(t >= MID, 0.1 if change == "ahead" else -0.1, 0.0)
    if change == "slower":
        a = a + 0.1 * (t >= MID)
    z = at(o, t) + rng.normal(size=(n, 4)) * [OBJECT_STD, OBJECT_STD, OBJECT_SPEED_STD, OBJECT_SPEED_STD]
    y = np.hypot(*at(v, t, slice(2, 4)).T) + rng.normal(0, REPORTED_STD, n)
    keep = np.flatnonzero((rng.random(n) >= LOSS) & (a < LENGTH - 0.5))
    k = keep[np.argsort(a[keep], kind="stable")]
    rt = np.arange(0, LENGTH - 0.1, 0.05)
    rx = np.hypot(*at(v, rt, slice(2, 4)).T) + rng.normal(0, RADAR_STD, len(rt))
    return dict(t=t[k], s=(t + theta)[k], a=a[k], z=z[k], y=y[k], theta=theta[k], ref=(rt, rx))


# ---- what each method believes about the clock ---------------------------------------------------------------------
def clock_tempalign(m, model, stamps, delay=None):
    """Offset, shared std and own std of every message at the moment it arrives. Unknown: nan."""
    tr = AlignmentTracker(model, stamps=stamps, delay=delay)
    rt, rx = m["ref"]
    out, said, j = np.full((len(m["s"]), 3), np.nan), [], 0
    for i, (s, y, a) in enumerate(zip(m["s"].tolist(), m["y"].tolist(), m["a"].tolist())):
        while j < len(rt) and rt[j] + RADAR_LATENCY <= a:
            tr.push_reference(rt[j], rx[j])
            j += 1
        tr.push_remote(s, y, a)
        c = tr.now()
        said.append(c)
        if c is not None:
            out[i] = c.offset, c.std, c.jitter_std
    return out, said


def clock_arrivals(m):
    """Olson (2010): the message that travelled fastest bounds the offset. With the smallest delay known, it is the offset."""
    best, last, out = -np.inf, 0.0, np.zeros((len(m["s"]), 3))
    for i, (s, a) in enumerate(zip(m["s"], m["a"])):
        best, last = max(best - 1e-4 * (a - last), s - a), a
        out[i, :2] = best + LEAST_KNOWN[0], LEAST_KNOWN[1]
    return out


def clock_tua(m):
    """The original estimator, without and with its own abstain rule, windows of 30 s every 4 s as in its own scenario, fed only with what has arrived."""
    from tua import CausalAligner, OnlineOffsetSkewEstimator
    est, out, nxt = OnlineOffsetSkewEstimator(), np.full((2, len(m["s"]), 3), np.nan), 32.0
    rt, rx = m["ref"]
    for i, a in enumerate(m["a"]):
        while a >= nxt:
            got = np.flatnonzero(m["a"] <= nxt)
            o = got[np.argsort(m["s"][got])]
            w = (rt > nxt - 31.0) & (rt <= nxt - 1.0)
            est.ingest(rt[w][::2], rx[w][::2], m["s"][o], m["y"][o])
            nxt += 4.0
        if est._n:
            for k, rule in enumerate(("off", "wald")):
                c = CausalAligner(est, abstain=rule).correct(m["s"][i], a)
                out[k, i] = c.theta_hat, c.sigma_theta, JITTER
    return out


def guard(m, clock):
    """Module C on top of any clock."""
    out = clock.copy()
    for i in range(len(out)):
        o, s, j = (0.0, 0.3, 0.0) if np.isnan(out[i, 0]) else out[i]
        out[i] = *causal_offset(o, s, m["s"][i], m["a"][i], LEAST_KNOWN), j
    return out


class Recorded:
    """The motion filter of a :class:`tuahub.RemoteClock`, already computed. Saves time, changes nothing."""

    def __init__(self, monitor, said):
        self.monitor, self.said, self.i = monitor, said, -1

    def push_remote(self, stamp, y, arrival):
        self.monitor.push(stamp, arrival)
        self.i += 1

    def now(self):
        return self.said[self.i]


def lateness(monitor, share=0.9):
    """Transport delay beyond the smallest one that ``share`` of the messages stay below."""
    d = np.asarray(monitor._known)
    return float(d.max() - np.quantile(d, 1 - share)) if len(d) else np.nan


def clock_remote(m, said, **options):
    """:class:`tuahub.RemoteClock`. Also how long to wait until silence counts."""
    c = RemoteClock(None, LEAST_KNOWN, **options)
    if said is not None:
        c.motion = Recorded(c.monitor, said)
    out, late = np.zeros((len(m["s"]), 3)), np.full(len(m["s"]), 0.2)
    for i, (s, y, a) in enumerate(zip(m["s"].tolist(), m["y"].tolist(), m["a"].tolist())):
        c.push_remote(s, y, a)
        q = c.now()
        out[i] = q.offset, q.std, q.jitter_std
        if c.monitor.ready:
            late[i] = LEAST_KNOWN[0] + lateness(c.monitor)
    return out, late, c


# ---- fusion --------------------------------------------------------------------------------------------------------
class Tua:
    """The original tracker behind the interface used here."""

    def __init__(self, z, q):
        from tua import TUATracker, TrackerConfig
        self.f = TUATracker(np.r_[z, 0.0, 0.0], TrackerConfig(q=q))

    def add(self, t, z, R, std):
        self.f._fuse(t, z[:2], R, sigma_dt2=std**2)

    def predict(self, q):
        from ta_core import cv_model
        F, Q = cv_model(q - self.f._t_state, self.f.cfg.q)
        return F @ self.f.x, F @ self.f.P @ F.T + (Q if q > self.f._t_state else 0.0)


def follow(o, m, clock, query, how, accel=1.5, velocity=False, silence=None):
    """Position error and normalised error of O at the times ``query``. ``how``: "tua", "replay" or "drop" (late data unused)."""
    R = np.diag([OBJECT_STD**2] * 2 + [OBJECT_SPEED_STD**2] * (2 if velocity else 0))
    known = ~np.isnan(clock[:, 0])
    f = Tua(m["z"][0, :2], accel**2) if how == "tua" else DelayedFuser(1, accel_std=accel, history_s=3.0)
    t_hat = m["s"] - np.where(known, clock[:, 0], 0.0)
    i, newest, last, err, nees = 0, -np.inf, None, [], []
    for q, truth in zip(query, at(o, query, slice(0, 2))):
        while i < len(m["a"]) and m["a"][i] <= q:
            off, std, own = clock[i] if known[i] else (0.0, 0.3, 0.0)
            if how == "tua":
                f.add(t_hat[i], m["z"][i], R[:2, :2], float(np.hypot(std, own)))
            elif how != "drop" or t_hat[i] >= newest:
                f.add(m["s"][i], m["z"][i, : 4 if velocity else 2], R, 0, off, std, velocity=velocity, jitter_std=own)
            if t_hat[i] >= newest:
                newest, last = t_hat[i], m["z"][i]
            i += 1
        x, P = f.predict(q)
        if silence is not None:
            heard = q - silence[i - 1]  # what was sent before this moment would have arrived by now
            if heard - newest >= RULE.shortest:
                x, P = f.predict(heard)
                x, P = use_silence(x, P, last[:2], last[2:], heard - newest, RULE)
                x, P = cv_predict(x, P, q - heard, accel**2, 30.0)
        e = x[:2] - truth
        err.append(e @ e)
        nees.append(e @ np.linalg.solve(P[:2, :2], e))
    return np.array(err), np.array(nees)


# ---- experiment ----------------------------------------------------------------------------------------------------
TUA, OLSON, FULL, TRUE = "TUA as it is", "arrival times only (Olson 2010)", "remote clock (B, C, E)", "true times"
# name: (clock, tracker, reported velocity used, silence used)
ROWS = {
    "raw stamps": ("raw", "tua"), "stamped on arrival": ("arrival", "tua"),
    TUA: ("tua", "tua"), "TUA + guard (C)": ("tua C", "tua"), "tempalign (A)": ("old", "replay"), "tempalign + arrival monitor (A, B)": ("B", "replay"),
    OLSON: ("olson", "replay"), "remote clock without motion": ("no motion", "replay"), "remote clock without trust": ("no trust", "replay"),
    FULL: ("remote", "replay"), "remote clock in the TUA tracker": ("remote", "tua"),
    "remote clock + velocity": ("remote", "replay", True), "remote clock + velocity + silence (D)": ("remote", "replay", True, True),
    TRUE: ("true", "replay"), "true times, TUA tracker": ("true", "tua"), "true times, late data dropped": ("true", "drop"),
    "true times + velocity": ("true", "replay", True),
}


def job(a):
    v, o, case, seed, pool, model, accel = a
    m = scenario(v, o, case, seed, pool)
    n, zero = len(m["s"]), np.zeros(len(m["s"]))
    clocks = {"raw": np.c_[zero, zero, zero], "arrival": np.c_[m["s"] - m["a"] + 0.13, zero + 0.07, zero], "true": np.c_[m["theta"], zero, zero],
              "olson": clock_arrivals(m), "old": clock_tempalign(m, model, StampMonitor())[0], "tua": clock_tua(m)[0]}
    clocks["B"], said = clock_tempalign(m, model, ArrivalMonitor())
    clocks["no motion"], clocks["no trust"] = clock_remote(m, None)[0], clock_remote(m, said, right=1e-6)[0]
    clocks["tua C"] = guard(m, clocks["tua"])
    clocks["remote"], late, c = clock_remote(m, said)
    monitor = c.monitor
    query = np.arange(START, LENGTH - 2.0, 0.2)
    speed = np.hypot(*at(o, query, slice(2, 4)).T)
    slow, after = (speed > 0.5) & (speed < 5.0), (query >= MID) & (query < MID + 20)
    k, ka = m["a"] >= START, (m["a"] >= MID) & (m["a"] < MID + 20)
    stepped = case[3] in ("ahead", "back")
    claims = [(s, j) for s, j, p in monitor.changes if p > 0.5]
    acc = np.gradient(np.hypot(*v["x"][:, 2:].T), 0.05)
    out = dict(group=o["group"], liveliness=float(np.sqrt(np.mean(acc**2))), rate=n / LENGTH, reordered=float(np.mean(np.diff(m["t"]) < 0)), changes=len(monitor.changes),
               found=float(any(stepped and abs(s - MID) < 3 for s, _ in claims)), false=sum(not (stepped and abs(s - MID) < 3) for s, _ in claims))
    for name, (who, how, *more) in ROWS.items():
        e, ne = follow(o, m, clocks[who], query, how, accel["tua" if how == "tua" else "replay"], bool(more), late if len(more) > 1 else None)
        err = np.where(np.isnan(clocks[who][:, 0]), 0.0, clocks[who][:, 0]) - m["theta"]
        out[name] = dict(sq=float(e.mean()), after=float(e[after].mean()), slow=float(e[slow].mean()) if slow.any() else np.nan,
    inside=float((ne < 5.991).mean()), ms=float(1e3 * np.abs(err[k]).mean()), ms_after=float(1e3 * np.abs(err[ka]).mean()),
                         future=float(np.mean((m["a"] - m["s"] + clocks[who][:, 0] < 0)[k])))
    return out


def pairs(recs):
    """Each drive once as the object O; V is a drive of another route in the same half."""
    n, out = len(recs), []
    for i, o in enumerate(recs):
        j = next((k % n for k in range(i + n // 2, i + n // 2 + n) if recs[k % n]["group"] != o["group"]))
        out.append((recs[j], o, i))
    return out


def accel_cost(a):
    """Error of a tracker with this process noise if every capture time is known."""
    how, accel, sample, pool = a
    e = []
    for v, o, i in sample:
        m = scenario(v, o, ("etsi", "late", 0.0, None), 1000 + i, pool)
        e.append(follow(o, m, np.c_[m["theta"], 0 * m["s"], 0 * m["s"]], np.arange(START, LENGTH - 2, 0.2), how, accel)[0].mean())
    return float(np.sqrt(np.mean(e)))


def fit(recs, pool):
    """Noise settings of the speed pair and the process noise of each tracker, on development drives without clock faults."""
    logs = []
    for v, o, i in pairs(recs)[::4]:
        m = scenario(v, o, ("etsi", "steady", 0.0, None), 1000 + i, pool)
        k = np.argsort(m["s"])
        logs.append((*m["ref"], m["s"][k], m["y"][k]))
    model, _ = fit_pair(logs, PairModel(noise=0.1, bias_walk=0.01, support_s=0.05), max_iter=30)
    model = calibrate_std(logs, model)
    todo = [(how, a) for how in ("tua", "replay") for a in (0.25, 0.35, 0.5, 0.7, 1.0, 1.5, 2.2, 5.0)]
    with ProcessPoolExecutor(6, initializer=quiet) as ex:
        cost = dict(zip(todo, ex.map(accel_cost, [(how, a, pairs(recs)[::4], pool) for how, a in todo])))
    best = {}
    for how in ("tua", "replay"):
        c = {a: x for (h, a), x in cost.items() if h == how}
        best[how] = min(c, key=c.get)
        print(how, {k: round(x, 3) for k, x in c.items()})
    return model, best


def summary(rows):
    g = np.array([r["group"] for r in rows])
    mean = lambda key: float(np.mean([r[key] for r in rows]))
    out = dict(drives=len(rows), routes=len(set(g)), rate_hz=mean("rate"), **{k: mean(k) for k in ("reordered", "changes", "found", "false")}, rows={})
    lively = np.argsort([r["liveliness"] for r in rows])
    out["motion_error_ms_calm_to_lively"] = [float(np.mean([rows[i]["tempalign + arrival monitor (A, B)"]["ms"] for i in k])) for k in np.array_split(lively, 3)]
    for name in ROWS:
        q = [r[name] for r in rows]
        rms = lambda key: float(np.sqrt(np.nanmean([x[key] for x in q])))
        out["rows"][name] = dict(rmse=rms("sq"), after=rms("after"), slow=rms("slow"), **{k: float(np.mean([x[k] for x in q])) for k in ("inside", "ms", "ms_after", "future")})
        for ref in ("raw stamps", TUA, OLSON):
            d = np.array([np.sqrt(x["sq"]) - np.sqrt(r[ref]["sq"]) for x, r in zip(q, rows)])
            out["rows"][name][f"vs {ref}"] = [float(d.mean()), *map(float, bootstrap(d, g))]
    return out


RIGHT = list(CASES)[:4]  # the clock of the sender is right


def rules(out):
    """Written down on 2026-12-25, after the development drives and before the held-out ones were looked at."""
    x = lambda case, row, key="rmse": out[case]["rows"][row][key]
    against = lambda ref, cases, row=FULL: {c: x(c, row, f"vs {ref}") for c in cases}
    known = [c for c in out if "belief" not in c]
    tua, late = against(TUA, known), x("late and out of order", TRUE) / x("dynamic rate, steady delay", TRUE) - 1
    cost = {c: x(c, FULL) / x(c, "raw stamps") - 1 for c in RIGHT}
    ahead = [c for c in out if "ahead" in c and "jump" in c]
    found, false = [out[c]["found"] for c in ahead], [out[c]["false"] for c in known]
    back = against(OLSON, ["clock jumps 100 ms back"])
    quiet = {c: x(c, "remote clock + velocity + silence (D)") / x(c, "remote clock + velocity") - 1 for c in known}
    wrong = x("smallest delay 100 ms above belief", FULL) / x("smallest delay 100 ms above belief", "raw stamps") - 1
    return {
        "1 lateness alone is cheap: below 25 % if all capture times are known": (late < 0.25, late),
        "2 the remote clock beats TUA in every case with a known smallest delay (95 % interval)": (all(v[2] < 0 for v in tua.values()), tua),
        "3 a right clock is not made worse by more than 10 %": (max(cost.values()) < 0.10, cost),
        "4 at least 90 % of the jumps ahead are found, fewer than 0.1 false ones per drive": (min(found) >= 0.9 and max(false) < 0.1, [found, false]),
        "5 better than arrival times alone if the clock goes back (95 % interval)": (all(v[2] < 0 for v in back.values()), back),
        "6 silence brings less than 1 % (module D is not worth it)": (max(abs(v) for v in quiet.values()) < 0.01, quiet),
        "7 a wrong belief about the smallest delay breaks it: at least twice the error of raw stamps": (wrong > 1, wrong),
    }


def show(out):
    names = list(out)
    for i, n in enumerate(names):
        s = out[n]
        print(f"{i + 1:2d} {n:34s} {s['drives']} drives, {s['routes']} routes, {s['rate_hz']:.1f} messages/s, {100 * s['reordered']:.0f} % out of order | "
              f"changes seen {s['changes']:.2f}, true step found {s['found']:.2f}, false clock steps {s['false']:.2f} per drive")
    for key, title, f in (("rmse", "RMSE in m", "6.2f"), ("after", "RMSE in the 20 s after the event", "6.2f"), ("ms", "clock error in ms", "6.0f"),
                          ("ms_after", "clock error in the 20 s after the event", "6.0f"), ("inside", "share inside the 95 % region", "6.2f"), ("slow", "RMSE at 0.5 to 5 m/s", "6.2f")):
        print(f"\n{title:42s}" + "".join(f"{i + 1:6d}" for i in range(len(names))))
        for r in ROWS:
            print(f"  {r:40s}" + "".join(format(out[n]["rows"][r][key], f) for n in names))


def main(part="test", only=""):
    sys.dont_write_bytecode = True
    pool = [np.clip(x - np.percentile(x, 1), 0, None) for d in comma_times()[::4] for x in [d["ublox_t"] - d["ublox_utc"]]]
    dev, test = split(drives())
    began = time.time()
    if part == "fit":
        model, accel = fit(dev, pool)
        CONSTANTS.write_text(json.dumps(dict(model=model.__dict__, accel=accel), indent=1))
        print(f"{len(dev)} dev and {len(test)} held-out drives, fitted in {time.time() - began:.0f} s\n", model, accel, flush=True)
        return
    c = json.loads(CONSTANTS.read_text())
    model, accel, recs = PairModel(**c["model"]), c["accel"], dev[::3] if part == "dev" else test
    cases, out = {**CASES, **EXTRA}, {}
    if only:  # numbers as printed in the table
        cases = {n: c for i, (n, c) in enumerate(cases.items()) if str(i + 1) in only.split(",")}
    todo = [(name, (v, o, case, i, pool, model, accel)) for name, case in cases.items() for v, o, i in pairs(recs)]
    with ProcessPoolExecutor(7, initializer=quiet) as ex:
        done = list(ex.map(job, [x for _, x in todo], chunksize=2))
    for name in cases:
        out[name] = summary([r for (n, _), r in zip(todo, done) if n == name])
    show(out)
    if not only:
        for k, (ok, n) in rules(out).items():
            print("passed" if ok else "FAILED", "|", k, "|", json.dumps(n)[:260])
    print(f"\n{time.time() - began:.0f} s")
    if not only:
        (RESULTS / ("remote.json" if part == "test" else "remote_dev.json")).write_text(json.dumps(out, indent=1))


def quiet():
    sys.dont_write_bytecode = True  # the TUA folder is only read


if str(TUA_HOME) not in sys.path:
    sys.path.append(str(TUA_HOME))

if __name__ == "__main__":
    main(*sys.argv[1:])
