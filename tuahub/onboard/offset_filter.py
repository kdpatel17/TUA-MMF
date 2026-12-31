"""Bayesian filter for the time offset between two streams of the same motion. It needs no window.

Model, for a remote sample ``y`` stamped ``s`` and a reference signal ``x(t)``::

    y = g * x(s - theta) + b(s) + noise          theta = remote stamp - true host time

``g`` is an unknown gain and ``b`` an unknown, slowly wandering bias. Both are
nuisances: they are estimated jointly, so a disagreement between the sensors
that a gain or a drifting bias explains is not mistaken for a delay.

The offset range is split into cells. Each cell runs a 4-state Kalman filter on
``[g, b, db/dt, delta]``, where ``delta`` is the offset relative to the cell centre.
Linearising inside a 40 ms cell is accurate; linearising once over the whole
range is what makes a delay state in an ordinary EKF biased (Kelly et al. 2021).
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from math import inf, isfinite

import numpy as np

from . import _kernels as kernel
from .signal_buffer import SignalBuffer, integral


@dataclass(frozen=True)
class PairModel:
    """Noise description of one sensor pair. Fit it once with :func:`evaluation.calibration.fit_pair`."""

    noise: float  # white noise std of one remote sample, signal units
    bias_walk: float  # random-walk std of the bias b, signal units per sqrt(second)
    rate_walk: float = 0.0  # random-walk std of db/dt; nonzero when the reference drifts (integrated IMU, road grade)
    support_s: float = 0.1  # time one remote sample integrates over
    gain: float = 1.0
    gain_std: float = 0.1
    rate_std: float = 0.0  # prior std of db/dt
    std_scale: float = 1.0  # multiplies the reported std; set by evaluation.calibration.calibrate_std
    block_s: float = 0.0  # average remote samples over this long; set it to the error correlation time

    @property
    def width_s(self) -> float:
        """Total time one averaged remote sample spans."""
        return self.support_s + self.block_s


@dataclass(frozen=True)
class OffsetEstimate:
    t: float  # remote stamp of the last sample used
    offset: float  # posterior mean, seconds
    std: float  # posterior standard deviation, seconds
    mass: float  # posterior mass within one cell of the mean; near 1 = unimodal
    log_evidence: float
    n: int


class OffsetFilter:
    """Recursive posterior over a time offset. One cheap update per remote sample."""

    def __init__(
        self,
        model: PairModel,
        max_offset_s: float = 0.5,
        cell_s: float = 0.04,
        step_rate_hz: float = 1 / 600,
        drift_std: float = 3e-4,
        outlier_prob: float = 0.02,
        outlier_scale: float = 4.0,
        noise_scales: tuple[float, ...] = (0.4, 1.0, 2.5),
        horizon_s: float = 10.0,
    ):
        self.model = model
        n = int(round(2 * max_offset_s / cell_s)) + 1
        cells = np.linspace(-max_offset_s, max_offset_s, n)
        self.cell_s, self._cells = cells[1] - cells[0], n
        # one copy of the cells per noise level; the evidence decides how noisy this recording is
        self.centres = np.tile(cells, len(noise_scales))
        self._scale = np.repeat(np.asarray(noise_scales, float), n)
        self.max_offset_s = float(max_offset_s)
        self.step_rate_hz = float(step_rate_hz)
        self.drift_var = float(drift_std) ** 2
        self.outlier_prob = float(outlier_prob)
        self.outlier_scale = float(outlier_scale)
        self.reference = SignalBuffer(horizon_s)
        self.reset()

    def reset(self) -> None:
        self._block: list[tuple] = []  # (stamp, value, jitter variance, possible clock steps, smallest possible offset)
        self._pending: deque[tuple] = deque(maxlen=4096)
        self._moves: tuple = ()  # possible steps at messages that had no value
        n = len(self.centres)
        self._logw = np.full(n, -np.log(n))
        self._m = np.zeros((n, 4))
        self._P = np.zeros((n, 4, 4))
        self._t = None
        self.log_evidence = 0.0
        self.last_log_pred = 0.0
        self.n = 0
        self.relocks = 0  # times the streams stopped agreeing for any offset (frozen or foreign data)
        self._bad = 0.0

    # ---- streaming interface -------------------------------------------------
    def push_reference(self, t: float, x: float) -> list[OffsetEstimate]:
        """Add a host-clock reference sample. Returns estimates for remote samples it unblocked."""
        self.reference.push(t, x)
        return self._drain()

    def push_remote(self, stamp: float, y: float, jitter_std: float = 0.0, moves=(), floor: float = -inf) -> list[OffsetEstimate]:
        """Add a remote sample with its own, possibly wrong, stamp.

        ``jitter_std`` is the timing error of this sample alone. ``moves`` lists clock steps that may
        have happened just before it, as ``(probability, size)``; see :class:`tuahub.StampMonitor`.
        ``y`` may be nan when the message had no usable value; its ``moves`` still count. ``floor`` is
        the smallest offset that is possible. If the time of receipt on the reference clock is known,
        it is ``stamp - received`` less a margin for jitter: nothing is received before it was captured.
        """
        b, self._moves = self._block, (*self._moves, *moves)
        if isfinite(stamp) and isfinite(y):
            if b and stamp - b[0][0] >= self.model.block_s - 1e-6:
                n = len(b)
                self._pending.append((sum(q[0] for q in b) / n, sum(q[1] for q in b) / n, sum(q[2] for q in b) / n**2,
                                      tuple(x for q in b for x in q[3]), min(q[4] for q in b)))
                b.clear()
            b.append((float(stamp), float(y), float(jitter_std) ** 2, self._moves, float(floor)))
            self._moves = ()
        return self._drain()

    def _drain(self) -> list[OffsetEstimate]:
        out = []
        reach = self.max_offset_s + 0.5 * self.cell_s + 0.5 * self.model.width_s
        while self._pending and self._pending[0][0] + reach <= self.reference.newest:
            s, *rest = self._pending.popleft()
            if s - reach >= self.reference.oldest:
                out.append(self.update(s, *rest))
        return out

    # ---- one Bayes step ------------------------------------------------------
    def update(self, stamp: float, y: float, jitter_var: float = 0.0, moves=(), floor: float = -inf) -> OffsetEstimate:
        md, ref = self.model, self.reference.view()
        if self._t is None:
            self._lock(ref, stamp, y, keep_offset=False)
            self._t, self.n = stamp, 1
            return self.estimate()
        if moves:
            q = np.array(moves, float)
            kernel.shift_cells(self.centres, self._m, self._P, self._logw, q[:, 0], q[:, 1], self.cell_s, self._cells)
        if floor > -inf:
            kernel.truncate_below(self.centres, self._m, self._P, self._logw, float(floor))
        dt = max(0.0, stamp - self._t)
        h = -np.expm1(-self.step_rate_hz * dt)
        self.last_log_pred, p = kernel.bayes_step(
            *ref, self.centres, self._m, self._P, self._logw, stamp, y, dt,
            md.width_s, md.noise, md.bias_walk, md.rate_walk, h, self.drift_var, self.outlier_prob, self.outlier_scale,
            self._scale, self.cell_s, self._cells, float(jitter_var))
        self._bad = 0.8 * self._bad + 0.2 * p
        if self._bad > kernel.RELOCK:
            self._lock(ref, stamp, y, keep_offset=True)
            self._bad, self.relocks = 0.0, self.relocks + 1
        self._t = max(stamp, self._t)
        self.log_evidence += self.last_log_pred
        self.n += 1
        return self.estimate()

    def _lock(self, ref, stamp, y, keep_offset: bool) -> None:
        md = self.model
        kernel.init_cells(*ref, self.centres, self._m, self._P, self._logw, stamp, y, md.width_s, md.noise, md.gain,
                     md.gain_std, md.rate_std, self._scale, self.cell_s, keep_offset)

    def copy_state(self, other: "OffsetFilter") -> None:
        """Take over the posterior of an identically configured filter."""
        for name in ("_m", "_P", "_logw"):
            getattr(self, name)[:] = getattr(other, name)
        self._t, self._bad, self.log_evidence = other._t, other._bad, other.log_evidence

    # ---- output --------------------------------------------------------------
    def estimate(self) -> OffsetEstimate:
        mean, std, mass = kernel.summarise(self.centres, self._m, self._P, self._logw, self.cell_s)
        return OffsetEstimate(self._t, mean, std, mass, self.log_evidence, self.n)

    @property
    def noise_scale(self) -> float:
        """Noise level of this recording relative to the fitted pair model."""
        return float(np.exp(self._logw) @ self._scale)

    # ---- offline -------------------------------------------------------------
    def run(self, ref_t, ref_x, stamps, y) -> np.ndarray:
        """Whole recording at once, same numbers as streaming. Columns: stamp, offset, std, mass, log predictive."""
        md = self.model
        t, x, ig = integral(ref_t, ref_x)
        stamps, y = np.asarray(stamps, float), np.asarray(y, float)
        ok = np.isfinite(stamps) & np.isfinite(y)
        stamps, y = stamps[ok], y[ok]
        reach = self.max_offset_s + 0.5 * self.cell_s + 0.5 * md.width_s
        s, v, _ = _blocks(stamps, y, md.block_s)
        ok = (s - reach >= t[0]) & (s + reach <= t[-1])
        if not ok.any():
            return np.zeros((0, 5))
        s, v = s[ok], v[ok]
        return kernel.run_filter(t, x, ig, s, v, self.centres, md.width_s, md.noise, md.bias_walk, md.rate_walk, md.gain,
                          md.gain_std, md.rate_std, self.step_rate_hz, self.drift_var, self.outlier_prob, self.outlier_scale,
                          self._scale, self.cell_s, self._cells)


def _blocks(s: np.ndarray, y: np.ndarray, length: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Average consecutive samples into blocks, exactly as the streaming interface does.

    Also returns the index of the first sample of every block, and of the still open one at the end.
    """
    if len(s) == 0:
        return s, y, np.zeros(1, int)
    first, starts = s[0], [0]
    for i in range(1, len(s)):
        if s[i] - first >= length - 1e-6:
            starts.append(i)
            first = s[i]
    starts = np.array(starts)
    n = np.diff(starts)  # the last block is still open
    if len(n) == 0:
        return s[:0], y[:0], starts
    e = starts[-1]
    return np.add.reduceat(s[:e], starts[:-1]) / n, np.add.reduceat(y[:e], starts[:-1]) / n, starts
