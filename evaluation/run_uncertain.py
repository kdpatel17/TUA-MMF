"""Do stamps and motion together beat either one? Live replay of real recordings with injected timing events.

    python -m evaluation.run_uncertain comma2k19|nuscenes dev       once, to learn the constant latencies
    python -m evaluation.run_uncertain comma2k19|nuscenes [test "pose"]     optionally only pairs with this in the name

Everything is fed message by message in the order in which it becomes available, and the offset is
read at the moment a message arrives (``AlignmentTracker.now``), as a fusion system would do.

Real: motion, sensor data, message rhythm, and how the transport delay varies (sequences recorded with a
GNSS receiver in comma2k19, measured against satellite time). Assumed: the smallest delay, drawn anew
for every recording and unknown to all methods. Injected: a clock that is 120 ms off, drifts by 300 ppm
and jitters by 2 ms, and one event in the middle of every recording.

Two simple rivals also use the arrival times. "Arrival times only" is the published method of Olson
(2010). "Motion, stamped on arrival" throws the sensor's own stamps away and lets the motion find the
delay; its rates are computed with the true frame interval, which flatters it.

Olson's method needs to know the usual transport delay, and its spread is its error. It is learned on
the dev split. "All three" gives the same knowledge to the tracker, as mean and std.

Score: timing error of each message in the 10 s after the event, that is (stamp - estimated offset)
- true time. Each sensor pair also has an unknown constant latency; it is taken as one number per
pair, the median error on the dev split without an event.
"""
from __future__ import annotations

import copy
import json
import pickle
import sys
import zlib
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from evaluation.baseline import windowed_clock
from evaluation.data import CACHE, RESULTS, comma2k19, comma_times, nuscenes, nuscenes_stamps, split
from evaluation.run_clock import PAIRS, bootstrap, reference, remote
from tuahub import AlignmentTracker, ReferenceSpeed, SlipModel, StampMonitor

EVENTS = ("nothing", "clock step +100 ms", "clock step of one period", "clock step -100 ms", "1 s of messages lost",
          "1 s of messages stuck, then a burst", "transport 100 ms slower", "data 100 ms older, stamps regular")
OLSON, ON_ARRIVAL = "arrival times only (Olson 2010)", "motion, stamped on arrival"
ALL = "all three: motion, arrival times, usual delay"
METHODS = ("window", OLSON, "motion only", ON_ARRIVAL, "stamps only, with arrival times", "both, stamps alone", "both, with trigger counter",
           "both, with arrival times", ALL)
AFTER, LIMIT = 10.0, 0.02  # seconds scored after the event; an error above LIMIT counts as wrong
LEAST = 0.02, 0.08  # range of the smallest transport delay
CONSTANTS = CACHE / "uncertain_constants.json"


def add_frame_stamps(recs, folder):
    """Camera and LiDAR rates sit between two frames. Look up the stamp of the later one, which the message carries."""
    stamps = nuscenes_stamps(folder)
    for r in recs:
        for k, channel in (("cam", "CAM_FRONT"), ("lidar", "LIDAR_TOP")):
            f = np.concatenate(stamps[channel])
            t = r[k + "_t"]
            if len(t):
                f = np.sort(f[(f > t[0] - 0.5) & (f < t[-1] + 0.5)])
                r[k + "_frame"] = f[1:][np.abs(t[:, None] - 0.5 * (f[1:] + f[:-1])).argmin(1)]


def messages(r, key):
    """True time of each message, how far its value is centred before it, and the value."""
    t, y = remote(r, key)
    f = r.get(key[:-2] + "_frame", t)
    return f, f - t, y


def delays(n, seed, pool):
    """Transport delay of n messages: real sequences on top of a smallest delay that nobody knows."""
    rng = np.random.default_rng(seed)
    return np.concatenate([pool[i] for i in rng.permutation(len(pool))[: n // 200 + 1]])[:n] + rng.uniform(*LEAST)


def event(name, t, behind, y, theta, arrive, mid, gap):
    """Apply one event to the messages from ``mid`` on. Returns stamps, behind, values, arrivals, kept messages, true times,
    and (behind, values) as they are if the time between two frames is not taken from the stamps."""
    s, after = t + theta, t >= mid
    true, keep, unstamped = t.copy(), np.ones(len(t), bool), None
    size = {"clock step +100 ms": 0.1, "clock step of one period": gap, "clock step -100 ms": -0.1}.get(name, 0.0)
    if size:
        s = s + size * after
        k = int(np.argmax(after))
        if behind[k] > 0:  # a rate from two frames across the step uses a wrong time difference
            dt, unstamped = 2 * behind[k], (behind, y)
            behind, y = behind.copy(), y.copy()
            y[k] *= dt / (dt + size) if dt + size > 0.01 else np.nan  # no rate from frames in reverse order
            behind[k] = max(dt + size, 0.0) / 2
    elif name == "1 s of messages lost":
        keep = ~((t >= mid) & (t < mid + 1.0 + 2 * behind))
    elif name.startswith("1 s of messages stuck"):
        arrive = np.where(after & (arrive < mid + 1.0), mid + 1.0, arrive)
    elif name.startswith("transport"):
        arrive = arrive + 0.1 * after
    elif name.startswith("data 100 ms older"):
        y = np.where(after, np.interp(t - behind - 0.1, t - behind, y), y)
        true = t - 0.1 * after
    return s[keep], behind[keep], y[keep], arrive[keep], keep, true[keep], tuple(x[keep] for x in unstamped or (behind, y))


class Replay:
    """One method in live operation. Rows: offset, shared std, own std, at the moment each message arrives."""

    def __init__(self, tracker, ref, ref_delay, extra=""):
        self.tracker, self.extra, self.j = tracker, extra, 0
        self.ref = (ref[0] + ref_delay).tolist(), ref[0].tolist(), ref[1].tolist()

    def fork(self):
        """Same state, to be continued separately; the recorded reference is shared."""
        ref, self.ref = self.ref, None
        new = copy.deepcopy(self)
        self.ref = new.ref = ref
        return new

    def feed(self, s, behind, y, arrive, count):
        ready, rt, rx = self.ref
        out, tr = np.full((len(s), 3), np.nan), self.tracker
        for i in range(len(s)):
            while self.j < len(rt) and ready[self.j] <= arrive[i]:
                tr.push_reference(rt[self.j], rx[self.j])
                self.j += 1
            tr.push_remote(float(s[i]), float(y[i]), float(arrive[i]) if self.extra == "arrival" else None,
                           int(count[i]) if self.extra == "count" else None, float(behind[i]))
            a = tr.now()
            if a is not None:
                out[i] = a.offset, a.std, a.jitter_std
        return out


class ArrivalsOnly:
    """Olson (IROS 2010), causal form. No message arrives before it was captured, so the largest (stamp - arrival) seen
    so far bounds the offset from below. ``drift`` lets old bounds expire."""

    def __init__(self, drift=5e-4):
        self.drift, self.bound, self.last = drift, -np.inf, 0.0

    def fork(self):
        return copy.copy(self)

    def feed(self, s, behind, y, arrive, count):
        out = np.zeros((len(s), 3))
        for i, (p, q) in enumerate(zip(s, arrive)):
            self.bound, self.last = max(self.bound - self.drift * (q - self.last), p - q), q
            out[i, 0] = self.bound
        return out


class StampsOnly:
    """Ablation: the offset the motion had found just before the event, moved by the steps the messages show."""

    def __init__(self, monitor):
        self.monitor, self.base = monitor, 0.0

    def fork(self):
        return copy.deepcopy(self)

    def feed(self, s, behind, y, arrive, count):
        out, m = np.zeros((len(s), 3)), self.monitor
        for i in range(len(s)):
            for r in m.push(float(s[i]), float(arrive[i])):
                p, size = max(r.steps, default=(0.0, 0.0))
                self.base += size if p > 0.5 else 0.0
            time, between, own = m.newest() if m.ready else (s[i], 0.0, m.jitter_std)
            out[i] = s[i] - (time - self.base), np.hypot(between, m.wander_std), own
        return out


def job(a):
    r, key, kind, slip, model, window, stride, pool, delay, events = a
    t, behind, y = messages(r, key)
    plain, anchor = reference(r, kind, slip)
    if len(t) < 50 or len(anchor[0]) < 200 or np.std(y) < 1e-6:
        return None
    ref_delay = ReferenceSpeed(SlipModel(0.0)).delay_s if kind == "speed" else 0.0
    seed = zlib.crc32(r["name"].encode())
    theta = 0.12 + 3e-4 * (t - t[0]) + np.random.default_rng(seed).normal(0, 0.002, len(t))
    native = key == "ublox_v"  # these stamps are arrival times already
    arrive0 = t + 0.0 if native else t + delays(len(t), seed, pool)
    mid, gap = 0.5 * (t[0] + t[-1]), float(np.median(np.diff(t)))
    k0 = int(np.argmax(t >= mid))
    monitor = lambda: StampMonitor(arrival_stamped=native)
    both = lambda extra: Replay(AlignmentTracker(model, stamps=monitor()), anchor, ref_delay, extra)
    runs = {"motion only": Replay(AlignmentTracker(model), anchor, ref_delay), ON_ARRIVAL: Replay(AlignmentTracker(model), anchor, ref_delay),
            "stamps only, with arrival times": StampsOnly(monitor()), "both, stamps alone": both(""), "both, with trigger counter": both("count"), "both, with arrival times": both("arrival")}
    if not native:  # a stamp that is an arrival time itself tells nothing about the delay
        runs[OLSON] = ArrivalsOnly()
        if delay:
            runs[ALL] = Replay(AlignmentTracker(model, stamps=monitor(), delay=delay), anchor, ref_delay, "arrival")
    in_order = lambda x: np.maximum.accumulate(x + 1e-7 * np.arange(len(x)))
    arrive0 = in_order(arrive0)
    clean = StampMonitor()  # a counter as cameras and LiDARs have it: it counts triggers, so also the frames left out
    clean.run(t)
    ticks = r["ublox_epoch"] if native else t  # a GNSS message carries its epoch, which is as good as a counter
    count = np.round((ticks - ticks[0]) / (0.1 if native else clean.period_s if clean.regular else gap)).astype(int)
    head = {m: run.feed((arrive0 if m == ON_ARRIVAL else t + theta)[:k0], behind[:k0], y[:k0], arrive0[:k0], count[:k0]) for m, run in runs.items()}
    if any(np.isnan(h[-1, 0]) for h in head.values()):
        return None
    known = head["motion only"][-1, :2]
    usual = runs["stamps only, with arrival times"].monitor.delay()[0] + 0.12 + 3e-4 * (t[k0 - 1] - t[0])
    out = dict(group=r["group"], name=r["name"], usual=usual)
    for name in events:
        s, b, v, arrive, keep, true, (b0, v0) = event(name, t, behind, y, theta, arrive0, mid, gap)
        arrive = in_order(arrive)
        o = np.argsort(s - b)
        o = o[np.isfinite(v[o])]
        win = windowed_clock(*plain, (s - b)[o], v[o], window, stride)
        win = win[np.cumsum(win[:, 7] > 0) > 0] if len(win) else np.zeros((0, 8))
        k = (np.arange(len(s)) >= k0) & (arrive < mid + AFTER)
        s, b, v, arrive, number, true, b0, v0 = (x[k] for x in (s, b, v, arrive, count[keep], true, b0, v0))
        j = np.searchsorted(win[:, 0], arrive, side="right") - 1
        if len(win) == 0 or j.min(initial=0) < 0 or len(s) < 10:
            return None
        est = {"window": np.c_[win[j, 2], win[j, 3], 0 * j]}
        for m, run in runs.items():
            est[m] = run.fork().feed(*((arrive, b0, v0) if m == ON_ARRIVAL else (s, b, v)), arrive, number)
        est[ON_ARRIVAL][:, 0] += s - arrive  # refer all offsets to the sensor's stamp
        x = est["stamps only, with arrival times"]
        x[:, 0] += known[0] - head["stamps only, with arrival times"][-1, 0]
        x[:, 1] = np.hypot(x[:, 1], known[1])
        for m, x in est.items():
            out[name, m] = np.c_[s - x[:, 0] - true, np.hypot(x[:, 1], x[:, 2]), arrive - mid].astype(np.float32)
    return out


def score(x, constant):
    """Mean error, share of wrong messages, time until right for good, coverage, claimed std."""
    e = np.abs(x[:, 0] - constant)
    bad = np.flatnonzero(e > LIMIT)
    back = 0.0 if len(bad) == 0 else x[bad[-1] + 1, 2] if bad[-1] + 1 < len(e) else np.inf
    return np.mean(e), np.mean(e > LIMIT), back, np.mean(e < 2 * x[:, 1]) if x[:, 1].any() else np.nan, np.median(x[:, 1])


def main(dataset="nuscenes", part="test", only=""):
    slip, models = pickle.loads(CACHE.joinpath("models.pkl").read_bytes())
    pool = []
    for d in comma_times()[::4]:
        x = d["ublox_t"] - d["ublox_utc"]
        pool.append(np.clip(x - np.percentile(x, 1), 0, None))
    if dataset == "comma2k19":
        dev, test = split([r for r in comma2k19() if np.std(r["pose_v"]) > 0.5])
        recs = dev[::2] if part == "dev" else test
        times = {d["name"]: d for d in comma_times()}
        for r in recs:
            if r["name"] in times:
                r["ublox_epoch"] = np.interp(r["ublox_t"], times[r["name"]]["ublox_t"], times[r["name"]]["ublox_utc"])
    else:
        mini = nuscenes("nuscenes")
        seen = {r["name"] for r in mini}
        dev, test = split([r for r in nuscenes("nuscenes_trainval01") if r["name"] not in seen])
        add_frame_stamps(mini, "nuscenes")
        add_frame_stamps(dev + test, "nuscenes_trainval01")
        recs = dev if part == "dev" else test + mini
    constants = json.loads(CONSTANTS.read_text()) if CONSTANTS.exists() else {}
    out = {}
    with ProcessPoolExecutor(7) as ex:
        for name, (key, kind, _, window, stride) in PAIRS[dataset].items():
            if only not in name:
                continue
            def replay(delay, events):
                return [o for o in ex.map(job, [(r, key, kind, slip[dataset], models[dataset, name], window, stride, pool, delay, events) for r in recs], chunksize=2) if o]

            if part == "dev":  # first learn what the estimates miss by, and the usual delay as the motion sees it
                rows = replay(None, EVENTS[:1])
                mid = lambda m: float(np.median([np.median(o["nothing", m][:, 0]) for o in rows]))
                constants[f"{dataset} | {name}"] = c = {"window": mid("window"), "tracker": mid("motion only")}
                if ("nothing", OLSON) in rows[0]:
                    usual = np.array([o["usual"] for o in rows])
                    c.update(arrivals=mid(OLSON), delay=(float(np.median(usual)) - c["tracker"], float(np.std(usual))))
            c = constants[f"{dataset} | {name}"]
            rows = replay(c.get("delay"), EVENTS)
            g = np.array([o["group"] for o in rows])
            print(f"\n== {dataset} | {name}, {part}, {len(rows)} recordings")
            own = {"window": c["window"], OLSON: c.get("arrivals")}
            q = {(ev, m): np.array([score(o[ev, m], own.get(m, c["tracker"])) for o in rows]) for ev in EVENTS for m in METHODS if (ev, m) in rows[0]}
            for ev in EVENTS:
                res = out.setdefault(name, {})[ev] = {"n": len(rows)}
                print(f"  {ev}")
                for m in METHODS:
                    if (ev, m) not in q:
                        continue
                    x = q[ev, m]
                    d, cost = x[:, 0] - q[ev, "motion only"][:, 0], x[:, 0] - q["nothing", m][:, 0]
                    rival = x[:, 0] - q[ev, ON_ARRIVAL][:, 0]
                    res[m] = dict(mean_ms=1e3 * x[:, 0].mean(), median_ms=1e3 * np.median(x[:, 0]), event_cost_ms=1e3 * cost.mean(),
                                  wrong=x[:, 1].mean(), back_s=float(np.median(x[:, 2])), coverage_2sd=x[:, 3].mean(),
                                  claimed_ms=1e3 * np.median(x[:, 4]), vs_motion_ms=1e3 * d.mean(), ci=(1e3 * bootstrap(d, g)).tolist(),
                                  vs_on_arrival_ms=1e3 * rival.mean(), ci_on_arrival=(1e3 * bootstrap(rival, g)).tolist())
                    print(f"    {m:47s} error mean {1e3 * x[:, 0].mean():6.1f} median {1e3 * np.median(x[:, 0]):6.1f} ms, cost of event {1e3 * cost.mean():+6.1f}"
                          f" | wrong {100 * x[:, 1].mean():5.1f} % | back {np.median(x[:, 2]):4.1f} s | in 2 sd {x[:, 3].mean():.2f}"
                          f" | vs motion {1e3 * d.mean():+6.1f} {np.round(res[m]['ci'], 1)}", flush=True)
    if part == "dev":
        CONSTANTS.write_text(json.dumps(constants, indent=1))
    else:
        f = RESULTS / f"uncertain_{dataset}.json"
        f.write_text(json.dumps({**(json.loads(f.read_text()) if f.exists() else {}), **out}, indent=1))


if __name__ == "__main__":
    main(*sys.argv[1:])
