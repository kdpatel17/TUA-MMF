"""Fuse the objects of all sources into one map.

The hub corrects the time of each message, but it does not know which objects are the same vehicle.
:class:`ObjectMap` finds this out and keeps one filter for each vehicle.
"""
from __future__ import annotations

import bisect
import math

import numpy as np
from scipy.optimize import linear_sum_assignment

from tuahub import Aligned, ObjectFuser

GATE = 13.8  # squared distance in standard deviations. 99.9 % of the correct pairs are below it


class MappedObject:
    """One vehicle on the map, with its filter and its recent path."""

    def __init__(self, number: int, slots: int, accel_std: float, history_s: float):
        """Make a track without data."""
        self.number, self.fuser, self.hits = number, ObjectFuser(slots, accel_std=accel_std, history_s=history_s), 0
        self.time, self.x, self.P = -math.inf, np.zeros(4), np.eye(4)  # newest state
        self.sources: dict[str, float] = {}  # source -> time of its last object
        self._t: list[float] = []
        self._path: list[np.ndarray] = []

    def add(self, a: Aligned, i: int) -> bool:
        """Fuse object ``i`` of a corrected message. The result is False if the object is too old."""
        if not self.fuser.add(a, i):
            return False
        self.hits += 1
        self.sources[a.message.source] = a.time
        if a.time > self.time:
            self.time = a.time
            self._t.append(a.time)
            self._path.append(np.zeros(4))
        self.x, self.P = self.fuser.predict(self.time)
        self._path[-1] = self.x
        if self._t[0] < self.time - 8:
            k = bisect.bisect(self._t, self.time - 4)
            del self._t[:k], self._path[:k]
        return True

    def at(self, t: float) -> tuple[np.ndarray, np.ndarray]:
        """Give position and covariance at a time in the past or in the near future."""
        x = self.x
        if t < self.time:  # an old message: compare it with the place where the vehicle was
            x = self._path[max(bisect.bisect(self._t, t) - 1, 0)]
            d = t - self._t[max(bisect.bisect(self._t, t) - 1, 0)]
        else:
            d = t - self.time
        d = min(max(d, -1.0), 1.0)
        P = self.P
        return x[:2] + d * x[2:], P[:2, :2] + d * (P[:2, 2:] + P[2:, :2]) + d * d * P[2:, 2:] + (0.5 * d * d * 2.0) ** 2 * np.eye(2)


class ObjectMap:
    """The map with all vehicles. Give it each answer of the hub."""

    def __init__(self, slots: int = 4, accel_std: float = 2.0, history_s: float = 3.0, keep_s: float = 1.5, confirm: int = 4, std: float = 0.5):
        """Set the filter values, the time that a vehicle stays without new data, and the hits that make a track valid."""
        self.slots, self.accel_std, self.history_s, self.keep_s, self.confirm, self.std = slots, accel_std, history_s, keep_s, confirm, std
        self.tracks: list[MappedObject] = []
        self.newest, self.made, self._merged = -math.inf, 0, -math.inf

    def add(self, a: Aligned | None) -> list[int]:
        """Fuse all objects of a corrected message. The result is the track number of each object."""
        if a is None or a.xy is None or not len(a.xy):
            return []
        self.newest = max(self.newest, a.time)
        self._remove()
        pairs, out = self._pair(a), []
        for i in range(len(a.xy)):
            track = pairs.get(i)
            if track is None:
                if a.time < self.newest - 0.5:  # an old message must not make a new track
                    out.append(0)
                    continue
                self.made += 1
                track = MappedObject(self.made, self.slots, self.accel_std, self.history_s)
                self.tracks.append(track)
            out.append(track.number if track.add(a, i) else 0)
        if self.newest > self._merged + 0.5:
            self._merge()
        return out

    def now(self, t: float) -> list[dict]:
        """Give all valid tracks at the time ``t``, with position, speed and standard deviation."""
        out = []
        for k in self.tracks:
            if k.hits >= self.confirm and t - k.time < self.keep_s + 0.5:
                x, P = k.fuser.predict(max(t, k.time))
                out.append(dict(number=k.number, xy=x[:2], velocity=x[2:], std=float(math.sqrt(max(P[0, 0] + P[1, 1], 0.0) / 2)), sources=sorted(s for s, seen in k.sources.items() if seen > t - 3)))
        return out

    def _pair(self, a: Aligned) -> dict[int, MappedObject]:
        """Find the track of each object. Each track gets a maximum of one object."""
        if not self.tracks:
            return {}
        z = np.asarray(a.xy, float)
        std = np.full(len(z), self.std) if a.message.std is None else np.asarray(a.message.std, float)
        v = np.zeros_like(z) if a.velocity is None else np.nan_to_num(a.velocity)
        places = [k.at(a.time) for k in self.tracks]
        p, P = np.array([q[0] for q in places]), np.array([q[1] for q in places])
        S = P[None] + (std**2)[:, None, None, None] * np.eye(2) + (0 if a.cov is None else np.asarray(a.cov)[:, None])
        S = S + (a.std**2 * np.einsum("ij,ik->ijk", v, v))[:, None] if a.cov is None else S
        e = z[:, None] - p[None]
        cost = np.einsum("nki,nki->nk", e, np.linalg.solve(S, e[..., None])[..., 0])
        cost[np.hypot(e[..., 0], e[..., 1]) > 6.0] = 1e6
        rows, cols = linear_sum_assignment(np.minimum(cost, 1e3))
        return {int(i): self.tracks[j] for i, j in zip(rows, cols) if cost[i, j] < GATE}

    def _remove(self) -> None:
        """Remove tracks without new data."""
        self.tracks = [k for k in self.tracks if self.newest - k.time < (self.keep_s if k.hits >= self.confirm else 0.6)]

    def _merge(self) -> None:
        """Remove the newer one of two tracks that follow the same vehicle."""
        self._merged, keep = self.newest, []
        for k in sorted(self.tracks, key=lambda k: -k.hits):
            x, _ = k.at(self.newest)
            if not any(np.hypot(*(x - y)) < 1.2 and np.hypot(*(k.x[2:] - q.x[2:])) < 3.0 for q, y in keep):
                keep.append((k, x))
        self.tracks = sorted((k for k, _ in keep), key=lambda k: k.number)
