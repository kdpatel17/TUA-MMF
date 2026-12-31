"""What if a message arrives seconds late, and not milliseconds?

    python -m evaluation.run_long_delay town|road|own|minute [every]    scores one part and prints the comparison
    python -m evaluation.run_long_delay choose                   the six drives on which the settings and the option were chosen
    python -m evaluation.run_long_delay settings|belief          the same drives: which of the four settings does what, and what if only the belief about the delay changes?
    python -m evaluation.run_long_delay why                      scored drives: what failed scenes have in common
    python -m evaluation.run_long_delay rules                    checks what was expected

town    another vehicle reports objects, and some of them the own car sees too
road    senders without objects on the motorway: only stamps and arrival times
own     the own camera (yaw rate against the gyro), for example with a slow computer behind it
minute  simulated traffic. The town scenes end after 20 s, too early to see what a delay that stays does in the end

The other studies delay messages by about 160 ms and let a network become 100 ms slower. Here the same messages come up to 5 s later
(10 s on the motorway), in the ways in which that happens. A clock that is wrong by as much is the look-alike: in the arrival times of one
sender, both are the same.

**A stress test on development data.** The held-out scenes are used up, so this shows limits and is no new proof of quality. "As it is" is the
hub without the option ``Source(late=...)``. The option was built because of the first run of this study, and a prototype of it was scored here
before. ``OtherSettings`` shows how far one gets with other numbers alone. Both were chosen on 6 of the 27 development drives, and only the
other 21 are scored.
"""
from __future__ import annotations

import dataclasses
import json
import math
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np

import tuahub.hub
from evaluation import run_hub as H
from evaluation import run_remote as R
from evaluation import run_witness as W
from evaluation.data import RESULTS, split
from evaluation.run_clock import bootstrap
from tuahub import Aligned, Hub, Message, ObjectFuser, Source, SharedObjectClock

WRONG = 100.0  # ms. A clock that is further off for most messages counts as wrong. At 10 m/s this is one metre
USUAL = "as usual"  # about 160 ms: the smallest delay of 20 to 80 ms, and 110 ms on average on top of it
ALWAYS, VARIES, SUDDEN, LOST, BOTH, BEHIND, BACK = (
    "always slow", "slow and irregular", "suddenly slow", "connection lost, then all at once", "always slow, clock 120 ms ahead",
    "clock behind, network as usual", "clock goes back, network as usual")
GROWS = "a backlog grows for 20 s"  # only in the simulated minute
LATE = ALWAYS, VARIES, SUDDEN, LOST  # the message is late. In the last two rows it is not, but it looks like it
WAYS = {ALWAYS: (0.3, 1.0, 2.0, 3.0, 5.0), **{w: (1.0, 3.0, 5.0) for w in (VARIES, SUDDEN, LOST, BOTH, BEHIND, BACK)}}  # seconds on top of the usual delay
ORDINARY = "clock jumps 100 ms back", "network 100 ms slower", "stamps 120 ms ahead"  # cases of run_witness: what do the settings and the option cost there?


# ---- the same messages, but later ------------------------------------------------------------------------------------
def later(t, a, way, d, mid, rng):
    """Times of receipt of messages that were sent at ``t`` and would have come at ``a``."""
    a = np.array(a, float)
    if way in (ALWAYS, BOTH):
        a += d
    if way == VARIES:
        a += d * rng.lognormal(-0.125, 0.5, len(a))  # d on average, two thirds of the messages between 0.5 and 1.5 d
    if way == SUDDEN:
        a += d * (t >= mid)
    if way == GROWS:
        a += d * np.clip((t - mid) / 20, 0, 1)
    if way == LOST:  # nothing gets through for d seconds, then the queue is sent in order
        held = np.flatnonzero((a >= mid) & (a < mid + d))
        a[held[np.argsort(t[held])]] = mid + d + 0.002 * np.arange(len(held))
    return a


def clock_error(t, way, d, mid):
    return 0.12 * (way == BOTH) - d * ((way == BEHIND) + (way == BACK) * (t >= mid))


def version(msgs, way, d, mid, T, rng):
    t = np.array([m["t"] for m in msgs])
    a, extra = later(t, [m["a"] for m in msgs], way, d, mid, rng), clock_error(t, way, d, mid)
    return sorted((dict(m, a=float(x), s=m["s"] + float(y), theta=m["theta"] + float(y)) for m, x, y in zip(msgs, a, extra) if x < T), key=lambda m: m["a"])


# ---- other numbers, or the option ------------------------------------------------------------------------------------
class OtherSettings(Hub):
    """The hub with four other numbers. A delay of seconds counts as possible, and the own objects are remembered for longer."""

    def __init__(self, delay=(0.4, 1.0), memory=10.0, scale=30.0, change=1.5, link=None):
        super().__init__({"lidar": Source("reference")}, remote=Source(delay=delay, link=link))  # belief about the smallest delay, before: 0.05 +- 0.02 s
        self.tracks.history = memory  # s, before: 3
        self.scale = scale  # s from which on a sender is said to use another time scale, before: 3
        self.change = change  # s, how much a delay may change, before: 0.2

    def _to_time_scale(self, c, m):
        before, tuahub.hub.LATE["remote"] = tuahub.hub.LATE["remote"], self.scale
        try:
            return super()._to_time_scale(c, m)
        finally:
            tuahub.hub.LATE["remote"] = before

    def _by_objects(self, c, m, stamp):
        new, out = not isinstance(c.filter, SharedObjectClock), super()._by_objects(c, m, stamp)
        if new:
            clock, (entries, value, _), place = c.filter.fresh
            c.filter.fresh = clock, (entries, value, self.change), place
        return out


UP_TO = 15.0  # s; more than the longest delay here, because irregular messages take longer than the average
AS_IS, OTHER, OPTION, OLSON = "hub, as it is", "hub, other settings", f"hub, late={UP_TO:g}", "arrival times (Olson)"
HUBS = {AS_IS: lambda: Hub({"lidar": Source("reference")}, remote=H.VEHICLE), OTHER: OtherSettings, OPTION: lambda: Hub({"lidar": Source("reference")}, remote=dataclasses.replace(H.VEHICLE, late=UP_TO))}
STEPS = {AS_IS: HUBS[AS_IS], "only the belief about the delay": lambda: OtherSettings(memory=3.0, scale=3.0, change=0.2), "only memory and limit": lambda: OtherSettings(delay=H.VEHICLE.delay, change=0.2),
         "belief, memory and limit": lambda: OtherSettings(change=0.2), OTHER: OtherSettings}
_believes = lambda *delay: lambda: Hub({"lidar": Source("reference")}, remote=Source(delay=delay))
BELIEFS = {f"{a:g} ± {b:g} s": _believes(a, b) for a, b in ((0.05, 0.02), (0.05, 0.05), (0.2, 0.2), (0.4, 1.0))}  # smallest delay. The first is this study, the second docs/07


# ---- town: senders with objects ----------------------------------------------------------------------------------------
class Arrived:
    """The delay is ignored: a message counts as captured when it arrives."""

    def push(self, s, a):
        return s - a, 0.0


IGNORED, LIMIT = "arrival taken as capture time", "true clock, then position"
W.ROWS[IGNORED] = Arrived, None
PLACED = IGNORED, W.RAW, W.OLSON, W.POSE, "RemoteClock, then position", LIMIT  # rivals for the position of the hidden object, always slow


class Score(H.Score):
    """Clock error per message and position error of the hidden object at 10 Hz, both in the second half of the scene."""

    def __init__(self, mid):
        super().__init__(mid)
        self.silent = 0

    def hear(self, a, got, theta):
        if got is not None:
            self.clock(a, got.offset, got.std, theta)
        elif a >= W.START:
            self.silent += 1  # the hub gave no answer

    def result(self):
        out = {}
        if len(self.ms):
            e = 1e3 * np.abs(self.ms)
            out.update(ms=e.mean(), typical=np.median(e), wrong=np.median(e) > WRONG, covered=np.mean(e < 2e3 * np.array(self.std)), silent=self.silent / (self.silent + len(e)))
        if len(self.sq):
            out.update(sq=np.mean(self.sq), inside=np.mean(np.array(self.ne) < 5.991))
        return {k: float(v) for k, v in out.items()}


def town(r, hubs=HUBS, rivals=True, ways=WAYS):
    """One hub hears all versions of the other vehicle at once. Each has a name of its own, so they do not touch each other.

    The hidden object is scored twice: from the other vehicle alone, and as if the own car saw it too (``fused``). In the second case the
    late messages should help a little, or at least do no harm.
    """
    msgs, own, mid, T, truth = W.scenario(r, W.CASES["nothing happens"], r["index"])
    W.START = mid
    todo = {(USUAL, 0.0): msgs, **{(w, d): version(msgs, w, d, mid, T, np.random.default_rng([r["index"], 31])) for w, ds in ways.items() for d in ds},
            **{(c, 0.0): W.scenario(r, W.CASES[c], r["index"])[0] for c in ORDINARY}}
    rows = [(q + W.OWN_LATENCY, 0, Message("lidar", q + W.OWN_LATENCY, q, xy=xy, ids=ids), None) for q, ids, xy in own]
    rows += [(q, 2, None, None) for q in np.arange(0.1, T - 0.1, 0.1).tolist()]
    out = {}
    for key, ms in todo.items():
        name, olson, s = "|".join(map(str, key)), W.Arrivals(), Score(mid)
        for m in ms:
            hidden = m["o"] is not None
            add = lambda a, b: np.vstack([a, b]) if hidden else a
            rows.append((m["a"], 1, Message(name, m["a"], m["s"], xy=add(m["shared"], m["o"]), velocity=add(m["v"], m["ov"]), std=np.r_[m["std"], [W.OBJECT_STD] * hidden], origin=m["origin"]), (m["theta"], hidden)))
            s.clock(m["a"], *olson.push(m["s"], m["a"]), m["theta"])
        out[name] = {OLSON: s.result()}
        if rivals and key[0] in (USUAL, ALWAYS):
            for n in PLACED:
                got = W.follow(n, ms, own, mid, T, truth, {})
                out[name][n] = {**{k: got[k] for k in ("sq", "ms", "inside")}, **out[name].get(n, {})}
    rng = np.random.default_rng([r["index"], 32])
    for q, *_ in own:
        if rng.random() < W.FOUND:
            z = (truth(q) + rng.normal(0, W.OWN_STD, 2))[None]
            rows.append((q + W.OWN_LATENCY, 3, Aligned(Message("own", q + W.OWN_LATENCY, q, xy=z, std=np.array([W.OWN_STD])), 0.0, 0.0, 0.0, "reference", z), None))
    rows.sort(key=lambda x: x[:2])
    slow = [n for n in out if n.startswith((USUAL, ALWAYS + "|"))]
    for h in hubs:
        hub, score = hubs[h](), {n: Score(mid) for n in out}
        fused, sq = {n: ObjectFuser(2, accel_std=W.ACCEL) for n in (*slow, "own")}, {n: [] for n in (*slow, "own")}
        for a, kind, m, x in rows:
            if kind == 3:
                for f in fused.values():
                    f.add(m)
                continue
            if kind == 2:
                for s in score.values():
                    s.place(a, truth(a))
                for n, f in fused.items():
                    if a >= mid and f.ready:
                        sq[n].append(((f.predict(a)[0][:2] - truth(a)) ** 2).sum())
                continue
            got = hub.push(m)
            if kind == 1:
                score[m.source].hear(a, got, x[0])
                if got is not None and x[1]:
                    score[m.source].fuser.add(got, len(m.xy) - 1)
                    if m.source in fused:
                        fused[m.source].add(got, len(m.xy) - 1)
        for n, s in score.items():
            out[n][h] = s.result()
            if n in slow:
                out[n][h]["fused"] = float(np.mean(sq[n]))
                out[n]["own car alone"] = dict(fused=float(np.mean(sq["own"])))
    return r["group"], out


def settings(r):
    return town(r, STEPS, False, {ALWAYS: (1.0, 2.0, 3.0, 5.0), SUDDEN: (1.0, 3.0, 5.0), BEHIND: (1.0, 3.0)})


def belief(r):
    return town(r, BELIEFS, False, {ALWAYS: (0.1, 0.3, 1.0, 2.0, 3.0), BEHIND: (0.3, 1.0)})


def why(r):
    """Moving objects per message in the first 15 messages, and whether the hub as it is ends up wrong when all messages are 1 or 2 s late."""
    out = town(r, {AS_IS: HUBS[AS_IS]}, False, {ALWAYS: (1.0, 2.0)})[1]
    first = W.scenario(r, W.CASES["nothing happens"], r["index"])[0][:15]
    moving = float(np.mean([(np.hypot(*m["v"].T) > 2).sum() for m in first]))
    return {d: (out[f"{ALWAYS}|{d}"][AS_IS]["wrong"], moving) for d in (1.0, 2.0)}


def drives():
    """Development scenes, as (for choosing, for scoring), split by drive."""
    dev = W.meetings()[0]
    names = sorted({r["group"] for r in dev})
    return [r for r in dev if r["group"] in names[::5]], [r for r in dev if r["group"] not in names[::5]]


# ---- road: senders without objects ---------------------------------------------------------------------------------------
ALL, ALONE, STAMPS, TOLD = f"{SUDDEN}, all senders", f"{SUDDEN}, this sender alone", "stamps trusted", "hub, told the usual delay"
ROAD = ALWAYS, VARIES, ALL, ALONE, LOST, BACK
ROAD_DELAYS, FROM, TO = (1.0, 3.0, 10.0), 70.0, 150.0  # s; the event is at R.MID = 110


def road(x):
    """The scored sender and two others on the same network. Errors from the event on; that is also where the others are scored."""
    i, pick = x
    base = [R.scenario(v, o, ("etsi", "late", (0.0, 0.05, -0.05)[q], None), 100 * i + k, None) for q, (v, o, k) in enumerate(pick)]
    out = {}
    for way, d in [(USUAL, 0.0), *((w, d) for w in ROAD for d in ROAD_DELAYS)]:
        rows = []
        for q, (m, (*_, k)) in enumerate(zip(base, pick)):
            kind = SUDDEN if way == ALL or way == ALONE and q == 0 else way if way in (ALWAYS, VARIES, LOST) or way == BACK and q == 0 else USUAL
            a, extra = later(m["t"], m["a"], kind, d, R.MID, np.random.default_rng([i, k, 41])), clock_error(m["t"], kind, d, R.MID)
            use = (m["t"] > FROM) & (a < TO)
            rows += [(*z, q) for z in zip(a[use].tolist(), (m["s"] + extra)[use].tolist(), (m["theta"] + extra)[use].tolist())]
        source = lambda extra, late=None: Source(delay=(R.LEAST_KNOWN[0] + extra, R.LEAST_KNOWN[1]), link="one network", late=late)
        hubs = {AS_IS: Hub(remote=source(0.0)), OTHER: OtherSettings(link="one network"), OPTION: Hub(remote=source(0.0, UP_TO)), **({TOLD: Hub(remote=source(d))} if way == ALWAYS else {})}
        rivals, e = {OLSON: W.Arrivals(), "RemoteClock": W.Remote()}, {}
        for a, s, theta, q in sorted(rows):
            got = {n: h.push(Message(f"vehicle {q}", a, s)) for n, h in hubs.items()}
            if q == 0:
                said = {STAMPS: 0.0, **{n: c.push(s, a)[0] for n, c in rivals.items()}, **{n: x.offset if x is not None else np.nan for n, x in got.items()}}
                if a >= R.MID:
                    for n, x in said.items():
                        e.setdefault(n, []).append(1e3 * abs(x - theta))
        out[f"{way}|{d}"] = {n: dict(ms=float(np.nanmean(v)), typical=float(np.nanmedian(v)), wrong=float(np.nanmedian(v) > WRONG)) for n, v in e.items()}
    return pick[0][0]["group"], out


# ---- own: the camera of the own car ------------------------------------------------------------------------------------------
CAMERA_DELAYS = 0.0, 0.3, 0.5, 1.0, 2.0, 3.0


def own(r):
    """The camera clock is 60 ms ahead, and its messages come later than usual. The hub knows the usual delay from before, or the new one."""
    T, out = r["t1"] - r["t0"], {}
    W.START = 0.5 * T
    rows = H.camera(r, [], T, 0.06, 0.0)
    for d in CAMERA_DELAYS:
        late = sorted(((a + d * (k == 1), k, dataclasses.replace(m, arrival=a + d * (k == 1)), theta) for a, k, m, theta in rows), key=lambda x: x[:2])
        for name, told in (("not told", 0.0), ("told", d)):
            hub, s = Hub({"gyro": Source("reference"), "camera": Source("own", H.CAMERA, reference="gyro", delay=(H.DELAY[0] + told, H.DELAY[1]), lag=H.LAG)}), Score(W.START)
            for a, kind, m, theta in late:
                if a >= T:
                    break
                got = hub.push(m)
                if kind == 1:
                    s.hear(a, got, theta)
            out.setdefault(f"{USUAL if d == 0 else ALWAYS}|{d}", {})[name] = s.result()
    return r["group"], out


# ---- a simulated minute --------------------------------------------------------------------------------------------------------
STAYS, QUEUE = "suddenly slow, and it stays so", "old messages wait when the hub starts"
EVENT, MINUTE = 20.0, {STAYS: (1.0, 2.0, 3.0, 5.0), GROWS: (1.0, 3.0, 5.0), LOST: (3.0, 10.0, 20.0), QUEUE: (1.0, 3.0, 5.0, 10.0)}
SINCE = {"first 10 s": (0.0, 10.0), "25 to 35 s": (25.0, 35.0)}  # after the first late message


def minute(seed, T=80.0):
    """Added after the other parts, without an expectation: what does the hub do in the long run, and what if it starts with a queue?

    Objects come one after the other and stay for 12 s, so about five are in view, and three of four move. Noise as in the town scenes.
    """
    rng = np.random.default_rng([seed, 51])
    came = np.arange(-12.0, T, 2.5)
    n, angle = len(came), rng.uniform(0, 2 * math.pi, len(came))
    middle, v = rng.uniform(-25, 25, (n, 2)), (rng.uniform(4, 12, n) * (rng.random(n) < 0.75) * [np.cos(angle), np.sin(angle)]).T
    seen, own, sent = lambda q: np.flatnonzero((came <= q) & (q < came + 12)), [], []
    noisy = lambda x, std: x + rng.normal(0, std, x.shape)
    for q in np.arange(0.0, T - 0.1, 0.1).tolist():
        k = seen(q)
        k = k[rng.random(len(k)) < W.FOUND]
        own.append((q + W.OWN_LATENCY, 0, Message("lidar", q + W.OWN_LATENCY, q, xy=noisy(middle[k] + v[k] * (q - came[k, None] - 6), W.OWN_STD), ids=k)))
    t = np.arange(0.03, T, 0.2)
    for q in t.tolist():
        k = seen(q)
        sent.append(dict(xy=noisy(middle[k] + v[k] * (q - came[k, None] - 6), W.OBJECT_STD), velocity=noisy(v[k], W.SPEED_STD), std=np.full(len(k), W.OBJECT_STD), origin=np.zeros(2)))
    usual, out = t + rng.uniform(*W.LEAST) + rng.lognormal(math.log(0.08), 0.8, len(t)), {}
    for ways in ((STAYS, GROWS, LOST), (QUEUE,)):  # with a queue the hub starts at the event, otherwise 20 s before it
        rows, late = [] if QUEUE in ways else list(own), {}
        if QUEUE in ways:
            rows += [x for x in own if x[0] >= EVENT]
        for way in ways:
            for d in MINUTE[way]:
                name = f"{way}|{d}"
                use, a = np.ones(len(t), bool), later(t, usual, SUDDEN if way == STAYS else way, d, EVENT, rng)
                if way == QUEUE:
                    use, held = usual >= EVENT - d, np.flatnonzero((usual >= EVENT - d) & (usual < EVENT))
                    a[held] = EVENT + 0.002 * np.arange(len(held))
                late[name] = EVENT + d * (way in (STAYS, LOST))
                rows += [(x, 1, Message(name, x, q, **m)) for x, q, m, u in zip(a.tolist(), t.tolist(), sent, use) if u and x < T]
        rows.sort(key=lambda x: x[:2])
        olson = {name: W.Arrivals() for name in late}
        for h, hub in [(OLSON, None), *((h, make()) for h, make in HUBS.items())]:
            said = {name: [] for name in late}
            for a, kind, m in rows:
                if hub is None and kind == 1:
                    said[m.source].append((a, olson[m.source].push(m.stamp, a)[0]))
                elif hub is not None:
                    got = hub.push(m)
                    if kind == 1:
                        said[m.source].append((a, np.nan if got is None else got.offset))  # the clocks are right, so this is the error
            for name, x in said.items():
                x = np.array(x)
                for part, (lo, hi) in SINCE.items():
                    a, e = x[(x[:, 0] >= late[name] + lo) & (x[:, 0] < late[name] + hi)].T
                    e = 1e3 * np.abs(e)
                    bad = a[~(e < WRONG)]  # also without an answer
                    out.setdefault(f"{name}|{part}", {})[h] = dict(ms=float(np.nanmean(e)), typical=float(np.nanmedian(e)), wrong=float(np.nanmedian(e) > WRONG), silent=float(np.isnan(e).mean()),
                                                                   until=float(bad[-1] - late[name]) if len(bad) else 0.0)
    return seed, out


# ---- summary -----------------------------------------------------------------------------------------------------------------
def summary(done):
    g, out = np.array([k for k, _ in done]), {}
    for version, methods in done[0][1].items():
        out[version] = {}
        for n in methods:
            get = lambda k: np.array([o[version][n].get(k, np.nan) for _, o in done])
            q = {k: float(np.nanmean(get(k))) for k in ("ms", "wrong", "covered", "silent", "until", "sq", "inside", "fused") if np.isfinite(get(k)).any()}
            for k in {"sq", "fused"} & set(q):
                q["rmse" if k == "sq" else k] = math.sqrt(q.pop(k))
            if np.isfinite(get("typical")).any():
                q["typical"] = float(np.nanmedian(get("typical")))
            if "wrong" in q:
                ok = np.isfinite(get("wrong"))
                q["wrong 95 %"] = [*map(float, bootstrap(get("wrong")[ok], g[ok]))]
            out[version][n] = q
    return dict(scenes=len(done), drives=len(set(g)), rows=out)


def show(s):
    print(f"{s['scenes']} scenes or pieces, {s['drives']} drives")
    for v, methods in s["rows"].items():
        print(f"\n{v}")
        for n, q in methods.items():
            print(f"  {n:42s}" + "".join(f"{t} {q[k]:{f}}   " for k, t, f in (("ms", "mean ms", "7.0f"), ("typical", "typical ms", "7.0f"), ("wrong", "wrong in", "5.0%"), ("covered", "within 2 std", ".2f"),
                                                                              ("rmse", "position m", "6.2f"), ("inside", "in 95 % region", ".2f"), ("silent", "no answer", ".2f"), ("until", "right after s", ".1f"),
                                                                              ("fused", "seen by the own car too: m", "5.2f")) if k in q))


def rules(x):
    """Written down on 2026-12-25, after the six drives for choosing and a first look at the other two parts, before anything was scored.

    Number 6 was written for the prototype of the option. 12 to 15 were written for the option itself, before it was scored: after the six
    drives, pieces of road that are not scored, and with the results of the prototype on the scored drives in mind.
    """
    t, r, o, m = (x[k]["rows"] for k in ("town", "road", "own", "minute"))
    at = lambda way, d, n, k="wrong": t[f"{way}|{d}"][n][k]
    failed = {d: [at(ALWAYS, d, AS_IS), at(ALWAYS, d, AS_IS, "ms")] for d in (3.0, 5.0)}
    middle = {d: at(ALWAYS, d, AS_IS) for d in (1.0, 2.0)}
    lost = {d: at(LOST, d, AS_IS, "ms") for d in WAYS[LOST]}
    other = {f"{w}, {d:g} s": at(w, d, OTHER) for w in LATE for d in WAYS[w]}
    price = {d: at(BEHIND, d, OTHER) for d in WAYS[BEHIND]}
    read, behind, back = {f"{w}, {d:g} s": at(w, d, OPTION) for w in LATE for d in WAYS[w]}, *({d: at(w, d, OPTION) for d in WAYS[w]} for w in (BEHIND, BACK))
    extra = {w: at(w, 0.0, OPTION, "ms") - at(w, 0.0, AS_IS, "ms") for w in (USUAL, *ORDINARY)}
    alone = {k: q[OPTION]["ms"] - q[STAMPS]["ms"] for k, q in r.items() if not k.startswith(BACK)}
    unseen = {d: r[f"{BACK}|{d}"][OPTION]["ms"] / (1e3 * d) for d in ROAD_DELAYS}
    long = {k: q[OPTION]["wrong"] for k, q in m.items()}
    age = {d: at(ALWAYS if d else USUAL, d, LIMIT, "rmse") for d in (0.0, 1.0, 2.0)}
    cost = at(USUAL, 0.0, OTHER, "ms") - at(USUAL, 0.0, AS_IS, "ms")
    road_ = {f"{n}, {d:g} s": r[f"{ALWAYS}|{d}"][n]["ms"] / (1e3 * d) for d in ROAD_DELAYS for n in (OLSON, "RemoteClock", AS_IS)}
    fused = {n: {d: at(ALWAYS if d else USUAL, d, n, "fused") - at(USUAL, 0.0, "own car alone", "fused") for d in (0.0, *WAYS[ALWAYS])} for n in (AS_IS, OTHER)}
    camera = {n: {d: o[f"{ALWAYS}|{d}"][n]["ms"] for d in CAMERA_DELAYS if d >= 1} for n in ("not told", "told")}
    return {
        "1 as it is, always 3 s late or more: wrong in at least 95 % of the scenes, by at least 90 % of the delay": (all(w >= 0.95 and ms >= 900 * d for d, (w, ms) in failed.items()), failed),
        "2 as it is, always 1 or 2 s late: wrong in 10 to 35 % of the scenes": (all(0.10 <= v <= 0.35 for v in middle.values()), middle),
        "3 as it is, a lost connection does not harm the clock: at most 10 ms, up to 5 s": (max(lost.values()) <= 10, lost),
        "4 other settings: wrong in at most 5 % of the scenes, for every delay and all four ways": (max(other.values()) <= 0.05, other),
        "5 their price: a clock that is 1 s or more behind is not found in at least half of the scenes": (min(price.values()) >= 0.5, price),
        "6 both readings: wrong in at most 10 % if the message is late, in at most 20 % if the clock is behind": (max(read.values()) <= 0.10 and max(behind.values()) <= 0.20, [read, behind]),
        "7 even with the true clock: twice the position error after 1 s, more than a lane (3.5 m) after 2 s": (age[1.0] >= 2 * age[0.0] and age[2.0] > 3.5, age),
        "8 the own car sees the object too: as it is, messages 3 s late make it at least 1 m worse; with other settings at most 2 cm, at any delay": (fused[AS_IS][3.0] >= 1 and max(fused[OTHER].values()) <= 0.02, fused),
        "9 nothing happens: the other settings cost at most 5 ms": (cost <= 5, cost),
        "10 no objects, always slow: every method on arrival times is wrong by at least 90 % of the delay": (min(road_.values()) >= 0.9, road_),
        "11 own camera, 1 s late or more: wrong by more than 300 ms if not told, below 5 ms if told": (min(camera["not told"].values()) > 300 and max(camera["told"].values()) < 5, camera),
        "12 the option: wrong in at most 5 % if the message is late, in at most 10 % if the clock is behind, in at most 20 % if it goes back": (max(read.values()) <= 0.05 and max(behind.values()) <= 0.10 and max(back.values()) <= 0.20, [read, behind, back]),
        "13 its price in ordinary cases: at most 10 ms": (max(extra.values()) <= 10, extra),
        "14 the option without objects: within 1 ms of the trusted stamps, however late; a clock that goes back is not noticed": (max(map(abs, alone.values())) <= 1 and min(unseen.values()) >= 0.9, [alone, unseen]),
        "15 the option in the long run (simulated minute): wrong in at most 5 % of the scenes, early and late": (max(long.values()) <= 0.05, long),
    }


def main(what="town", every=1):
    began, file = time.time(), RESULTS / "long_delay.json"
    known = json.loads(file.read_text()) if file.exists() else {}
    if what == "rules":
        known["rules"] = {k: [bool(ok), n] for k, (ok, n) in rules(known).items()}
        for k, (ok, n) in known["rules"].items():
            print("passed" if ok else "FAILED", "|", k, "|", json.dumps(n)[:400])
        file.write_text(json.dumps(known, indent=1))
        return
    with ProcessPoolExecutor(H.WORKERS) as ex:
        if what == "road":
            recs = R.pairs(split(R.drives())[0])
            done = list(ex.map(road, [(i, [(*recs[k][:2], k) for k in (i, (i + 1) % len(recs), (i + 2) % len(recs))]) for i in range(0, len(recs), int(every))]))
        elif what == "minute":
            done = list(ex.map(minute, range(0, 24, int(every))))
        else:
            some = H.scenes("dev") if what == "own" else drives()[what in ("town", "why")]
            done = list(ex.map({"own": own, "settings": settings, "belief": belief, "why": why}.get(what, town), some[:: int(every)], chunksize=1))
    if what == "why":
        x = {d: np.array([r[d] for r in done]) for d in done[0]}
        out = {f"{d:g} s": {n: dict(scenes=int(k.sum()), moving=float(v[k, 1].mean())) for n, k in (("wrong", v[:, 0] > 0), ("right", v[:, 0] == 0))} for d, v in x.items()}
        print(json.dumps(out, indent=1))
    else:
        out = summary(done)
        show(out)
    print(f"\n{time.time() - began:.0f} s")
    if what != "choose":
        known = json.loads(file.read_text()) if file.exists() else {}  # another part may have finished in between
        file.write_text(json.dumps({**known, what: out, "code": {**known.get("code", {}), what: H.fingerprint()}}, indent=1))


if __name__ == "__main__":
    main(*sys.argv[1:])
