"""Clock offset and position error of a remote sender from objects that both vehicles see.

Arrival times alone cannot tell a clock that went back from a network that became slower. An object that both
vehicles see can. If the remote clock is wrong by ``theta``, its object is reported where it was at another time::

    reported - own = -velocity * theta + position error of the sender

A wrong position shifts all objects alike, parked ones too. A wrong clock shifts each object by its own velocity.
A slower network shifts none. So the three can be told apart, *if the shared objects move differently*. If they all
move alike, clock and position stay mixed up, and the reported uncertainty says so.

Known before: a shared position error tracked over messages (CoMET, 2026, with trusted stamps), a time shift per
message from common objects (FreeAlign, 2024), a constant offset from common targets (Li et al., 2020). What is
added is one filter for clock, smallest delay and position together, with the change of each as an open question.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from ._kernels import enforce_causality, fit_tracks, match_objects, update_from_arrival, update_from_objects

CLOCK, NETWORK, POSE = 0, 1, 2
_THETA, _LEAST, _X, _Y, _TURN = range(5)


class EgoObjectTracks:
    """What the own sensors know about every object: position from the detections close to a moment, velocity from more of them.

    Both come from the same detections, so their errors belong together. That matters: a clock error is read off as
    position difference per velocity, and linked errors of the two would look like a clock error in every message.
    """

    def __init__(self, detection_std: float = 0.25, near_s: float = 0.3, far_s: float = 0.9, history_s: float = 3.0, bend: float = 0.05,
                 parked: float = 3.0):
        self.var, self.near, self.far, self.history, self.bend, self.parked = detection_std**2, near_s, far_s, history_s, bend, parked
        self._t, self._id, self._xy = np.zeros(0), np.zeros(0, np.int64), np.zeros((0, 2))

    def push(self, t: float, ids, xy) -> None:
        """Detections of one scan, captured at ``t`` on the own clock. ``ids`` are the numbers of the own tracks.

        Scans may come late: a slow sensor must not spoil a fast one. What is older than the history is left out.
        """
        ids, xy = np.asarray(ids, np.int64), np.asarray(xy, float).reshape(-1, 2)
        if not len(self._t) or t >= self._t[-1]:
            k = np.searchsorted(self._t, t - self.history)
            self._t = np.concatenate([self._t[k:], np.full(len(ids), float(t))])
            self._id = np.concatenate([self._id[k:], ids])
            self._xy = np.concatenate([self._xy[k:], xy])
        elif t > self._t[-1] - self.history:
            k = np.searchsorted(self._t, t, side="right")
            self._t = np.insert(self._t, k, np.full(len(ids), float(t)))
            self._id = np.insert(self._id, k, ids)
            self._xy = np.insert(self._xy, k, xy, axis=0)

    def at(self, t: float):
        """Number, position and velocity of the objects seen around time ``t``, and per axis: variance of both, and their covariance."""
        ids, q = fit_tracks(self._t, self._id, self._xy, t, self.near, self.far, self.var, self.bend, self.parked)
        return ids, q[:, :2], q[:, 2:4], q[:, 4], q[:, 5], q[:, 6]


@dataclass
class SharedObjectEstimate:
    """What is known about the sender of the newest message."""

    offset: float  # seconds, stamp minus true time
    std: float
    least_delay: float  # seconds from capture to arrival, for the fastest messages
    pose: np.ndarray  # metres, error of the sender's position
    pose_std: float
    heading: float  # rad
    jitter_std: float
    shared: int  # objects used from this message


class SharedObjectClock:
    """Clock error, smallest delay and position error of one remote source, from arrival times and shared objects.

    Every explanation of the past is one Gaussian over ``[clock, smallest delay, x, y, heading]``. With each message it
    may continue, or its clock, its network or its position may have changed. Only the likely ones are kept.

    ``least_delay`` is a first belief about the smallest delay (mean, std); the shared objects correct it. ``right`` is
    the prior probability that the source keeps good time. ``rates`` are changes per second of clock, network and
    position. ``wrong_pair`` is how often an own track near a reported object is another object. Such a pair stays wrong for
    a while, so it is remembered per explanation: one object off its place is a wrong pair, all of them are a position error.
    ``use_arrivals`` / ``use_objects`` / ``use_clock`` switch parts off, for comparison.
    """

    def __init__(self, tracks: EgoObjectTracks | None = None, least_delay=(0.05, 0.05), right: float = 0.5, object_std: float = 0.3,
                 pose_std=(0.7, 0.012), pose_walk=(0.1, 0.001), rates=(1 / 100, 1 / 100, 1 / 100), wrong_std: float = 0.2,
                 right_std: float = 0.003, jump_m: float = 2.0, jitter_std: float = 0.003, gate_m: float = 3.0, noise_scale: float = 1.3, wrong_pair: float = 0.05,
                 keep: int = 3, burst_s: float = 0.02, odd: float = 0.05,
                 use_arrivals: bool = True, use_objects: bool = True, use_clock: bool = True):
        self.tracks = tracks
        self.object_var, self.jitter, self.gate, self.scale = object_std**2, jitter_std, gate_m, noise_scale
        self.wrong_pair, self.wrong, self.column = wrong_pair, np.zeros((2 if use_clock else 1, 0)), {}
        self.keep, self.burst, self.odd, self.origin = keep, burst_s, odd, np.zeros(2)
        self.use_arrivals, self.use_objects, self.use_clock = use_arrivals, use_objects and tracks is not None, use_clock
        self.rates = np.array(rates, float) * [use_clock, use_clock and use_arrivals, self.use_objects]
        # after a change: which entries start again, from which value and how vague
        self.fresh = (((_THETA,), 0.0, wrong_std), ((_LEAST,), least_delay[0], wrong_std), ((_X, _Y), 0.0, jump_m))
        self.walk = np.diag([0.0005**2 if use_clock else 0.0, 0.001**2, pose_walk[0]**2, pose_walk[0]**2, pose_walk[1]**2])
        start = np.diag([right_std**2 if use_clock else 0.0, least_delay[1]**2, pose_std[0]**2, pose_std[0]**2, pose_std[1]**2])
        self.x = np.tile([0.0, least_delay[0], 0.0, 0.0, 0.0], (2 if use_clock else 1, 1))
        self.P = np.tile(start, (len(self.x), 1, 1))
        self.logw = np.zeros(1)
        if use_clock:
            self.P[1, _THETA, _THETA] = wrong_std**2
            self.logw = np.log([max(right, 1e-9), max(1 - right, 1e-9)])
        self.when = np.full((len(self.x), 3), -np.inf)  # last change of clock, network, position in each explanation
        self.kind = np.arange(len(self.x)) + 3  # what the last change was; 3 and 4: none since the start
        self._last, self._mean_delay, self._n, self.shared = None, 0.05, 0, 0

    # ---- one message -------------------------------------------------------------------------------------------------
    def push(self, stamp: float, arrival: float, xy=(), origin=None, velocity=None, std=None) -> SharedObjectEstimate:
        """One message in the order of receipt.

        ``xy``: reported objects in the world frame, the sender itself may be one of them. ``origin``: where the sender
        believes to be. Optional per object: the reported ``velocity`` (helps to find the pairs) and ``std`` in metres.
        """
        dt = 0.0 if self._last is None else max(arrival - self._last, 0.0)
        in_burst = self._last is not None and arrival - self._last < self.burst
        self._last, self._n = arrival, self._n + 1
        if origin is not None:
            self.origin = np.asarray(origin, float)
        self.P = self.P + self.walk * dt
        self._branch(arrival, dt)
        if self.use_arrivals:
            self._update_from_arrival(stamp - arrival, in_burst)
        self.shared = 0
        if self.use_objects and len(xy):
            z = np.asarray(xy, float).reshape(-1, 2)
            self._update_from_objects(stamp, z, self.object_var if std is None else np.asarray(std, float) ** 2, velocity)
        self._prune()
        return self.now()

    def _branch(self, arrival, dt):
        """Every likely explanation may also have changed since the last message."""
        p = self.rates * min(max(dt, 1e-3), 5.0)
        logw = self._known()[2]
        likely = np.flatnonzero(logw > logw.max() - 7.0)
        parts = [(self.x, self.P, self.logw + math.log1p(-p.sum()), self.when, self.kind, self.wrong)]
        for e in range(3):
            if p[e] > 0:
                when = self.when[likely].copy()
                when[:, e] = arrival
                x, P = self.x[likely], self.P[likely]
                entries, value, std = self.fresh[e]  # a new error has nothing to do with the old one, they do not add up
                for i in entries:
                    P[:, i] = P[:, :, i] = 0.0
                    x[:, i], P[:, i, i] = value, std**2
                parts.append((x, P, self.logw[likely] + math.log(p[e]), when, np.full(len(likely), e), self.wrong[likely]))
        self.x, self.P, self.logw, self.when, self.kind, self.wrong = (np.concatenate(c) for c in zip(*parts))

    def _update_from_arrival(self, d, in_burst):
        update_from_arrival(self.x, self.P, self.logw, d, self._mean_delay, self.jitter**2, in_burst, self.odd)
        if not in_burst:
            i = int(np.argmax(self._known()[2]))
            extra = min(max(self.x[i, _THETA] - self.x[i, _LEAST] - d, 0.0), 0.5)
            self._mean_delay += (extra - self._mean_delay) / min(self._n + 5, 60)
            self._mean_delay = min(max(self._mean_delay, 0.005), 0.3)

    def _columns(self, ids):
        """Where the memory of wrong pairs keeps these own tracks."""
        if len(self.column) > 150:
            keep = [i for i in self.column if i in set(ids.tolist())]
            self.wrong, self.column = self.wrong[:, [self.column[i] for i in keep]], {i: k for k, i in enumerate(keep)}
        new = [i for i in ids.tolist() if i not in self.column]
        if new:
            self.column.update({i: len(self.column) + k for k, i in enumerate(new)})
            self.wrong = np.c_[self.wrong, np.full((len(self.wrong), len(new)), self.wrong_pair)]
        return np.array([self.column[i] for i in ids.tolist()], np.int64)

    def _update_from_objects(self, stamp, z, zvar, velocity):
        """Shared objects: where the sender saw them against where the own tracks were at that time."""
        w, x, _ = self._answer()
        theta, shift, turn = float(w @ x[:, _THETA]), w @ x[:, [_X, _Y]], float(w @ x[:, _TURN])
        ids, own = fit_tracks(self.tracks._t, self.tracks._id, self.tracks._xy, stamp - theta, self.tracks.near, self.tracks.far,
                            self.tracks.var, self.tracks.bend, self.tracks.parked)
        i, j = match_objects(z, np.zeros((0, 2)) if velocity is None else np.asarray(velocity, float).reshape(-1, 2), shift, turn, self.origin, own, self.gate)
        self.shared = len(i)
        if not len(i):
            return
        own, d = own[j], z[i] - self.origin
        v = own[:, 2:4]
        r = self.scale * (np.broadcast_to(zvar, len(z))[i] + own[:, 4] + self.jitter**2 * (v**2).sum(1))
        y = z[i] - own[:, :2] - v * theta  # = -velocity * clock error + position error + heading error * arm
        column = self._columns(ids[j])
        update_from_objects(self.x, self.P, self.logw, self.wrong, column, y, v, np.c_[-d[:, 1], d[:, 0]], r, own[:, 5], own[:, 6], theta, math.pi * self.gate**2)

    def _prune(self):
        logw = self._known()[2]
        order = np.argsort(-logw)
        count, kept = np.zeros(5, int), []
        for i in order:
            if logw[i] < logw[order[0]] - 12.0:
                break
            if count[self.kind[i]] < self.keep:
                count[self.kind[i]] += 1
                kept.append(i)
        self.logw = self.logw - self.logw[order[0]]
        for name in ("x", "P", "logw", "when", "kind", "wrong"):
            setattr(self, name, getattr(self, name)[kept])

    # ---- answers -----------------------------------------------------------------------------------------------------
    def _known(self):
        """States, covariances and log weights, given that no message arrives before it was measured."""
        return enforce_causality(self.x, self.P, self.logw)

    def _answer(self):
        x, P, logw = self._known()
        w = np.exp(logw - logw.max())
        return w / w.sum(), x, P

    @property
    def weights(self) -> np.ndarray:
        return self._answer()[0]

    def now(self) -> SharedObjectEstimate:
        w, each, P = self._answer()
        x = w @ each
        var = w @ (np.diagonal(P, axis1=1, axis2=2) + (each - x) ** 2)
        return SharedObjectEstimate(float(x[_THETA]), math.sqrt(max(var[_THETA], 0.0)), float(x[_LEAST]), x[[_X, _Y]], math.sqrt(0.5 * (var[_X] + var[_Y])),
                         float(x[_TURN]), self.jitter, self.shared)

    def change_probabilities(self, since: float) -> dict[str, float]:
        """Probability that the clock, the network or the position of the sender has changed after ``since`` (own clock)."""
        w = self.weights
        return {n: float(w @ (self.when[:, e] >= since)) for n, e in (("clock", CLOCK), ("network", NETWORK), ("position", POSE))}

    def correct_position(self, xy, velocity):
        """Corrected position of an object that only the sender sees, and the covariance of the correction.

        Clock and position error are estimated together, and what is wrong in one is often made up for by the other.
        So the covariance is that of the *place* of an object with this velocity, at the time ``stamp - now().offset``.
        """
        w, each, P = self._answer()
        G = np.zeros((2, 5))
        G[:, _THETA] = -np.asarray(velocity, float)
        G[0, _X] = G[1, _Y] = 1.0
        d = np.asarray(xy, float) - self.origin
        G[:, _TURN] = -d[1], d[0]
        x = w @ each
        d = (each - x) @ G.T
        C = G @ np.einsum("k,kab->ab", w, P) @ G.T + (w[:, None] * d).T @ d
        return np.asarray(xy, float) - G[:, 1:] @ x[1:], C

    def correct_positions(self, xy, velocity, own_var: float = 0.0):
        """Like :meth:`correct_position` for many objects. ``own_var`` (s²): doubt about the time of the own tracks, which this clock is measured against."""
        w, each, P = self._answer()
        x = w @ each
        d = each - x
        S = np.einsum("k,kab->ab", w, P) + (w[:, None] * d).T @ d
        S[0, 0] += own_var
        xy = np.asarray(xy, float).reshape(-1, 2)
        G = np.zeros((len(xy), 2, 5))
        if velocity is not None:
            G[:, :, 0] = -np.asarray(velocity, float)
        G[:, 0, 2] = G[:, 1, 3] = 1.0
        arm = xy - self.origin
        G[:, 0, 4], G[:, 1, 4] = -arm[:, 1], arm[:, 0]
        return xy - G[:, :, 1:] @ x[1:], G @ S @ G.transpose(0, 2, 1)
