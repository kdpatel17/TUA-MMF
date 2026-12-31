"""Clock offset of a remote sender from arrival times, checked against its motion if there is a reference."""
from __future__ import annotations

import math
from collections import deque

from ..onboard import Alignment, AlignmentTracker, PairModel
from .arrival_monitor import ArrivalMonitor

FALL = 0.03  # seconds; smaller falls are ordinary variation of the delay


def _log_normal(x: float, var: float) -> float:
    return -0.5 * (math.log(2 * math.pi * var) + x * x / var)


def causal_offset(offset: float, std: float, stamp: float, arrival: float, least_delay=(0.05, 0.02),
                  typical_delay: float = 0.1, refuted: float = 3.0) -> tuple[float, float]:
    """Offset and std of one message, given that it was captured before it arrived.

    ``offset`` is stamp minus true time, so ``offset = stamp - arrival + transport delay``. The delay is positive and
    longer ones are less likely (exponential, mean ``typical_delay``). For a well known offset this changes next to
    nothing. For a vague one the second part matters: cutting off the impossible side alone would push the estimate far
    to the other side. If the bound lies more than ``refuted`` standard deviations above the estimate, the estimate
    itself is wrong (the clock has jumped ahead, or nothing was known yet). What is left then is the arrival time and
    the smallest delay, ``least_delay`` as (mean, std).
    """
    bound = stamp - arrival
    if std <= 0.0:
        return (offset, std) if offset >= bound else (bound + least_delay[0], least_delay[1])
    if bound - offset > refuted * std:
        return bound + least_delay[0], least_delay[1]
    a = (bound - offset + std * std / typical_delay) / std  # normal times exponential is a shifted normal
    if a < -5.0:
        return offset - std * std / typical_delay, std
    if a > 5.0:  # so vague that only the delay counts
        return bound + std / a, std / a
    r = math.exp(-0.5 * a * a) / math.sqrt(2 * math.pi) / (0.5 * math.erfc(a / math.sqrt(2.0)))
    return bound + std * (r - a), std * math.sqrt(max(1.0 + a * r - r * r, 1e-6))


class RemoteClock:
    """Offset of a remote clock (stamp minus true time) for messages that come at any rate, late and out of order.

    Each witness has a blind spot, so four explanations are compared for every message:

    ============================== =========================== ==========================================
    explanation                    offset                      when it wins
    ============================== =========================== ==========================================
    the clock is right             0                           nothing contradicts it
    wrong by a constant or ahead   fastest message + delay     arrival times contradict a right clock
    the clock went back            the same, minus the fall    messages stay slow, and the motion agrees
    the delay is not the usual one what the motion says        the motion contradicts all of the above
    ============================== =========================== ==========================================

    "Fastest message" is the bound of Olson (IROS 2010): no message arrives before it was captured. ``least_delay``
    is the smallest delay from capture to arrival, as (mean, std) in seconds. **It has to be roughly known**; an error
    of it goes straight into the offset. ``right`` is the prior probability that the source keeps good time. The motion
    enters through :class:`tuahub.AlignmentTracker`; without a ``model`` the class works on arrival times alone.
    """

    def __init__(self, model: PairModel | None = None, least_delay=(0.05, 0.02), right: float = 0.5, back: float = 0.25,
                 unusual: float = 0.02, right_std: float = 0.003, wrong_std: float = 0.2, recent: int = 15,
                 motion_fails: float = 0.1, drift: float = 1e-4):
        self.monitor = ArrivalMonitor()
        self.motion = AlignmentTracker(model, stamps=self.monitor) if model is not None else None
        self.least_delay, self.right, self.back, self.unusual = least_delay, right, back, unusual
        self.right_std, self.wrong_std, self.motion_fails, self.drift = right_std, wrong_std, motion_fails, drift
        self._best, self._last = -math.inf, None
        self._recent: deque[float] = deque(maxlen=recent)
        self._usual = 0.0  # how far the best of the last messages usually stays behind the best of all
        self._n = 0
        self.weights: dict[str, float] = {}  # probability of each explanation, for the newest message

    def push_reference(self, t: float, x: float) -> None:
        """The shared motion as the own car measures it, for example the radar speed of the sender."""
        if self.motion is not None:
            self.motion.push_reference(t, x)

    def push_remote(self, stamp: float, y: float, arrival: float) -> None:
        """One message in the order of receipt. ``y`` is the same motion as the sender reports it, or nan."""
        if self.motion is not None:
            self.motion.push_remote(stamp, y, arrival)
        else:
            self.monitor.push(stamp, arrival)
        d = stamp - arrival
        if self._last is not None:
            self._best -= self.drift * max(arrival - self._last[1], 0.0)
        self._best, self._last = max(self._best, d), (stamp, arrival)
        self._recent.append(d)
        self._n += 1
        behind = self._best - max(self._recent)
        if behind < self._usual + FALL:  # a running median. A fall must not become the usual state, or it would be forgotten
            self._usual += (0.02 if behind > self._usual else -0.02) / min(self._n, 100)

    @property
    def fallen(self) -> float:
        """Seconds by which the last messages are slower than usual: the network, or the clock went back."""
        return max(0.0, self._best - max(self._recent) - self._usual) if len(self._recent) == self._recent.maxlen else 0.0

    def now(self) -> Alignment | None:
        """Offset, its shared std and the own jitter of the newest message."""
        if self._last is None:
            return None
        stamp, arrival = self._last
        m = self.motion.now() if self.motion is not None else None
        delay, sd = self.least_delay
        ahead, var, wide = self._best + delay, sd * sd, self.wrong_std**2
        fall = self.fallen
        back = self.back if fall > FALL else 0.0
        jumped = any(p > 0.5 for _, _, p in self.monitor.changes)
        right = 0.02 if jumped else self.right

        def seen(x, v):  # how well the motion agrees with offset x
            if m is None:
                return 0.0
            return math.log((1 - self.motion_fails) * math.exp(_log_normal(x - m.offset, v + m.std**2)) + self.motion_fails)

        def joined(x, v):  # motion and arrival times together, if they agree
            if m is None or (x - m.offset) ** 2 > 9 * (v + m.std**2):
                return x, v
            k = v / (v + m.std**2)
            return x + k * (m.offset - x), (1 - k) * v

        right_var = self.right_std**2
        cases = {"right": (math.log(right * (1 - back)) + _log_normal(ahead, var + right_var) + seen(0.0, right_var), 0.0, right_var),
                 "ahead": (math.log((1 - right) * (1 - back)) + _log_normal(ahead, var + wide) + seen(ahead, var), *joined(ahead, var))}
        if back:
            cases["back"] = (math.log(back) + _log_normal(ahead, var + wide) + seen(ahead - fall, var), *joined(ahead - fall, var))
        if m is not None:
            cases["unusual"] = (math.log(self.unusual) + _log_normal(m.offset, m.std**2 + wide), m.offset, m.std**2)
        top = max(c[0] for c in cases.values())
        w = {k: math.exp(c[0] - top) for k, c in cases.items()}
        total = sum(w.values())
        self.weights = {k: x / total for k, x in w.items()}
        mean = sum(self.weights[k] * c[1] for k, c in cases.items())
        std = math.sqrt(sum(self.weights[k] * (c[2] + (c[1] - mean) ** 2) for k, c in cases.items()))
        mean, std = causal_offset(mean, std, stamp, arrival, self.least_delay)
        return Alignment(stamp, mean, std, 1.0, 0.0, self._n, jitter_std=self.monitor.jitter_std, step_prob=self.weights.get("back", 0.0))
