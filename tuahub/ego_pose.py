"""Pose of the own car: position, yaw and their rates at any recent time."""
from __future__ import annotations

import bisect
import math

import numpy as np


class EgoPoseHistory:
    """Position and yaw of the car, and how fast it moves, at any recent time."""

    def __init__(self, history_s: float = 5.0, reach_s: float = 0.2):
        self.history, self.reach = history_s, reach_s
        self._t: list[float] = []
        self._p: list[tuple[float, float, float]] = []

    def push(self, t: float, xy, yaw: float) -> None:
        if self._t and t <= self._t[-1]:
            return
        if self._p:
            yaw = self._p[-1][2] + math.remainder(yaw - self._p[-1][2], 2 * math.pi)
        self._t.append(float(t))
        self._p.append((float(xy[0]), float(xy[1]), float(yaw)))
        if self._t[0] < t - 2 * self.history:
            k = bisect.bisect(self._t, t - self.history)
            del self._t[:k], self._p[:k]

    def at(self, t: float):
        """(x, y, yaw) and their rates, or None if no pose is close enough."""
        if len(self._t) < 2 or not self._t[0] - self.reach < t < self._t[-1] + self.reach:
            return None
        k = min(max(bisect.bisect(self._t, t), 1), len(self._t) - 1)
        a, b, dt = self._p[k - 1], self._p[k], self._t[k] - self._t[k - 1]
        rate = [(q - p) / dt for p, q in zip(a, b)]
        return [p + r * (t - self._t[k - 1]) for p, r in zip(a, rate)], rate

    def world(self, xy, velocity, t: float):
        """Objects seen from the car at time ``t``: position and velocity in the world, and how fast the car would carry each point."""
        at = self.at(t)
        if at is None:
            return None
        (x, y, yaw), (vx, vy, turn) = at
        R = np.array([[math.cos(yaw), math.sin(yaw)], [-math.sin(yaw), math.cos(yaw)]])  # for row vectors
        arm = np.asarray(xy, float).reshape(-1, 2) @ R
        return arm + (x, y), None if velocity is None else np.asarray(velocity, float).reshape(-1, 2) @ R, np.c_[vx - turn * arm[:, 1], vy + turn * arm[:, 0]]
