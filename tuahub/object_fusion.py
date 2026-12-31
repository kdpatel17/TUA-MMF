"""Object fusion: a Kalman filter for measurements that arrive late and with uncertain clocks.

:class:`DelayedFuser` does the arithmetic for a fixed number of sources, :class:`ObjectFuser` feeds it with the answers of
the hub, from senders that come and go.
"""
from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field

import numpy as np

from .messages import Aligned
from .onboard._kernels import cv_predict, cv_update

NOTHING = 1e12 * np.eye(2)  # m², a measurement that says nothing
MOST = 7  # DelayedFuser was wrong from 8 sources on (docs/07_hub.md, section 6). It is corrected, but more than 7 were never tested here


@dataclass(order=True)
class _Event:
    t: float
    seq: int
    z: np.ndarray = field(compare=False)
    R: np.ndarray = field(compare=False)
    source: int = field(compare=False)
    offset_var: float = field(compare=False)
    jitter_var: float = field(compare=False)
    frame_v: np.ndarray = field(compare=False)
    after: tuple | None = field(compare=False, default=None)  # state after this event


class DelayedFuser:
    """Constant-velocity tracker for one object, fed by sources with uncertain clocks.

    State ``[px, py, vx, vy]`` plus one *shared* clock error per source.

    * **Late data.** A measurement older than the newest one is inserted at its capture
      time and the filter is replayed from there, so the result equals processing
      everything in order. Nothing waits for slow sources.
    * **Shared clock error.** All messages from one source carry the same residual
      offset error, so it does not average out. It is a *consider* state (Schmidt-Kalman):
      its correlation with the object is tracked, but object measurements never change
      it. Treating it as fresh noise per message makes the tracker overconfident.
    * **Own clock error.** Jitter is new for every message and does average out, so it is
      measurement noise, stretched along the direction in which the object moves.
    """

    def __init__(self, sources: int, accel_std: float = 2.0, history_s: float = 2.0,
                 speed_std: float = 15.0, clock_tau_s: float = 30.0, consider: bool = True):
        self.n = 4 + sources
        self.accel_var, self.history_s = accel_std**2, history_s
        self.speed_var, self.tau, self.consider = speed_std**2, clock_tau_s, consider
        self._events: list[_Event] = []
        self._base: tuple | None = None  # state before the oldest kept event
        self._seq = 0
        self.dropped = 0

    def add(self, stamp: float, z, R, source: int = 0, offset: float = 0.0, offset_std: float = 0.0,
            velocity: bool = False, frame_velocity=(0.0, 0.0), jitter_std: float = 0.0) -> bool:
        """Fuse a position (and optionally velocity) measurement, given in a fixed world frame.

        ``offset``, ``offset_std`` (shared error) and ``jitter_std`` (own error) come from
        :meth:`tuahub.AlignmentTracker.now` (remote stamp minus true time). ``frame_velocity``
        is how fast the sensor carrier moves at the object, ``v_ego + yaw_rate x r``. It matters
        because a wrong stamp also picks the wrong ego pose, so the position error is the clock
        error times the velocity *relative to the car*: a parked vehicle is misplaced too.
        Returns False if the data is older than the history.
        """
        t = stamp - offset
        if self._base is not None and t < self._base[0]:
            self.dropped += 1
            return False
        z, R = np.array(z, float), np.array(R, float)
        if len(z) != (4 if velocity else 2):
            raise ValueError("z must be [px, py], or [px, py, vx, vy] with velocity=True")
        self._seq += 1
        e = _Event(t, self._seq, z, R, source, float(offset_std) ** 2, float(jitter_std) ** 2, np.array(frame_velocity, float))
        i = bisect.bisect(self._events, e)
        self._events.insert(i, e)
        self._replay(i)
        self._trim()
        return True

    def predict(self, t: float) -> tuple[np.ndarray, np.ndarray]:
        """Object state and covariance at any time, normally now."""
        _, x, P = self._propagate(self._events[-1].after, t)
        return x[:4].copy(), P[:4, :4].copy()

    @property
    def ready(self) -> bool:
        return bool(self._events)

    # ---- internals -------------------------------------------------------------
    def _propagate(self, state, t):
        t0, x, P = state
        return state if t == t0 else (t, *cv_predict(x, P, t - t0, self.accel_var, self.tau))

    def _apply(self, state, e: _Event):
        if state is not None:
            _, x, P = self._propagate(state, e.t)
            return e.t, *cv_update(x, P, e.z, e.R, e.frame_v, e.offset_var, e.jitter_var, 4 + e.source, self.consider)
        w, u, k, j = e.offset_var, e.frame_v, len(e.z), 4 + e.source
        x, P = np.zeros(self.n), np.zeros((self.n, self.n))
        x[:k] = e.z
        P[2, 2] = P[3, 3] = self.speed_var
        P[:k, :k] = e.R
        P[:2, :2] += (w + e.jitter_var) * (np.outer(u, u) + self.speed_var * np.eye(2))
        if self.consider:
            P[j, j] = w
            P[:2, j] = P[j, :2] = -w * u
        return e.t, x, P

    def _replay(self, i: int) -> None:
        state = self._events[i - 1].after if i else self._base
        for e in self._events[i:]:
            state = e.after = self._apply(state, e)

    def _trim(self) -> None:
        cut = self._events[-1].t - self.history_s
        k = bisect.bisect_left([e.t for e in self._events], cut)
        if k > 0:
            self._base = self._events[k - 1].after
            del self._events[:k]


class ObjectFuser:
    """:class:`DelayedFuser` for any number of senders, fed with the answers of the hub.

    The fuser keeps one shared clock error per source, and their number is fixed. On the road it is not. Here a source gets
    a slot with its first message. If all are taken, it gets the one that has been silent for longest. The correlation that
    the old source has left there must not pass to the new one; a message without content and with a perfect clock clears it.

    ``std``: metres, for messages that do not say how accurate they are. ``history_s``: how old a message may be to be used.
    """

    def __init__(self, slots: int = 6, accel_std: float = 2.0, history_s: float = 3.0, std: float = 0.5):
        if not 1 <= slots <= MOST:
            raise ValueError(f"slots must be 1 to {MOST}, not {slots}")
        self.fuser, self.std = DelayedFuser(slots, accel_std=accel_std, history_s=history_s), std
        self._free = list(range(slots))
        self._slot: dict[str, int] = {}
        self._heard: dict[str, float] = {}

    def add(self, a: Aligned, i: int = 0, std: float | None = None) -> bool:
        """Object ``i`` of an aligned message. ``std`` in metres replaces the one of the message. False: too old to be used."""
        m, z = a.message, a.xy[i]
        if std is None:
            std = self.std if m.std is None else float(m.std[i])
        R = std**2 * np.eye(2)
        clock, C = a.std, np.zeros((2, 2)) if a.cov is None else a.cov[i]
        if a.cov is not None and a.velocity is not None:  # the doubt about the time is part of ``cov`` already
            clock, v = 0.0, math.hypot(*a.velocity[i])
            if v > 1.0:  # what all messages of this sender share goes along the movement, as a clock error would
                u = a.velocity[i] / v
                n = np.array([-u[1], u[0]])
                clock, C = math.sqrt(u @ C @ u) / v, (n @ C @ n) * np.outer(n, n)
        slot = self._slot_for(m.source, m.stamp, z, a.offset)
        self._heard[m.source] = a.time
        return self.fuser.add(m.stamp, z, R + C, slot, a.offset, clock, jitter_std=a.jitter_std,
                              frame_velocity=(0.0, 0.0) if a.carrier is None else a.carrier[i])

    def predict(self, t: float) -> tuple[np.ndarray, np.ndarray]:
        """Position, velocity and their covariance at any time, normally now."""
        return self.fuser.predict(t)

    @property
    def ready(self) -> bool:
        return self.fuser.ready

    def _slot_for(self, name, stamp, z, offset) -> int:
        if name not in self._slot:
            if self._free:
                self._slot[name] = self._free.pop()
            else:
                old = min(self._slot, key=self._heard.__getitem__)
                self._slot[name] = self._slot.pop(old)
                del self._heard[old]
                self.fuser.add(stamp, z, NOTHING, self._slot[name], offset, 0.0)
        return self._slot[name]
