"""Clock step detection from the rhythm of the stamps: an odometer for time.

A sensor that fires at a regular rate carries a second clock, its own rhythm. Three times
belong to every message::

    grid     c[k] = c[k-1] + m * T          m = 1 + messages lost, T = period
    stamp    s[k] = c[k] + jitter           a clock step moves the whole grid by J
    arrival  a[k] = c[k] + D + delay        optional; the delay is mostly one-sided

Each event leaves a different signature:

========================= ================ ================
what happened             stamp interval   arrival interval
========================= ================ ================
clock step by J           off by J         regular
message(s) lost           off by m * T     off by m * T
sensor fires at new phase off by J         off by J
message late              regular          off, then back
transport slower for good regular          off by J
stamp jitter / spike      off, then back   regular
========================= ================ ================

Without arrival times the first three rows can look the same. With them, two events at once can
still imitate a single one: "slower transport" looks like "messages lost and a clock step back".
The monitor does not guess: it reports how probable a clock step is, given how irregular this
sensor has been so far, and :class:`tuahub.AlignmentTracker` lets the motion of the car decide.

The sequence is blind to a *constant* offset, as an odometer is blind to where it started.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, replace

import numpy as np

_LOG2PI = math.log(2 * math.pi)
_REFINE = math.log(1e-3)  # prior that the true period is half of the learned one
_FLOOR = 2e-4**2  # timing noise below 0.2 ms is of no interest here
_WANDER = 0.72  # part of the transport jitter that is slow and therefore stays; fitted against satellite time (dev split)


def _cauchy(x: float, scale: float) -> float:
    return scale / math.pi / (x * x + scale * scale)


@dataclass(frozen=True)
class StampReport:
    """Verdict on one message, given ``lag`` messages after it."""

    index: int
    stamp: float  # as received
    time: float  # stamp without its own jitter, still on the sensor's (possibly wrong) clock
    jitter_std: float  # timing error left in ``time`` that is this message's own
    steps: tuple[tuple[float, float], ...] = ()  # (probability, size) of a clock step just before this message
    missing: float = 0.0  # expected number of periods without a message just before this one: lost or left out
    late: float = 0.0  # transport delay beyond the usual one; 0 without arrival times


@dataclass
class _Hypothesis:
    """One consistent story about the recent messages."""

    lw: float  # log weight
    c: float  # grid time of the newest message
    T: float  # period
    p00: float  # covariance of (c, T)
    p01: float
    p11: float
    D: float = 0.0  # usual arrival minus grid time
    pD: float = 1.0
    slow: float = 0.0  # part of D by which the transport is slower at present than it usually is
    div: int = 1  # the period turned out to be this many times shorter than first learned
    past: tuple = ()  # (step, time, missing, late, kind) of the messages not yet released


class StampMonitor:
    """Follows the rhythm of one sensor and explains every irregular message.

    A small set of weighted hypotheses is kept (multiple-hypothesis filter). For every
    message each hypothesis branches into *regular*, *spike* (only this stamp is off), *step*
    (the clock moved), *shift* (the sensor fires at a new phase, its stamps are right) and *slower*
    (the transport delay changed for good), for each plausible number of lost messages. A few
    messages later spikes have separated from the rest by themselves, because after a spike the
    old grid fits again.

    ``arrival_stamped``: set it when the stamp is the time of receipt. The jitter is then
    transport noise, and ``time`` is taken from the grid. That removes the fast part. A delay that
    changes slowly moves the whole grid, which the sequence cannot show; ``wander_std`` accounts
    for it. Otherwise small irregularities are assumed to be real (the sensor did fire late) and
    the stamp is kept.
    """

    def __init__(self, period_s: float | None = None, jitter_std: float = 0.002, arrival_std: float = 0.01,
                 arrival_stamped: bool = False, step_rate_hz: float = 1 / 600, spike_prob: float = 0.01,
                 loss_prob: float = 0.03, lag: int = 4, memory: int = 40, keep: int = 12, learn: int = 16):
        self.arrival_stamped = bool(arrival_stamped)
        self.step_rate_hz, self.spike_prob, self.loss_prob = step_rate_hz, spike_prob, loss_prob
        self.lag, self.keep, self._learn_n = int(lag), int(keep), int(learn)
        self._fade = 1.0 / (1.0 - 1.0 / memory)  # fading memory: old messages count less and less
        self._j2, self._a2, self._n = jitter_std**2, arrival_std**2, 0
        self._prior2 = self._j2
        self._period = period_s
        self._ticks: dict[int, float] = {}
        self._start: list = []
        self._hyps: list[_Hypothesis] = []
        self._queue: deque = deque()  # (index, stamp) not yet released
        self._index, self._count, self._odd, self._shifts = 0, None, 0.0, 0.5
        self._received = -math.inf  # arrival of the previous message

    # ---- read-out ------------------------------------------------------------
    @property
    def ready(self) -> bool:
        return bool(self._hyps)

    @property
    def period_s(self) -> float:
        return self._hyps[0].T if self._hyps else float("nan")

    @property
    def jitter_std(self) -> float:
        """Std of the stamps around the regular grid. Without a rhythm: how much they scatter against the arrivals."""
        return math.sqrt(self._j2)

    @property
    def wander_std(self) -> float:
        """Slow delay changes left in ``time``. Neighbouring messages share this error."""
        return _WANDER * self.jitter_std if self.arrival_stamped else 0.0

    @property
    def regular(self) -> bool:
        """False when the stream has no usable rhythm. The monitor is then passive: stamps pass unchanged."""
        return self.ready and self.jitter_std < 0.15 * self.period_s and self._odd < 0.6

    @property
    def open_step_prob(self) -> float:
        """Probability that the clock stepped at one of the messages not yet reported."""
        return sum(math.exp(h.lw) for h in self._hyps if any(p[0] != 0 for p in h.past))

    def newest(self) -> tuple[float, float, float]:
        """Time of the newest message, how much the stories differ on it (std), and its own jitter std.

        The time is on the clock as it was before the steps not reported yet. A message right
        after a clock step therefore needs no verdict: spike or step, the old grid is the same.
        """
        w = [math.exp(h.lw) for h in self._hyps]
        x = [h.past[-1][1] - sum(p[0] for p in h.past) for h in self._hyps]
        mean = sum(a * b for a, b in zip(w, x))
        own = sum(a * h.p00 for a, h in zip(w, self._hyps)) if self.arrival_stamped else self._j2
        return mean, math.sqrt(sum(a * (b - mean) ** 2 for a, b in zip(w, x))), math.sqrt(own)

    def delay(self) -> tuple[float, float]:
        """Usual transport delay minus clock offset, and its std. Both nan without arrival times.

        The sequence cannot separate the two, but whoever knows one of them knows the other. Transport
        that gets slower for a while or for good does not change the result. Like :meth:`newest`, it is
        on the clock as it was before the steps not reported yet.
        """
        if not math.isfinite(self._received):
            return math.nan, math.nan
        w = [math.exp(h.lw) for h in self._hyps]
        x = [h.D - h.slow + sum(p[0] for p in h.past) for h in self._hyps]
        mean = sum(a * b for a, b in zip(w, x))
        return mean, math.sqrt(sum(a * ((b - mean) ** 2 + h.pD) for a, b, h in zip(w, x, self._hyps)))

    # ---- one message ---------------------------------------------------------
    def push(self, stamp: float, arrival: float | None = None, count: int | None = None) -> list[StampReport]:
        """Add one message. Returns the reports that became final, normally the one for ``lag`` messages ago.

        ``arrival`` is the host time of receipt. ``count`` is a *trigger* counter: it advances by one per
        period, also when the sensor leaves a period out (frame, scan or epoch number). A number that only
        counts the messages sent does not qualify for a sensor that skips periods.
        """
        self._queue.append((self._index, stamp))
        self._index += 1
        jump = None if count is None or self._count is None else count - self._count
        self._count = count
        if not self._hyps:
            return self._learn(stamp, arrival)
        if not self._plain(stamp, arrival, jump):
            self._branch(stamp, arrival, jump)
        self._received = -math.inf if arrival is None else arrival
        out = []
        while len(self._queue) > self.lag:
            out.append(self._release())
        if not self.regular:  # nothing fits any more: rate changed or rhythm lost
            out += self.flush()
            self._hyps, self._start, self._period, self._odd = [], [], None, 0.0
        return out

    def flush(self) -> list[StampReport]:
        """Reports for everything still held back, at the end of a recording."""
        return [self._release() for _ in range(len(self._queue))] if self._hyps else []

    def run(self, stamps, arrivals=None) -> list[StampReport]:
        """Whole recording at once; one report per message."""
        arrivals = [None] * len(stamps) if arrivals is None else arrivals
        out = [r for s, a in zip(stamps, arrivals) for r in self.push(float(s), None if a is None else float(a))]
        out += self.flush()
        out += [StampReport(i, s, s, self.jitter_std) for i, s in self._queue]  # never got going
        return out

    # ---- internals -----------------------------------------------------------
    def _learn(self, stamp, arrival) -> list[StampReport]:
        """Find the period from the first messages: the longest one of which all intervals are multiples."""
        self._start.append((stamp, arrival))
        s = np.array([x[0] for x in self._start])
        if self._period is None:
            if len(s) < self._learn_n:
                return []
            if self._index % 4:  # looking for a rhythm is costlier than following it
                self._start.pop(0)
                return [self._raw()]
            if arrival is not None:  # all that can be said about the stamps if there is none
                back = np.array([x[1] - x[0] for x in self._start])
                self._j2 = max(float(1.4826 * np.median(np.abs(back - np.median(back)))) ** 2, self._prior2)
            d = np.diff(s)
            d = d[d > 1e-4]
            if len(d) < self._learn_n // 2:
                self._start.pop(0)
                return [self._raw()]
            T, fit = max((self._explain(d, np.median(d) / k) for k in (1, 2, 4)), key=lambda x: x[1][0])
            if fit[1] < 0.8:  # no rhythm (yet): stay passive
                self._start.pop(0)
                return [self._raw()]
            m = np.r_[0, np.cumsum(np.maximum(1, np.round(np.diff(s) / T)))]
            A = np.c_[np.ones(len(s)), m - m[-1]]
            (c, T), *_ = np.linalg.lstsq(A, s - s[-1], rcond=None)
            e = s - s[-1] - A @ [c, T]
            self._j2 = max(float(1.4826 * np.median(np.abs(e - np.median(e)))) ** 2, _FLOOR)
            P = self._j2 * np.linalg.inv(A.T @ A)
            for k in np.diff(m):
                self._ticks[int(k)] = self._ticks.get(int(k), 0.0) + 1.0
            h = _Hypothesis(0.0, float(s[-1] + c), float(T), float(P[0, 0]), float(P[0, 1]), float(P[1, 1]))
        else:
            h = _Hypothesis(0.0, stamp, self._period, self._j2, 0.0, (1e-3 * self._period) ** 2)
        if arrival is not None:
            back = np.array([x[1] - x[0] for x in self._start])
            h.D, h.pD = float(np.median(back)) + (stamp - h.c), self._a2 / len(back)
            if len(back) > 4:
                self._a2 = max(float(1.4826 * np.median(np.abs(back - np.median(back)))) ** 2, _FLOOR)
        self._hyps, self._n = [h], len(s)
        h.past = tuple((0.0, x[0], 0, 0.0, 0) for x in self._start)
        self._start = []
        out = []
        while len(self._queue) > self.lag:
            out.append(self._release())
        return out

    @staticmethod
    def _explain(d: np.ndarray, T: float) -> tuple[float, tuple[float, float]]:
        """How well are the intervals ``d`` explained as multiples of about ``T``? Log-likelihood and share of good ones."""
        for _ in range(3):
            m = np.maximum(1, np.round(d / T))
            T = np.median(d / m)
        e = np.abs(d - m * T)
        sd = max(1.4826 * np.median(e), 1e-3)
        n = {k: np.mean(m == k) for k in np.unique(m)}
        p = np.exp(-0.5 * (e / sd) ** 2) / sd / math.sqrt(2 * math.pi)
        l = np.log([n[k] for k in m]) + np.log(0.95 * p + 0.05 * _cauchy(e, 0.05))
        return float(T), (float(l.sum()), float(np.mean(e < max(0.003, 0.1 * T))))

    def _raw(self) -> StampReport:
        i, s = self._queue.popleft()
        return StampReport(i, s, s, self.jitter_std)

    def _tick_prior(self, m: int, div: int, jump: int | None) -> float:
        """How usual is it that ``m`` periods pass between two messages of this sensor?

        A counter that advanced by ``jump`` rules out lost messages. What stays possible is that
        the sensor itself leaves out periods, as cameras on a 50 ms trigger with 12 frames/s do.
        """
        seen = self._ticks.get(m / (div * (jump or 1)), 0.0)
        if jump is not None:
            base = 1e-4 if m >= jump else 1e-6
        else:
            base = 10 * (1 - self.loss_prob) if m == 1 else 10 * self.loss_prob / (m * (m - 1)) if m > 1 else 0.005
        return math.log((base + seen) / (10 + sum(self._ticks.values())))

    def _late_density(self, e: float, queue: float, var: float, scale: float) -> float:
        """On time (Gaussian), late (exponential tail) or anything else.

        ``queue`` is how late the previous message was received by the same measure. Messages are
        handled in the order of receipt, so this one can only be later. Without that, a jam that
        is released in a burst would count as many independent delays and look like a clock step.
        """
        e -= max(queue, 0.0)
        p = 0.9 * math.exp(-0.5 * e * e / var) / math.sqrt(2 * math.pi * var)
        if e > 0:
            p += 0.099 * math.exp(-e / (5 * scale)) / (5 * scale)
        return math.log(p + 0.001 * _cauchy(e, 0.1))

    def _plain(self, s, a, jump) -> bool:
        """Shortcut for the usual case: one story so far, and this message fits it within three sigma.

        A late arrival alone contradicts nothing, two in a row may mean that the transport got slower.
        One that is too early says that fewer periods have passed than the stamp claims.
        """
        h = self._hyps[0]
        m = max(1, round((s - h.c) / h.T))
        usual = self._ticks.get(m / (jump or 1), 0.0) > 0.05 * sum(self._ticks.values())
        if len(self._hyps) > 1 or h.div > 1 or not (usual or (m == 1 and jump is None)):
            return False
        c, p00 = h.c + m * h.T, (h.p00 + 2 * m * h.p01 + m * m * h.p11) * self._fade
        r, S, pD = s - c, p00 + self._j2, h.pD * self._fade
        late = 0.0 if a is None else a - c - h.D
        far = 3 * math.sqrt(p00 + pD + self._a2)
        if r * r > 9 * S or late < -far or (late > far and h.past and h.past[-1][3] > far):
            return False
        self._hyps = [self._extend(0.0, 0, late, s, h, m, 1, h.T, c, p00, h.p01, h.p11, r, S, pD)]
        self._adapt(s, a, jump)
        return True

    def _branch(self, s, a, jump) -> None:
        sd_a, sd_j = math.sqrt(self._a2), math.sqrt(self._j2)
        shift = self._shifts / (50 + self._n)  # learned: how often this sensor changes its phase
        new = []  # (log weight, kind, parent, grid prediction ...); only the survivors become hypotheses
        for h in self._hyps:
            off = (s - h.c) / h.T
            k = round(off)
            ticks = {(k - 1, 1), (k, 1), (k + 1, 1), (1, 1)}
            if a is not None:
                k = round((a - h.D - h.c) / h.T)
                ticks |= {(k - 1, 1), (k, 1), (k + 1, 1)}
            if jump is not None:
                ticks |= {(int(jump * q), 1) for q in self._ticks}
            k = round(2 * off)
            if k > 0 and k % 2 and abs(off - round(off)) * h.T > 4 * sd_j and h.div <= 2:
                ticks.add((k, 2))  # or is the true period half of the learned one?
            for m, d in ticks:
                if m < 1 and (m == 0 or m < -5 or not any(p[2] for p in h.past) or (jump or -1) > 0):
                    continue  # a message can only come out of order if one was missing
                lw, T, p01, p11 = h.lw, h.T / d, h.p01 / d, h.p11 / (d * d)
                lw += _REFINE if d > 1 else self._tick_prior(m, h.div, jump)
                c = h.c + m * T
                p00 = (h.p00 + 2 * m * p01 + m * m * p11) * self._fade
                r, S = s - c, p00 + self._j2
                pD, early, late, on_time, moved = h.pD * self._fade, 0.0, 0.0, 0.0, 0.0
                if a is not None:
                    early, late, wait = a - s - h.D, a - c - h.D, a - self._received  # sensor fired at the stamp / on the grid
                    on_time = self._late_density(late, late - wait, p00 + pD + self._a2, sd_a)
                    moved = self._late_density(early, early - wait, pD + S, sd_a)
                grid = (h, m, d, T, c, p00, p01, p11, r, S, pD)
                fits = lw - 0.5 * (_LOG2PI + math.log(S) + r * r / S)
                new.append((fits + on_time, 0, late, grid))
                if a is not None and m >= 1 and d == 1:  # transport can get slower and recover, but hardly faster than usual
                    rate = self.step_rate_hz * (1.0 if h.slow + late > -3 * sd_a else 1e-3)
                    new.append((fits + math.log(rate * m * T * _cauchy(late, 0.1)), 4, late, grid))
                if m >= 1:
                    odd = self.spike_prob * _cauchy(r, 0.05)
                    if self.arrival_stamped:  # transport delay has long tails
                        odd += 0.05 * math.exp(-abs(r) / (5 * sd_j)) / (5 * sd_j)
                    new.append((lw + on_time + math.log(odd), 1, late, grid))
                    if d == 1:
                        new.append((lw + on_time + math.log(self.step_rate_hz * m * T * _cauchy(r, 0.1)), 2, late, grid))
                        new.append((lw + moved + math.log(shift * _cauchy(r, 0.05 * T)), 3, early, grid))
        new.sort(key=lambda x: -x[0])
        kept: list[_Hypothesis] = []
        for lw, kind, late, grid in new:
            if lw < new[0][0] - 14 or len(kept) >= self.keep:
                break
            h = self._extend(lw, kind, late, s, *grid)
            for k in kept:  # same story, grid and delay: one hypothesis is enough
                if k.div == h.div and abs(k.c - h.c) < sd_j and abs(k.D - h.D) < 3 * sd_a and all(
                        abs(p[0] - q[0]) < 1e-3 and p[2] == q[2] for p, q in zip(k.past, h.past)):
                    k.lw += math.log1p(math.exp(h.lw - k.lw))
                    break
            else:
                kept.append(h)
        top = max(h.lw for h in kept)
        tot = top + math.log(sum(math.exp(h.lw - top) for h in kept))
        for h in kept:
            h.lw -= tot
        kept.sort(key=lambda x: -x.lw)
        self._hyps = kept
        d = kept[0].div
        if d > 1 and all(h.div == d for h in kept):  # settled: count in units of the shorter period from now on
            self._ticks = {m * d: v for m, v in self._ticks.items()}
            for h in kept:
                h.div = 1
        self._adapt(s, a, jump)

    def _extend(self, lw, kind, late, s, h, m, d, T, c, p00, p01, p11, r, S, pD) -> _Hypothesis:
        """The hypothesis ``h`` after one more message: regular (0), spike (1), step (2), shift (3) or slower transport (4)."""
        if m < 1:  # an old message that came late: nothing to learn from it
            return replace(h, lw=lw, past=h.past + ((0.0, s, 0, late, 0),))
        g = pD / (pD + self._a2 * max(1.0, late * late / (9 * self._a2)))  # a very late message says little about D
        D, pD, div, lost = h.D + g * late, (1 - g) * pD, h.div * d, m - 1
        slow = h.slow
        if kind == 4:
            D, pD, slow = h.D + late, self._a2, max(0.0, h.slow + late)
        p01, p11 = (p01 + m * p11) * self._fade, p11 * self._fade
        if kind in (0, 4):
            g0, g1 = p00 / S, p01 / S
            x = c + g0 * r
            return _Hypothesis(lw, x, T + g1 * r, p00 * (1 - g0), p01 * (1 - g0), p11 - g1 * p01, D - g0 * r, pD, slow, div,
                               h.past + ((0.0, x if self.arrival_stamped else s, lost, late, kind),))
        if kind == 1:
            return _Hypothesis(lw, c, T, p00, p01, p11, D, pD, slow, div, h.past + ((0.0, c, lost, late, 1),))
        step = r if kind == 2 else 0.0
        return _Hypothesis(lw, s, T, p00 + self._j2, p01, p11, D - step, pD, slow, div, h.past + ((step, s, lost, late, kind),))

    def _adapt(self, s, a, jump) -> None:
        """Learn noise levels, loss rate and phase changes from the best explanation."""
        h = self._hyps[0]
        self._n += 1
        _, _, lost, late, kind = h.past[-1]
        m = (lost + 1) / (h.div * (jump or 1))
        if m == int(m) and m >= 1:
            self._ticks[int(m)] = self._ticks.get(int(m), 0.0) + 1.0
        if sum(self._ticks.values()) > 500:
            self._ticks = {k: 0.5 * v for k, v in self._ticks.items() if v > 0.1}
        if len(h.past) > 2 and h.past[-3][4] == 3:  # counted once two later messages agree
            self._shifts += 1.0
        r, S = s - h.c, max(self._j2 - h.p00, 0.1 * self._j2)  # residual after the update
        self._odd += (float(kind in (1, 2, 3)) - self._odd) / 20
        rate = 1 / min(self._n, 50)
        if kind in (0, 4):  # follow the median, which late messages cannot inflate
            self._j2 = max(self._j2 * math.exp(2 * rate if r * r > 0.455 * S else -2 * rate), _FLOOR)
        if a is not None and kind != 4:
            self._a2 = max(self._a2 * math.exp(2 * rate if late * late > 0.455 * self._a2 else -2 * rate), _FLOOR)

    def _release(self) -> StampReport:
        i, s = self._queue.popleft()
        w = [math.exp(h.lw) for h in self._hyps]
        old = [h.past[0] for h in self._hyps]
        for h in self._hyps:
            h.past = h.past[1:]
        sizes: list[list[float]] = []  # probability and size of each distinct step
        for p, q in zip(w, old):
            for g in sizes:
                if abs(g[1] - q[0]) < 3 * self.jitter_std + 1e-4 and (g[1] == 0) == (q[0] == 0):
                    g[0] += p
                    break
            else:
                sizes.append([p, q[0]])
        best = max(range(len(w)), key=w.__getitem__)
        # capture time on the clock as the best story has it; if the stories differ, say so in the std
        x = [q[1] - q[0] + old[best][0] for q in old]
        time = sum(p * v for p, v in zip(w, x))
        own = self._hyps[best].p00 if self.arrival_stamped else self._j2
        own += sum(p * (v - time) ** 2 for p, v in zip(w, x))
        return StampReport(i, s, time, math.sqrt(own), tuple((p, x) for p, x in sizes if x != 0 and p > 1e-5),
                           sum(p * q[2] for p, q in zip(w, old)), old[best][3])
