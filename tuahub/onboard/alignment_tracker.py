"""Clock offset of an own sensor, online: steady tracking that switches only on evidence of a real clock step."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from math import inf

import numpy as np

from . import _kernels as kernel
from .offset_filter import OffsetEstimate, OffsetFilter, PairModel, _blocks
from .signal_buffer import integral
from .stamp_monitor import StampMonitor, StampReport

MARGIN = 0.003  # seconds by which a message may seem to arrive before its capture (coarse clocks)


@dataclass(frozen=True)
class Alignment(OffsetEstimate):
    """Offset of one message, with its error split by how it behaves in fusion.

    ``std`` is the error *shared* by all messages of this sensor: it does not average out.
    ``jitter_std`` is this message's own error: it does. Pass both to :class:`tuahub.DelayedFuser`.
    """

    alarm: bool = False  # True on the sample where a step was accepted from the motion alone
    coherent: bool = True  # False while the two streams disagree at every offset (frozen or foreign data)
    jitter_std: float = 0.0
    step_prob: float = 0.0  # probability of a clock step that is not settled yet
    step_std: float = 0.0  # the part of ``std`` that is due to it


class AlignmentTracker:
    """The class to use online: offset, honest uncertainty, step alarm and coherence flag.

    Two copies of :class:`OffsetFilter` see every sample. ``steady`` assumes the offset
    does not jump, which makes it precise. ``free`` lets it jump, which makes it agile but
    noisier. For each sample the ratio of their predictive densities ``L = p_free / p_steady``
    has expectation 1 if the steady model is right, whatever happened before. Therefore ::

        R <- (1 + R) * L ** temper          (Shiryaev-Roberts form of an e-detector)

    exceeds ``1/alpha`` on average no more often than once per ``1/alpha`` samples (Shin et
    al. 2024). When it does, ``steady`` takes over the state of ``free`` and carries on, so
    detection never blocks tracking. Before that point ``R`` times the expected step rate is
    the odds that a step has happened, so the reported offset leans towards ``free`` and its
    std widens as evidence builds up. ``temper < 1`` keeps the bound (Jensen) and buys margin
    against a noise model that is too confident.

    With a :class:`tuahub.StampMonitor` the message sequence is used as well. A step the
    stamps prove is applied at once. A step they only suggest is put into both filters with
    its probability, and the motion decides. What is left for the detector above are steps
    that leave no trace in the stamps, for example data that got older inside the sensor.

    ``delay`` is what you know about the usual transport delay, from capture to receipt, as
    ``(mean, std)`` in seconds, for example from a data sheet. With arrival times this is a third
    witness for the offset. It carries a sensor whose signal shows little motion, and the first
    seconds of a drive. :meth:`now` adds it when it is asked. The filters never see it, so it
    counts only once and cannot hide data that got older: if the motion clearly disagrees, the
    motion wins.
    """

    def __init__(self, model: PairModel, hours_between_false_alarms: float = 100.0, step_rate_hz: float = 1 / 60,
                 temper: float = 0.25, warmup_s: float = 4.0, blend_rate_hz: float = 1 / 600,
                 stamps: StampMonitor | None = None, delay: tuple[float, float] | None = None, **filter_args):
        self.model, self.stamps, self.delay = model, stamps, delay
        self.steady = OffsetFilter(model, step_rate_hz=0.0, **filter_args)
        self.free = OffsetFilter(model, step_rate_hz=step_rate_hz, **filter_args)
        self.free.reference = self.steady.reference  # one shared history
        self.temper, self.warmup_s = float(temper), float(warmup_s)
        self.blend_rate_hz = float(blend_rate_hz)
        self.hours = float(hours_between_false_alarms)
        self.alarms: list[float] = []  # steps found from the motion
        self.steps: list[tuple[float, float]] = []  # steps taken over from the stamps: (stamp, size)
        self.log_r, self._t0, self._prev = -np.inf, None, None
        self._values: deque[tuple] = deque()  # remote values whose stamp report is still open
        self._bases: list[tuple[float, float]] = [(-np.inf, 0.0)]  # accepted steps add up: (valid from, total)
        self._last: Alignment | None = None
        self._stamp: float | None = None

    @property
    def reference(self):
        return self.steady.reference

    # ---- streaming -----------------------------------------------------------
    def push_reference(self, t: float, x: float) -> list[Alignment]:
        self.reference.push(t, x)
        return self._pair(self.steady._drain(), self.free._drain())

    def push_remote(self, stamp: float, y: float, arrival: float | None = None, count: int | None = None,
                    behind: float = 0.0) -> list[Alignment]:
        """Add a remote sample.

        ``arrival`` (time of receipt, on the clock of the reference) and ``count`` (trigger counter, see
        :meth:`StampMonitor.push`) are optional but settle at once whether an odd stamp means a clock step
        or lost messages. The arrival also bounds the offset from below: no message arrives before it was
        captured. ``behind`` is how long before its stamp the value is centred, for example half a frame
        interval for a rate from two images. Pass ``y = nan`` for a message without a usable value: its
        stamp still says something about the clock.
        """
        self._stamp = stamp
        arrival_or_never = inf if arrival is None else arrival
        if self.stamps is None:
            a = stamp - behind, y, 0.0, (), stamp - arrival_or_never - MARGIN
            return self._pair(self.steady.push_remote(*a), self.free.push_remote(*a))
        self._values.append((y, behind, arrival_or_never))
        out = []
        for r in self.stamps.push(stamp, arrival, count):
            s, moves = self._correct(r)
            y, behind, received = self._values.popleft()
            a = s - behind, y, r.jitter_std, moves, s - received - MARGIN - 3 * r.jitter_std
            out += self._pair(self.steady.push_remote(*a), self.free.push_remote(*a))
        return out

    def now(self) -> Alignment | None:
        """What is known at this moment about the newest message. Call it right before fusing that message.

        The motion needs data from both sides of a message, so its verdict comes up to a few
        seconds late. The stamps bridge that time: steps they show are already included here.
        """
        a, s, mon = self._last, self._stamp, self.stamps
        if a is None:
            return None
        time, between, own, wander, open_steps = s, 0.0, 0.0, 0.0, a.step_prob
        if mon is not None and mon.ready:
            time, between, own = mon.newest()
            wander, open_steps = mon.wander_std, open_steps + mon.open_step_prob
        elif mon is not None:
            own = mon.jitter_std
        offset, step_var = a.offset - self._base(a.t), a.step_std**2 + between**2
        # possible steps the motion has not judged yet
        for p, x in [q for b in (*self.steady._pending, *self.steady._block) for q in b[3]] + list(self.steady._moves):
            offset, step_var, open_steps = offset + p * x, step_var + p * (1 - p) * x * x, open_steps + p
        std = float(np.sqrt(a.std**2 - a.step_std**2 + step_var + wander**2 + self.steady.drift_var * max(0.0, s - a.t)))
        if self.delay is not None and mon is not None and mon.ready:
            offset, std = self._with_delay(offset, std)
        return Alignment(s, float(offset + s - time + self._bases[-1][1]), std, a.mass, a.log_evidence, a.n, a.alarm, a.coherent, own,
                         min(1.0, open_steps), min(std, float(np.sqrt(step_var))))

    # ---- internals -----------------------------------------------------------
    def _with_delay(self, offset: float, std: float) -> tuple[float, float]:
        """Combine the estimate with offset = usual delay - (arrival - stamp), unless the two contradict each other."""
        mean, sd = self.stamps.delay()
        if not np.isfinite(mean):
            return offset, std
        gap = self.delay[0] - mean - self._bases[-1][1] - offset
        total = std**2 + self.delay[1]**2 + sd**2
        # 1 in 100: the delay is not the usual one, or the data got older. Any difference within a second is then as likely
        odds = np.log(99.0) - 0.5 * (gap * gap / total + np.log(2 * np.pi * total))
        k = std**2 / total
        return tuple(map(float, kernel.blend(offset, std, offset + k * gap, std * np.sqrt(1 - k), odds)))

    def _correct(self, r: StampReport) -> tuple[float, tuple]:
        """Stamp without the steps believed so far, and the alternatives relative to that belief."""
        # a step beyond the range that is searched could never be undone, so it needs proof
        moves = r.steps if all(abs(x) < self.steady.max_offset_s for _, x in r.steps) else tuple(
            (p, x) for p, x in r.steps if abs(x) < self.steady.max_offset_s or p > 0.99)
        stay = 1.0 - sum(p for p, _ in moves)
        likely, size = max(moves, default=(0.0, 0.0))
        if likely > max(stay, 0.5):
            moves = tuple([(max(stay, 0.0), -size)] + [(p, x - size) for p, x in moves if x != size])
            self._bases.append((r.time - self._bases[-1][1] - size, self._bases[-1][1] + size))
            self.steps.append((r.stamp, size))
        return r.time - self._bases[-1][1], tuple((p, x) for p, x in moves if p > 1e-5)

    def _base(self, t: float) -> float:
        """Sum of the accepted steps at corrected time ``t``."""
        for start, total in reversed(self._bases):
            if t >= start - 1e-6:
                return total
        return 0.0

    def _pair(self, steady, free) -> list[Alignment]:
        out = []
        for a, b in zip(steady, free):
            if self._t0 is None:
                self._t0 = a.t
            gap = max(a.t - self._prev[0], 1e-3) if self._prev else 1.0
            step = (b.log_evidence - a.log_evidence) - (self._prev[1] if self._prev else 0.0)
            self._prev = (a.t, b.log_evidence - a.log_evidence)
            alarm = False
            if a.t - self._t0 > self.warmup_s:
                self.log_r = float(np.logaddexp(0.0, self.log_r) + self.temper * step)
                if self.log_r >= np.log(self.hours * 3600 / gap):
                    alarm, self.log_r = True, -np.inf
                    self.alarms.append(a.t)
                    self.steady.copy_state(self.free)
                    self._prev = (a.t, 0.0)
                    a = b
            mu, sd, k = a.offset, a.std, self.model.std_scale
            odds = -np.inf
            if self.blend_rate_hz > 0 and self.log_r > -np.inf:
                odds = self.log_r + np.log(self.blend_rate_hz * gap)
                mu, sd = kernel.blend(mu, sd, b.offset, b.std, odds)
            out.append(Alignment(a.t, mu + self._base(a.t), sd * k, a.mass, a.log_evidence, a.n, alarm, self.steady._bad < 0.5,
                                 step_prob=float(1 / (1 + np.exp(-odds))),
                                 step_std=float(k * np.sqrt(max(sd * sd - a.std**2, 0.0)))))
        if out:
            self._last = out[-1]
        return out

    # ---- offline -------------------------------------------------------------
    def run(self, ref_t, ref_x, stamps, y, arrivals=None, behind=0.0) -> np.ndarray:
        """Whole recording at once. Columns: stamp, offset, std, alarm, log L, incoherence."""
        md, f = self.model, self.steady
        t, x, ig = integral(ref_t, ref_x)
        s, y = np.asarray(stamps, float), np.asarray(y, float)
        jit2, moves = np.zeros(len(s)), {}
        arrivals = np.full(len(s), inf) if arrivals is None else np.asarray(arrivals, float)
        if self.stamps is not None:
            reports = self.stamps.run(s, None if np.isinf(arrivals).all() else arrivals)
            s = np.empty(len(reports))
            for i, r in enumerate(reports):
                s[i], m = self._correct(r)
                jit2[i] = r.jitter_std**2
                if m:
                    moves[i] = m
        floor, s = s - arrivals - MARGIN - 3 * np.sqrt(jit2), s - behind
        ok = np.isfinite(s) & np.isfinite(y)
        index = np.flatnonzero(ok)
        s, v, starts = _blocks(s[ok], y[ok], md.block_s)
        n = np.diff(starts)
        jit2 = np.add.reduceat(jit2[ok], starts)[:-1] / n**2 if len(n) else np.zeros(0)
        floor = np.minimum.reduceat(floor[ok], starts)[:-1] if len(n) else np.zeros(0)
        reach = f.max_offset_s + 0.5 * f.cell_s + 0.5 * md.width_s
        use = (s - reach >= t[0]) & (s + reach <= t[-1])
        if not use.any():
            return np.zeros((0, 6))
        first = np.cumsum(use) - 1  # position of each block among the used ones
        at = [(int(np.searchsorted(starts, np.searchsorted(index, i), side="right") - 1), p, d) for i, m in sorted(moves.items()) for p, d in m]
        at = np.array([(first[k], p, d) for k, p, d in at if k < len(use) and use[k]]).reshape(-1, 3)
        r = kernel.run_filter_pair(t, x, ig, s[use], v[use], f.centres, md.width_s, md.noise, md.bias_walk, md.rate_walk, md.gain,
                            md.gain_std, md.rate_std, self.free.step_rate_hz, f.drift_var, f.outlier_prob,
                            f.outlier_scale, f._scale, f.cell_s, f._cells, self.temper, self.warmup_s, self.hours * 3600,
                            self.blend_rate_hz, jit2[use], floor[use], at[:, 0].astype(np.int64), at[:, 1].copy(), at[:, 2].copy())
        r[:, 2] *= md.std_scale
        if len(self._bases) > 1:
            base = np.array([self._base(q) for q in r[:, 0]])
            r[:, 1] += base
        return r
