"""Clock step detection from arrival times, for senders whose messages follow no rhythm.

:class:`tuahub.StampMonitor` explains a message by the regular rate of its sensor. A V2X station sends when its
objects have moved, so its rate changes all the time and that monitor stays passive. This one never looks at the
interval between messages. It only uses, for every message ::

    d = stamp - arrival = clock offset - transport delay

which does not depend on when the message was sent. The delay is one-sided, and that makes two directions unequal:

=================== ==================== =======================================================
what happened       d                    how sure can one be
=================== ==================== =======================================================
clock jumps ahead   rises                quickly: no message can beat the smallest delay
clock jumps back    falls for good       not at all: a network that became slower looks the same
network slower      falls for good       (see above)
one late message    falls once           sure as soon as the next message is normal
=================== ==================== =======================================================

So a rise is reported as a clock step, a lasting fall as a clock step with a small probability. The motion of the
vehicle, inside :class:`tuahub.AlignmentTracker`, has the last word. The class has the same interface as
``StampMonitor`` and takes its place: ``AlignmentTracker(model, stamps=ArrivalMonitor())``.
"""
from __future__ import annotations

import math
from collections import deque

import numpy as np

from ..onboard import StampReport
from ..onboard._kernels import njit

BIN = 0.002  # seconds; resolution of the learned delay distribution
LOW, HIGH = -2.5, 1.5  # seconds; range of d relative to its reference point
SIZES = np.round(np.arange(-0.6, 0.6001, 0.005) / BIN) * BIN  # clock steps that are considered
SIZES = SIZES[np.abs(SIZES) > 0.012]
SIZE_PRIOR = 0.005 * 0.1 / math.pi / (SIZES**2 + 0.1**2)


@njit(cache=True)
def _density(x, h, tail):
    """Log density of ``d``: smoothed past values, a long tail towards late messages, next to nothing towards early ones."""
    n = int(round((HIGH - LOW) / BIN))
    p = np.zeros(n)
    reach = int(5 * h / BIN) + 1
    for q in x:
        k = int((q - LOW) / BIN)
        for i in range(max(k - reach, 0), min(k + reach + 1, n)):
            p[i] += math.exp(-0.5 * ((LOW + i * BIN - q) / h) ** 2)
    for i in range(n):
        g = LOW + i * BIN
        late = math.exp(g / tail) / tail if g < 0 else 0.0
        p[i] = math.log(0.92 * p[i] / (len(x) * h * math.sqrt(2 * math.pi)) + 0.0799 * late + 1e-4 / (HIGH - LOW))
    return p


@njit(cache=True)
def _posterior(logp, d, ok, gap, sizes, log_prior):
    """Probability of every (first affected message, size of the change) against "nothing happened"."""
    n, m, top = len(d), len(sizes), 0.0
    lw = np.zeros((n, m))
    for j in range(m):
        gain = 0.0
        for i in range(n - 1, -1, -1):  # evidence of all messages from the first affected one on
            if ok[i]:
                a = min(max(int((d[i] - sizes[j] - LOW) / BIN), 0), len(logp) - 1)
                b = min(max(int((d[i] - LOW) / BIN), 0), len(logp) - 1)
                gain += logp[a] - logp[b]
            lw[i, j] = gain + math.log(min(gap[i], 5.0)) + log_prior[j]
            top = max(top, lw[i, j])
    w = np.exp(lw - top)
    return w / (w.sum() + math.exp(-top))


class ArrivalMonitor:
    """Bayesian change detection on ``stamp - arrival``, for any sending rate.

    The distribution of ``d`` is learned from the last ``memory`` messages. For the ``lag`` newest messages, every
    pair (first affected message, size of the change) is weighed against "nothing happened". ``step_rate_hz`` and
    ``slower_rate_hz`` say how often a clock steps and how often a network changes its delay for good.
    """

    def __init__(self, memory: int = 80, lag: int = 6, step_rate_hz: float = 1 / 600, slower_rate_hz: float = 1 / 200,
                 jitter_std: float = 0.002, learn: int = 15, burst_s: float = 0.02, drift: float = 1e-4):
        self.memory, self.lag, self.learn, self.burst_s = int(memory), int(lag), int(learn), float(burst_s)
        self.step_rate_hz, self.slower_rate_hz, self.jitter_std = float(step_rate_hz), float(slower_rate_hz), float(jitter_std)
        self._known: deque[float] = deque(maxlen=self.memory)  # d of settled messages
        self._open: deque[tuple] = deque()  # (index, stamp, d, seconds since the previous message, informative)
        self._index, self._received, self._stamp = 0, None, None
        self.drift, self._best = float(drift), -math.inf  # largest d so far: the message that travelled fastest
        self._logp, self._zero = None, 0.0
        self._change = np.zeros((0, len(SIZES)))  # posterior of (first affected open message, size)
        self.changes: list[tuple[float, float, float]] = []  # (stamp, size, probability that it was the clock)

    # ---- the part of the StampMonitor interface that AlignmentTracker uses -------------------------------------
    @property
    def ready(self) -> bool:
        return self._logp is not None and bool(self._open)

    @property
    def wander_std(self) -> float:
        return 0.0

    @property
    def open_step_prob(self) -> float:
        return float((self._change * self._is_clock()).sum())

    def newest(self) -> tuple[float, float, float]:
        """Time of the newest message on the clock as it was before the open steps, the doubt about it, its jitter."""
        w = self._change.sum(0) * self._is_clock()
        mean = float(w @ SIZES)
        return self._open[-1][1] - mean, math.sqrt(max(float(w @ SIZES**2) - mean**2, 0.0)), self.jitter_std

    def delay(self) -> tuple[float, float]:
        """Smallest arrival minus stamp, and its std. With the smallest transport delay known,
        ``AlignmentTracker(delay=(mean, std))``, this is a direct witness of the clock offset.

        If the last messages all stay below the best one so far, either the clock went back or the network became
        slower. The witness cannot tell and says so in its std."""
        if len(self._known) < self.learn:
            return math.nan, math.nan
        top = np.sort(self._known)[-3:]
        p = self.step_rate_hz / (self.step_rate_hz + self.slower_rate_hz)
        return -self._best + p * self._slow, float(np.hypot(max(top[-1] - top[0], 0.003), math.sqrt(p * (1 - p)) * self._slow))

    @property
    def _slow(self) -> float:
        """How far the last messages stay behind the fastest one so far."""
        return max(0.0, self._best - max(self._known)) if self._known else 0.0

    def push(self, stamp: float, arrival: float | None = None, count: int | None = None) -> list[StampReport]:
        """Add one message in the order of receipt. Returns the reports that became final."""
        if arrival is None:
            raise ValueError("ArrivalMonitor needs the time of receipt of every message")
        gap = 1.0 if self._received is None else max(arrival - self._received, 1e-3)
        # a jam that is released: messages of different age arrive together, their delays are one event and not several
        burst = self._received is not None and gap < self.burst_s and abs(stamp - self._stamp) > 2 * self.burst_s
        self._open.append((self._index, stamp, stamp - arrival, gap, not burst))
        self._index, self._received, self._stamp = self._index + 1, arrival, stamp
        if self._logp is None:
            _, s, d, _, ok = self._open.popleft()
            self._settle(d, ok, gap)
            if len(self._known) >= self.learn:
                self._fit()
            return [StampReport(self._index - 1, s, s, self.jitter_std)]
        self._weigh()
        return [self._release()] if len(self._open) > self.lag else []

    def _settle(self, d: float, informative: bool, gap: float) -> None:
        self._best = max(self._best - self.drift * gap, d)
        if informative or not self._known:
            self._known.append(d)

    def _is_clock(self) -> np.ndarray:
        """Probability that a change of each size is the clock and not the network."""
        # a network gets faster only as far as it was slower before
        faster = np.where(SIZES <= self._slow + 0.02, self.slower_rate_hz, 0.02 * self.step_rate_hz)
        return self.step_rate_hz / (self.step_rate_hz + np.where(SIZES < 0, self.slower_rate_hz, faster))

    def _fit(self) -> None:
        """Learn how ``stamp - arrival`` is distributed when nothing happens."""
        d = np.array(self._known)
        self._zero = float(np.median(d))
        x = np.clip(d - self._zero, LOW + 0.1, HIGH - 0.1)
        o = np.sort(x)
        spread = float(o[(3 * len(o)) // 4] - o[len(o) // 4])
        self._logp = _density(x, max(0.004, 0.5 * spread * len(x) ** -0.2), max(4 * spread, 0.05))

    def _weigh(self) -> None:
        _, _, d, gap, ok = (np.array(q) for q in zip(*self._open))
        rate = self.step_rate_hz / self._is_clock()  # clock or network
        self._change = _posterior(self._logp, d - self._zero, ok, gap, SIZES, np.log(rate * SIZE_PRIOR))

    def _release(self) -> StampReport:
        i, s, d, gap, ok = self._open.popleft()
        first, self._change = self._change, self._change[1:]
        steps, by_message = (), first.sum(1)
        if by_message.sum() > 0.5 and by_message.argmax() == 0:  # it changed here, as far as one can tell
            w = first.sum(0)
            total, clock = float(w.sum()), self._is_clock()
            mean = float(w @ SIZES / total)
            sd = math.sqrt(max(float(w @ SIZES**2 / total) - mean**2, 0.0))
            p = float(w @ clock)
            steps = tuple((p * q, mean + z * sd) for q, z in ((2 / 3, 0.0), (1 / 6, math.sqrt(3)), (1 / 6, -math.sqrt(3))))
            self.changes.append((s, mean, p / total))
            self._known = deque((x + mean for x in self._known), maxlen=self.memory)
            if mean > 0 and p > 0.5 * total:
                self._best += mean
        self._settle(d, ok, gap)
        self._fit()
        self._weigh() if steps else None
        return StampReport(i, s, s, self.jitter_std, steps)
