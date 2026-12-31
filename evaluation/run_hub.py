"""One hub for own sensors and other vehicles: does the order of trust matter, and what can senders say about each other?

    python -m evaluation.run_hub dev  town|smart|receipt|link|live    development data: prints the comparison
    python -m evaluation.run_hub test town|smart|receipt|link         scored once, with the same constants
    python -m evaluation.run_hub rules                                checks the rules that were written down in between

town      the clock of the own camera is wrong. What does that do to the clocks and the objects of other vehicles?
smart     an own camera that only sends object lists. Can the LiDAR objects find its clock?
receipt   where in the program the time of receipt is noted
link      senders without objects: do the others on the same network tell a clock from the network?
live      real sockets on this computer: time of receipt and cost per message

Real: the movement of the own car and of all vehicles (nuScenes), what the own LiDAR hits, the yaw rate of the own camera and of the
gyro (other nuScenes recordings), and for ``link`` the drives that decide when a vehicle has to send (comma2k19; held out: the second
car, whose drives no study on remote senders has used). Simulated: clock errors, noise, delays and losses. So the truth is known.
"""
from __future__ import annotations

import json
import math
import os
import pickle
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from evaluation import run_remote as R
from evaluation import run_witness as W
from evaluation.data import CACHE, RESULTS, ROOT, comma_times, nuscenes, split
from evaluation.run_clock import bootstrap
from evaluation.run_uncertain import add_frame_stamps, messages
from tuahub import Hub, Message, ObjectFuser, PairModel, RemoteClock, Source
from tuahub.remote.remote_clock import FALL

KNOWN = json.loads((CACHE / "uncertain_constants.json").read_text())["nuscenes | camera yaw rate"]  # learned on the development half in an earlier round
CAMERA = PairModel(noise=0.0009591096511227406, bias_walk=0.003290747975581401, support_s=0.083)  # the same half, run_clock
DELAY, LAG = tuple(KNOWN["delay"]), -KNOWN["tracker"]
WORKERS = int(os.environ.get("HUB_WORKERS", 6))


class Olson(W.Arrivals):
    def __init__(self, known=W.LEAST_KNOWN):
        super().__init__()
        self.known = known

    def push(self, s, a):
        super().push(s, a)
        return self.best + self.known[0], self.known[1]


# ---- the own car -----------------------------------------------------------------------------------------------------
def poses():
    """Real pose of the own car in the town scenes: time, x, y, yaw at 50 Hz."""
    f = CACHE / "town_poses.pkl"
    if not f.exists():
        out = {}
        for r in sum(W.meetings(), []):
            p = ROOT / "nuscenes_trainval01" / "can_bus" / f"{r['name']}_pose.json"
            if p.exists():
                rows = json.loads(p.read_text())
                q = np.array([x["orientation"] for x in rows])
                yaw = np.unwrap(np.arctan2(2 * (q[:, 0] * q[:, 3] + q[:, 1] * q[:, 2]), 1 - 2 * (q[:, 2] ** 2 + q[:, 3] ** 2)))
                x = np.c_[[x["utime"] * 1e-6 for x in rows], [x["pos"][:2] for x in rows], yaw]
                out[r["name"]] = x[np.r_[True, np.diff(x[:, 0]) > 0]]
        f.write_bytes(pickle.dumps(out))
    return pickle.loads(f.read_bytes())


def scenes(part):
    """Town scenes with a pose, each with a recording that lends it the signals of camera and gyro."""
    half = {"dev": 0, "test": 1}[part]
    recs = split(nuscenes("nuscenes_trainval01"))[half]
    add_frame_stamps(recs, "nuscenes_trainval01")
    recs = [r for r in recs if len(r["cam_t"]) > 150 and np.std(r["cam_w"]) > 0.02]
    p = poses()
    return [dict(r, ego=p[r["name"]], rec=recs[i % len(recs)]) for i, r in enumerate(W.meetings()[half]) if r["name"] in p]


def ego(r, t):
    """Position and rotation (world to car, for row vectors) of the own car at scene time ``t``."""
    x, y, yaw = (np.interp(t + r["t0"], r["ego"][:, 0], r["ego"][:, i]) for i in (1, 2, 3))
    return np.array([x, y]), np.array([[math.cos(yaw), -math.sin(yaw)], [math.sin(yaw), math.cos(yaw)]])


def pose_messages(r, T):
    e = r["ego"][(r["ego"][:, 0] > r["t0"] - 0.5) & (r["ego"][:, 0] < r["t0"] + T)]
    return [(t, 0, Message("pose", t, t, value=yaw, origin=(x, y)), 0.0) for t, x, y, yaw in np.c_[e[:, 0] - r["t0"], e[:, 1:]].tolist()]


def camera(r, own, T, wrong, step):
    """The own camera: yaw rate and objects as seen from the car, stamped by one clock that is ``wrong`` and steps in the middle."""
    rec, rng = r["rec"], np.random.default_rng([r["index"], 5])
    t0, (t, behind, y) = rec["imu_t"][0], messages(rec, "cam_w")
    arrive = np.maximum.accumulate(t - t0 + 0.04 + rng.exponential(0.01, len(t)))
    error = lambda q: wrong + step * (q >= W.BEFORE * T)
    stamp = t - t0 + error(t - t0) + rng.normal(0, 0.002, len(t))
    out = [(a, 1, Message("camera", a, s, value=v, behind=b), error(q)) for a, s, v, b, q in zip(arrive.tolist(), stamp.tolist(), y.tolist(), behind.tolist(), (t - t0).tolist())]
    out += [(a, 0, Message("gyro", a, a, value=x), 0.0) for a, x in zip((rec["imu_t"] - t0).tolist(), rec["imu_w"].tolist())]
    for q, ids, xy in own:
        p, turn = ego(r, q)
        out.append((q + W.OWN_LATENCY, 2, Message("camera/objects", q + W.OWN_LATENCY, q + error(q), xy=(xy - p) @ turn, ids=ids, in_car=True), error(q)))
    return out


# ---- town: an error of the own clock ---------------------------------------------------------------------------------
BASE = {"gyro": Source("reference"), "pose": Source("pose")}
own = lambda lag: {**BASE, "camera": Source("own", CAMERA, reference="gyro", delay=DELAY, lag=lag), "camera/objects": Source("own", clock="camera")}
TRUST = {**BASE, "camera/objects": Source("reference")}  # the own stamps are believed
VEHICLE = Source(delay=W.LEAST_KNOWN)
SETUPS = {  # own clock error in s, its step in the middle, how the hub sees the own camera
    "own clock right, believed": (0.0, 0.0, TRUST),
    "own clock right, checked": (0.0, 0.0, own(LAG)),
    "own 60 ms ahead, believed": (0.06, 0.0, TRUST),
    "own 60 ms ahead, checked, lag of the pair unknown": (0.06, 0.0, own(0.0)),
    "own 60 ms ahead, checked": (0.06, 0.0, own(LAG)),
    "own steps 60 ms ahead, believed": (0.0, 0.06, TRUST),
    "own steps 60 ms ahead, checked": (0.0, 0.06, own(LAG)),
}
REMOTE = ("nothing happens", "clock jumps 100 ms back", "network 100 ms slower", "position jumps 1.5 m")


class Score:
    """Clock error per message and position error of the hidden object at 10 Hz for one sender."""

    def __init__(self, mid):
        self.mid, self.fuser, self.ms, self.std, self.t, self.sq, self.ne, self.q = mid, ObjectFuser(1, accel_std=W.ACCEL), [], [], [], [], [], []

    def clock(self, a, offset, std, truth):
        if a >= W.START:
            self.t.append(a), self.ms.append(offset - truth), self.std.append(std)

    def place(self, q, truth):
        if q >= W.START and self.fuser.ready:
            x, P = self.fuser.predict(q)
            e = x[:2] - truth
            self.q.append(q), self.sq.append(e @ e), self.ne.append(e @ np.linalg.solve(P[:2, :2], e))

    def result(self):
        t, ms, std, q, sq = map(np.array, (self.t, self.ms, self.std, self.q, self.sq))
        late = lambda t: (t >= self.mid) & (t < self.mid + 5)
        out = dict(ms=1e3 * np.abs(ms).mean(), ms_after=1e3 * np.abs(ms[late(t)]).mean(), covered=np.mean(np.abs(ms) < 2 * std))
        if len(sq):
            out.update(sq=sq.mean(), sq_after=sq[late(q)].mean(), inside=np.mean(np.array(self.ne) < 5.991))
        return {k: float(v) for k, v in out.items()}


def town(r):
    """One hub hears four versions of the other vehicle at once. Each has a name of its own, so they do not touch each other."""
    versions = {c: W.scenario(r, W.CASES[c], r["index"]) for c in REMOTE}
    _, seen, mid, T, truth = versions[REMOTE[0]]
    remote = []
    for c, (msgs, *_) in versions.items():
        for m in msgs:
            hidden = m["o"] is not None
            add = lambda a, b: np.vstack([a, b]) if hidden else a
            remote.append((m["a"], 3, Message(c, m["a"], m["s"], xy=add(m["shared"], m["o"]), velocity=add(m["v"], m["ov"]), std=np.r_[m["std"], [W.OBJECT_STD] * hidden], origin=m["origin"]), (m["theta"], hidden)))
    out, still = {}, pose_messages(r, T)
    for name, (wrong, step, sources) in SETUPS.items():
        hub, score, mine, blame = Hub(sources, remote=VEHICLE), {c: Score(mid) for c in REMOTE}, Score(mid), {}
        ticks = [(q, 4, None, 0.0) for q in np.arange(0.1, T - 0.1, 0.1).tolist()]
        for a, kind, m, extra in sorted(still + camera(r, seen, T, wrong, step) + remote + ticks, key=lambda x: x[:2]):
            if a >= T:
                break
            if kind == 4:
                for s in score.values():
                    s.place(a, truth(a))
                continue
            got = hub.push(m)
            if kind == 1 and got is not None and "camera" in sources:
                mine.clock(a, got.offset, got.std, extra)
            if kind == 3:
                s = score[m.source]
                s.clock(a, got.offset, got.std, extra[0])
                if extra[1]:
                    s.fuser.add(got, len(m.xy) - 1)
                if a < mid + 3:
                    blame[m.source] = hub.clocks[m.source].filter.change_probabilities(mid - 1.0)
        said = {c: max(b, key=b.get) if max(b.values()) >= 0.5 else None for c, b in blame.items()}
        out[name] = {c: dict(s.result(), right=float(said[c] == W.CAUSE[W.CASES[c][1]])) for c, s in score.items()}
        if mine.t:
            out[name]["own camera"] = mine.result()
    for name, make in (("arrival times (Olson)", W.Arrivals), ("RemoteClock", W.Remote)):
        out[name] = {}
        for c, (msgs, *_) in versions.items():
            s, k = Score(mid), make()
            for m in msgs:
                s.clock(m["a"], *k.push(m["s"], m["a"]), m["theta"])
            out[name][c] = s.result()
    return r["group"], out


# ---- smart: an own camera that only sends objects --------------------------------------------------------------------
SMART = {"smallest delay known to 20 ms": ((0.02, 0.08), (0.05, 0.02)), "smallest delay not known": ((0.02, 0.18), (0.10, 0.05))}  # true range, what the methods are told


def smart(r):
    """The front camera sees 60 degrees to both sides and 60 m far, and is 5 % wrong about the distance. Its clock is 120 ms ahead, from the middle on 220 ms."""
    _, lidar, mid, T, _ = W.scenario(r, W.CASES[REMOTE[0]], r["index"])
    out = {}
    for name, (true, told) in SMART.items():
        rng = np.random.default_rng([r["index"], 9])
        least, rows, n = rng.uniform(*true), pose_messages(r, T), []
        for q, ids, xy in lidar:
            p, turn = ego(r, q)
            rows.append((q + W.OWN_LATENCY, 1, Message("lidar", q + W.OWN_LATENCY, q, xy=(xy - p) @ turn, ids=ids, in_car=True), 0.0))
        for q in np.arange(0.04, T - 0.3, 1 / 12):
            a, theta = q + least + rng.exponential(0.01), 0.12 + 0.1 * (q >= mid) + rng.normal(0, 0.002)
            p, turn = ego(r, q)
            seen = []
            for (t, x), h in zip(r["paths"], r["hits"]):
                if h is None or not t[0] <= q + r["t0"] <= t[-1] or h[np.abs(h[:, 0] - q - r["t0"]).argmin(), 3] < W.HITS or rng.random() > 0.9:
                    continue
                z = (np.array([np.interp(q + r["t0"], t, c) for c in x.T]) - p) @ turn
                far = np.hypot(*z)
                if far < 60 and z[0] > 0.5 * far:
                    ray = z / far
                    seen.append((*(z * (1 + rng.normal(0, 0.05)) + rng.normal(0, 0.01 * far + 0.1) * np.array([-ray[1], ray[0]])), 0.05 * far + 0.1))
            seen, n = np.array(seen).reshape(-1, 3), n + [len(seen)]
            for i, (source, in_car) in enumerate((("camera, seen from the car", True), ("camera, on the map", False))):
                xy = seen[:, :2] if in_car else seen[:, :2] @ turn.T + p
                rows.append((a, 2 + i, Message(source, a, q + theta, xy=xy, ids=np.arange(len(seen)), std=seen[:, 2], in_car=in_car), theta))
        hub = Hub({"pose": Source("pose"), "lidar": Source("reference"), "camera, *": Source("own", delay=told)})
        score = {k: Score(mid) for k in ("camera, seen from the car", "camera, on the map", "arrival times (Olson)", "RemoteClock")}
        rivals = {"arrival times (Olson)": Olson(told), "RemoteClock": W.Remote()}
        rivals["RemoteClock"].c = RemoteClock(None, told)
        for a, kind, m, theta in sorted(rows, key=lambda x: x[:2]):
            got = hub.push(m)
            if kind >= 2:
                score[m.source].clock(a, got.offset, got.std, theta)
            if kind == 2:
                for k, c in rivals.items():
                    score[k].clock(a, *c.push(m.stamp, a), theta)
        out[name] = {k: s.result() for k, s in score.items()} | {"objects": float(np.mean(n))}
    return r["group"], out


# ---- receipt: where the time is noted ----------------------------------------------------------------------------------
def loop(period):
    """A loop that looks for new messages, slightly irregular as real ones are. A perfect one would stay in step with a sender."""
    def start(rng):
        turns = np.cumsum(period * rng.uniform(0.9, 1.1, int(40 / period)))
        return lambda a: 2 * (float(turns[np.searchsorted(turns, a)]),)
    return start


PLACES = {  # time that is noted, and time at which the hub gets the message, from the true time of receipt
    "in the thread of the socket": lambda rng: lambda a: (a, a),
    "in a loop every 20 ms": loop(0.02),
    "in a loop every 100 ms": loop(0.1),
    "in a loop every 500 ms": loop(0.5),
    "on a computer whose clock is 50 ms ahead": lambda rng: lambda a: (a + 0.05, a),
}


def receipt(r):
    versions = {c: W.scenario(r, W.CASES[c], r["index"]) for c in REMOTE[:2]}
    _, seen, mid, T, _ = versions[REMOTE[0]]
    rows, score, rivals = [(q + W.OWN_LATENCY, 0, Message("lidar", q + W.OWN_LATENCY, q, xy=xy, ids=ids), 0.0) for q, ids, xy in seen], {}, {}
    for c, (msgs, *_) in versions.items():
        for k, (p, start) in enumerate(PLACES.items()):
            note = start(np.random.default_rng([r["index"], 13, k]))
            for m in msgs:
                a, got = note(m["a"])
                rows.append((got, 1, Message(f"objects|{c}|{p}", a, m["s"], xy=m["shared"], velocity=m["v"], std=m["std"], origin=m["origin"]), m["theta"]))
                rows.append((got, 2, Message(f"stamps|{c}|{p}", a, m["s"]), m["theta"]))
            rivals[f"stamps|{c}|{p}"] = W.Arrivals()
            for k in ("objects", "stamps", "olson"):
                score[f"{k}|{c}|{p}"] = Score(mid)
    hub = Hub({"lidar": Source("reference")}, remote=VEHICLE)
    for got, kind, m, theta in sorted(rows, key=lambda x: x[:2]):
        x = hub.push(m)
        if kind:
            score[m.source].clock(got, x.offset, x.std, theta)
        if kind == 2:
            score[m.source.replace("stamps", "olson")].clock(got, *rivals[m.source].push(m.stamp, m.arrival), theta)
    return r["group"], {k: s.result() for k, s in score.items()}


# ---- link: senders without objects ---------------------------------------------------------------------------------------
EVENTS = {  # what happens to the scored sender, and to the others
    "nothing happens": (None, None),
    "its clock goes 100 ms back": ("back", None),
    "network 100 ms slower for all": ("slower", "slower"),
    "network 100 ms slower for this sender alone": ("slower", None),
}
OTHERS, AFTER = (0, 1, 2, 5), 20.0


def second_car():
    """Drives of the second car as in ``run_remote.drives``. Its files have no positions, so the direction up comes from the satellite receiver."""
    from scipy.interpolate import make_smoothing_spline

    parts, out = {}, []
    for p in sorted((CACHE / "second_car" / "comma2k19" / "Chunk_3").glob("*/*/")):
        t, v = (np.load(p / "global_pose" / n) for n in ("frame_times", "frame_velocities"))
        parts.setdefault(p.parent.name, []).append((t, v, np.load(p / "processed_log/GNSS/live_gnss_ublox/value")[0, :2]))
    for route, segs in parts.items():
        segs.sort(key=lambda s: s[0][0])
        t, v = (np.concatenate(q) for q in list(zip(*segs))[:2])
        lat, lon = np.radians(segs[0][2])
        east, north = np.array([-np.sin(lon), np.cos(lon), 0]), np.array([-np.sin(lat) * np.cos(lon), -np.sin(lat) * np.sin(lon), np.cos(lat)])
        for i in np.split(np.arange(len(t)), np.flatnonzero(np.diff(t) > 0.2) + 1):
            for k in range(int((t[i[-1]] - t[i[0]]) // R.LENGTH)):
                j = i[(t[i] >= t[i[0]] + k * R.LENGTH) & (t[i] < t[i[0]] + (k + 1) * R.LENGTH)]
                s, u = np.unique(t[j] - t[j[0]], return_index=True)
                sp = [make_smoothing_spline(s, v[j][u] @ a, lam=1e-3) for a in (east, north)]
                grid = np.arange(0, s[-1], 0.05)
                out.append(dict(group=route, name=f"{route}/{k}", t=grid, x=np.c_[sp[0].antiderivative()(grid), sp[1].antiderivative()(grid), sp[0](grid), sp[1](grid)]))
    return out


def link(x):
    event, others, i, pick, pool = x
    mine, theirs = EVENTS[event]
    rng = np.random.default_rng([i, 21])
    rows = []
    for q, (v, o, k) in enumerate(pick):
        m = R.scenario(v, o, ("etsi", "late", 0.03 if q == 0 else float(rng.uniform(-0.1, 0.1)), mine if q == 0 else theirs), 100 * i + k, pool)
        rows += [(a, q, s, theta) for a, s, theta in zip(m["a"].tolist(), m["s"].tolist(), m["theta"].tolist())]
    hub, olson, out = Hub(remote=Source(delay=R.LEAST_KNOWN, link="one network")), W.Arrivals(), []
    for a, q, s, theta in sorted(rows):
        got = hub.push(Message(f"vehicle {q}", a, s))
        if q or a < R.START:
            if not q:
                olson.push(s, a)
            continue
        c = hub.clocks["vehicle 0"].filter
        p, best = c.back, olson.push(s, a)[0]
        answers = [best, got.offset]
        if c.fallen > FALL:  # the same filter without the others, with a vote of the others, and told the truth
            slow = [hub.clocks[f"vehicle {k}"].filter.fallen > FALL for k in range(1, len(pick)) if f"vehicle {k}" in hub.clocks]
            for back in (0.25, 0.25 if not slow else 0.001 if np.mean(slow) > 0.5 else 0.999, 0.999 if mine == "back" else 0.001):
                c.back = back
                answers.append(c.now().offset)
            c.back = p
        else:
            answers += 3 * [got.offset]
        out.append((a, *(1e3 * abs(x - theta) for x in answers), abs(got.offset - theta) < 2 * got.std, p if c.fallen > FALL else np.nan))
    x = np.array(out)
    after = (x[:, 0] >= R.MID) & (x[:, 0] < R.MID + AFTER)
    late = after & (x[:, 0] >= R.MID + 8)
    names = ("arrival times (Olson)", "hub", "RemoteClock", "vote of the others", "told the cause")
    return dict(event=event, others=others, group=pick[0][0]["group"], all=dict(zip(names, x[:, 1:6].mean(0).tolist())), after=dict(zip(names, x[after, 1:6].mean(0).tolist())),
                covered=float(x[after, 6].mean()), clock=float(np.nanmean(x[late, 7])) if np.isfinite(x[late, 7]).any() else None)


# ---- live: this computer ---------------------------------------------------------------------------------------------------
AHEAD = 0.03  # s, all vehicles of the live run


def _vehicles(tell, msgs, T, count):
    """Another process: an MQTT broker and the vehicles, each message stamped when it is sent."""
    from tests.brokers import MqttBroker
    from tuahub import SteadyClock, pack

    clock, rng = SteadyClock(), np.random.default_rng(0)
    todo = sorted((float((m["a"] + rng.uniform(0, 0.1)) % T), k, m) for k in range(count) for m in msgs if m["a"] < T)
    with MqttBroker() as broker:
        tell.put(broker.port)
        while not broker.filters:
            time.sleep(0.01)
        began = clock()

        def send(k, m):
            broker.send(f"v2x/{k}", pack(Message(f"vehicle {k}", 0.0, clock() + AHEAD, xy=m["shared"], velocity=m["v"], std=m["std"], origin=m["origin"])))

        for t, k, m in todo:
            while (wait := began + t - clock()) > 0:
                time.sleep(min(wait, 0.002) if wait > 0.0005 else 0)
            broker.loop.call_soon_threadsafe(send, k, m)
        time.sleep(0.3)


def live(seconds=10.0, counts=(8, 40)):
    """Vehicles in another process over real MQTT connections, own sensors at full rate. When is a message noted, and what does it cost?"""
    import multiprocessing
    import threading

    from tuahub import Mqtt, Service, SteadyClock, unpack, warm_up

    warm_up()
    r, out = scenes("dev")[3], {}
    msgs, seen, _, T, _ = W.scenario(r, W.CASES[REMOTE[0]], r["index"])
    T = min(T, seconds)
    rows = sorted(((a, m) for a, _, m, _ in camera(r, seen, T, 0.0, 0.0) + pose_messages(r, T) if 0 < a < T), key=lambda x: x[0])
    span = lambda x: dict(n=len(x), median=float(np.median(x)), p99=float(np.percentile(x, 99)), most=float(np.max(x)))
    for count in counts:
        took, hub, clock, done = {}, Hub(own(LAG), remote=VEHICLE), SteadyClock(), []
        plain = hub.push

        def push(m):
            a = time.perf_counter()
            got = plain(m)
            took.setdefault("vehicle" if m.source.startswith("vehicle") else m.source, []).append(1e3 * (time.perf_counter() - a))
            return got

        hub.push = push
        tell = multiprocessing.get_context("spawn").Queue()
        others = multiprocessing.get_context("spawn").Process(target=_vehicles, args=(tell, msgs, T, count), daemon=True)
        others.start()
        with Service(hub, [Mqtt("127.0.0.1", {"v2x/+": unpack}, port=tell.get(timeout=30))], clock=clock, out=lambda a: done.append((a.message, clock()))) as s:

            def mine():
                began = clock()
                for t, m in rows:
                    time.sleep(max(began + t - clock(), 0))
                    now = clock()
                    s.push(Message(m.source, now, now - (m.arrival - m.stamp), m.value, m.behind, xy=m.xy, ids=m.ids, in_car=m.in_car, origin=m.origin))

            thread = threading.Thread(target=mine)
            thread.start(), thread.join(), others.join(20)
        far = [(m, t) for m, t in done if m.source.startswith("vehicle")]
        out[str(count)] = dict(seconds=T, per_second=len(far) / T, cost_ms={k: span(v) for k, v in took.items()}, busy=float(sum(map(sum, took.values())) / 1e3 / T),
                               noted_ms=span([1e3 * (m.arrival - m.stamp + AHEAD) for m, _ in far]), answered_ms=span([1e3 * (t - m.arrival) for m, t in far]), lost=s.lost, broken=sum(s.broken.values()))
        q = out[str(count)]
        print(f"{count} vehicles, {q['per_second']:.0f} messages/s: noted {q['noted_ms']['median']:.2f} ms after sending (99 %: {q['noted_ms']['p99']:.2f}), answered {q['answered_ms']['median']:.2f} ms after that "
              f"(99 %: {q['answered_ms']['p99']:.2f}), hub busy {q['busy']:.0%}, lost {q['lost']}, broken {q['broken']}; cost per message in ms: " + ", ".join(f"{k} {v['median']:.2f}" for k, v in q["cost_ms"].items()))
    return out


# ---- summary -----------------------------------------------------------------------------------------------------------
def against(x, y, g):
    """Mean difference with a 95 % interval over the drives."""
    d = np.asarray(x) - np.asarray(y)
    return [float(d.mean()), *map(float, bootstrap(d, g))]


def summary_town(done):
    g = np.array([k for k, _ in done])
    get = lambda setup, case, key: np.array([o[setup][case].get(key, np.nan) for _, o in done])
    out = {}
    for setup in done[0][1]:
        out[setup] = {}
        for case in done[0][1][setup]:
            q = {k: float(np.mean(get(setup, case, k))) for k in done[0][1][setup][case]}
            for k in ("sq", "sq_after"):
                if k in q:
                    q[k.replace("sq", "rmse")] = float(np.sqrt(q.pop(k)))
            if " ahead, checked" in setup and case in REMOTE:
                other = setup.split(",")[0] + ", believed"
                q["ms vs believed"] = against(get(setup, case, "ms"), get(other, case, "ms"), g)
                q["rmse vs believed"] = against(np.sqrt(get(setup, case, "sq")), np.sqrt(get(other, case, "sq")), g)
                q["ms vs own clock right"] = against(get(setup, case, "ms"), get("own clock right, believed", case, "ms"), g)
            out[setup][case] = q
    return dict(scenes=len(done), drives=len(set(g)), rows=out)


def show_town(s):
    print(f"{s['scenes']} scenes, {s['drives']} drives. Columns: {', '.join(REMOTE)}")
    for key, title in (("ms", "clock error of the other vehicle, ms"), ("ms_after", "the same in the 5 s after the event"), ("covered", "share within 2 std"), ("right", "right cause named"),
                       ("rmse", "hidden object, RMSE in m"), ("rmse_after", "the same in the 5 s after"), ("inside", "share inside the 95 % region")):
        print(f"\n{title}")
        for n, row in s["rows"].items():
            if key in row[REMOTE[0]]:
                print(f"  {n:52s}" + "".join(f"{row[c][key]:8.2f}" if key not in ("ms", "ms_after") else f"{row[c][key]:8.1f}" for c in REMOTE))
    for n, row in s["rows"].items():
        if "own camera" in row:
            print(f"own camera, {n}: {row['own camera']['ms']:.1f} ms, {row['own camera']['ms_after']:.1f} after the middle, {row['own camera']['covered']:.2f} within 2 std")


def summary_smart(done):
    g, out = np.array([k for k, _ in done]), {}
    for case in SMART:
        get = lambda n, k: np.array([o[case][n][k] for _, o in done])
        names = [n for n in done[0][1][case] if n != "objects"]
        out[case] = {n: {k: float(np.mean(get(n, k))) for k in ("ms", "ms_after", "covered")} for n in names}
        out[case]["objects"] = float(np.mean([o[case]["objects"] for _, o in done]))
        for n in names[1:]:
            out[case][names[0]][f"vs {n}"] = against(get(names[0], "ms"), get(n, "ms"), g)
    return dict(scenes=len(done), drives=len(set(g)), rows=out)


def show_smart(s):
    for case, rows in s["rows"].items():
        print(f"{case}: {s['scenes']} scenes, {rows['objects']:.1f} objects per message")
        for n, q in rows.items():
            if n != "objects":
                print(f"  {n:32s}{q['ms']:7.1f} ms {q['ms_after']:7.1f} in the 5 s after the middle, within 2 std {q['covered']:.2f}  " + "  ".join(f"{k} {v[0]:.1f} [{v[1]:.1f}, {v[2]:.1f}]" for k, v in q.items() if k.startswith("vs")))


def summary_receipt(done):
    g, out = np.array([k for k, _ in done]), {}
    get = lambda n, k: np.array([o[n][k] for _, o in done])
    for n in done[0][1]:
        kind, case, place = n.split("|")
        out.setdefault(case, {}).setdefault(place, {})[kind] = dict(ms=float(get(n, "ms").mean()), covered=float(get(n, "covered").mean()),
                                                                    more=against(get(n, "ms"), get(f"{kind}|{case}|{next(iter(PLACES))}", "ms"), g))
    return dict(scenes=len(done), drives=len(set(g)), rows=out)


def show_receipt(s):
    for case, rows in s["rows"].items():
        print(f"{case}: clock error in ms (share within 2 std)")
        for place, q in rows.items():
            print(f"  {place:44s}" + "   ".join(f"{k} {v['ms']:5.1f} ({v['covered']:.2f})" for k, v in q.items()))


def summary_link(done):
    out = {}
    for e in EVENTS:
        for n in OTHERS:
            q = [d for d in done if d["event"] == e and d["others"] == n]
            g = np.array([d["group"] for d in q])
            get = lambda part, k: np.array([d[part][k] for d in q])
            seen = [d["clock"] for d in q if d["clock"] is not None]
            out.setdefault(e, {})[str(n)] = dict(
                after={k: float(get("after", k).mean()) for k in q[0]["after"]}, all={k: float(get("all", k).mean()) for k in q[0]["all"]}, covered=float(np.mean([d["covered"] for d in q])),
                clock=float(np.mean(seen)) if seen else None, noticed=len(seen) / len(q), **{f"vs {k}": against(get("after", "hub"), get("after", k), g) for k in ("RemoteClock", "vote of the others", "arrival times (Olson)")})
    return dict(drives=len({d["group"] for d in done}), pieces=len(done) // len(EVENTS) // len(OTHERS), rows=out)


def show_link(s):
    print(f"{s['pieces']} pieces of 180 s from {s['drives']} drives. Clock error in ms in the {AFTER:.0f} s after the event")
    for e, rows in s["rows"].items():
        for n, q in rows.items():
            print(f"  {e:44s} {n} others  " + "  ".join(f"{k.split(' (')[0]} {v:5.1f}" for k, v in q["after"].items()) + f"  | within 2 std {q['covered']:.2f} | P(clock) {q['clock'] if q['clock'] is None else round(q['clock'], 2)} in {q['noticed']:.0%}"
                  f" | vs RemoteClock {q['vs RemoteClock'][0]:.1f} [{q['vs RemoteClock'][1]:.1f}, {q['vs RemoteClock'][2]:.1f}]")


def rules(x):
    """Written down on 2026-12-25, after the development data and before any held-out data was scored by this file.

    The town scenes of the held-out half have been scored once before, for the witness alone (``run_witness``). Nothing was changed
    after that, but they are not fresh. The drives of the second car are.
    """
    town, smart, receipt, link = (x[k]["rows"] for k in ("town", "smart", "receipt", "link"))
    ahead, step, right, blind = "own 60 ms ahead", "own steps 60 ms ahead", "own clock right", "smallest delay not known"
    ms = lambda setup, how: np.mean([town[f"{setup}, {how}"][c]["ms"] for c in REMOTE])
    better = lambda setup, key: {c: town[f"{setup}, checked"][c][f"{key} vs believed"] for c in REMOTE}
    one, two, three = better(ahead, "ms"), better(step, "ms"), better(ahead, "rmse")
    gone = 1 - (ms(ahead, "checked") - ms(right, "believed")) / (ms(ahead, "believed") - ms(right, "believed"))
    cost = ms(right, "checked") - ms(right, "believed")
    inside = {c: town[f"{ahead}, checked"][c]["inside"] for c in REMOTE}
    car = smart[blind]["camera, seen from the car"]
    quiet = receipt[REMOTE[0]]
    ratio = quiet["in a loop every 100 ms"]["stamps"]["ms"] / quiet["in the thread of the socket"]["stamps"]["ms"]
    objects = {k: v["objects"]["ms"] for k, v in quiet.items()}
    after = lambda e: {n: link[e][n] for n in map(str, OTHERS[1:])}
    back = {n: [q["after"]["hub"] / q["after"]["RemoteClock"], *q["vs RemoteClock"]] for n, q in after("its clock goes 100 ms back").items()}
    slower = {n: q["vs RemoteClock"] for n, q in after("network 100 ms slower for all").items()}
    nothing = {n: q["vs RemoteClock"][0] for n, q in after("nothing happens").items()}
    alone = {n: q["vs RemoteClock"] for n, q in after("network 100 ms slower for this sender alone").items()}
    honest = {c: town[f"{right}, checked"][c]["covered"] for c in REMOTE}
    return {
        "1 own clock 60 ms ahead: checking it beats believing it, clock error of the other vehicle (95 % interval, all four cases)": (all(v[2] < 0 for v in one.values()), one),
        "2 at least 80 % of the clock error that the own clock causes in others is gone": (gone >= 0.8, gone),
        "3 checking a right own clock costs at most 2 ms": (cost <= 2, cost),
        "4 own clock steps by 60 ms: checking beats believing in at least three of four cases (95 % interval)": (sum(v[2] < 0 for v in two.values()) >= 3, two),
        "5 own clock 60 ms ahead: smaller error of the hidden object in at least three of four cases (95 % interval)": (sum(v[2] < 0 for v in three.values()) >= 3, three),
        "6 at least 95 % of the positions inside the 95 % region, own clock 60 ms ahead and checked": (min(inside.values()) >= 0.95, inside),
        "7 own camera without motion and with unknown delay: objects beat arrival times (95 % interval)": (car["vs arrival times (Olson)"][2] < 0, car["vs arrival times (Olson)"]),
        "8 the same: comparing in the frame of the car beats comparing on the map (95 % interval)": (car["vs camera, on the map"][2] < 0, car["vs camera, on the map"]),
        "9 a loop of 100 ms at least doubles the clock error of senders without objects": (ratio >= 2, ratio),
        "10 shared objects keep it below 15 ms wherever the time of receipt is noted": (max(objects.values()) < 15, objects),
        "11 clock goes back: one other sender or more lowers the error by at least 30 % (95 % interval below 0)": (all(v[0] <= 0.7 and v[3] < 0 for v in back.values()), back),
        "12 network slower for all: one other sender or more lowers the error (95 % interval)": (all(v[2] < 0 for v in slower.values()), slower),
        "13 nothing happens: the others change the error by at most 1 ms": (max(map(abs, nothing.values())) <= 1, nothing),
        "expected to fail: A network slower for one sender alone, the others do no harm (95 % interval)": (all(v[1] <= 0 for v in alone.values()), alone),
        "expected to fail: B at least 90 % of the clock errors within 2 std, own clock right": (min(honest.values()) >= 0.9, honest),
    }


def fingerprint():
    """Changes with every change of the hub or of this study."""
    import hashlib
    from pathlib import Path

    here = Path(__file__).resolve().parent
    return hashlib.sha256(b"".join(f.read_bytes().replace(b"\r\n", b"\n") for f in sorted([*(here.parent / "tuahub").rglob("*.py"), here / "run_hub.py"]))).hexdigest()[:16]


def main(part="dev", what="town", every=None):
    began, file = time.time(), RESULTS / f"hub{'_dev' if part == 'dev' else ''}.json"
    known = json.loads(file.read_text()) if file.exists() else {}
    if part == "rules":
        known["rules"] = {k: [bool(ok), n] for k, (ok, n) in rules(known).items()}
        for k, (ok, n) in known["rules"].items():
            print("passed" if ok else "FAILED", "|", k, "|", json.dumps(n)[:300])
        file.write_text(json.dumps(known, indent=1))
        return
    if what == "live":
        out = live()
    elif what == "link":
        recs = R.pairs(split(R.drives())[0] if part == "dev" else second_car())
        pool = [np.clip(x - np.percentile(x, 1), 0, None) for d in comma_times()[::4] for x in [d["ublox_t"] - d["ublox_utc"]]]
        todo = []
        for i in range(0, len(recs), int(every or (3 if part == "dev" else 1))):
            rng = np.random.default_rng([i, 22])
            others = rng.choice([k for k in range(len(recs)) if k != i], max(OTHERS), replace=False).tolist()
            todo += [(e, n, i, [(*recs[k][:2], k) for k in (i, *others[:n])], pool) for e in EVENTS for n in OTHERS]
        with ProcessPoolExecutor(WORKERS) as ex:
            out = summary_link(list(ex.map(link, todo, chunksize=4)))
        show_link(out)
    else:
        some = scenes(part)[:: int(every or (5 if part == "dev" else 1))]
        with ProcessPoolExecutor(WORKERS) as ex:
            done = list(ex.map(dict(town=town, smart=smart, receipt=receipt)[what], some, chunksize=2))
        out = globals()[f"summary_{what}"](done)
        globals()[f"show_{what}"](out)
    print(f"{time.time() - began:.0f} s")
    known = json.loads(file.read_text()) if file.exists() else {}  # another part may have finished in between
    file.write_text(json.dumps({**known, what: out, "code": {**known.get("code", {}), what: fingerprint()}}, indent=1))


if __name__ == "__main__":
    main(*sys.argv[1:])
