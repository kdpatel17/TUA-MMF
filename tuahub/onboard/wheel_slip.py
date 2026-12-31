"""Reference speed from wheels and accelerometer, corrected for tyre slip.

A driven or braked wheel turns slightly faster or slower than the road passes
under it. In normal driving this slip is proportional to the traction force per
unit mass, which a forward accelerometer measures directly (specific force f):

    v_wheel = v * (1 + kappa * f)            kappa: one constant per vehicle

On a flat road f is the acceleration dv/dt, so

    v_wheel(t) = v(t) + kappa * v * dv/dt  ~  v(t + kappa * v)

The wheel appears to run ``kappa * v`` seconds early. Any delay estimator that
trusts wheel speed reports this as a clock offset that grows with speed. ``evaluation.calibration.fit_slip`` learns
kappa from recordings.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np

from .signal_buffer import SignalBuffer, integral


def box_mean(t, x, at, width: float) -> np.ndarray:
    """Mean of a recorded signal over ``width`` seconds centred at each time in ``at``."""
    t, _, ig = integral(t, x)
    a, b = np.clip(at - width / 2, t[0], t[-1]), np.clip(at + width / 2, t[0], t[-1])
    return (np.interp(b, t, ig) - np.interp(a, t, ig)) / np.maximum(b - a, 1e-9)


@dataclass(frozen=True)
class SlipModel:
    kappa: float  # s^2/m
    force_window_s: float = 0.3

    def correct(self, wheel_t, wheel_v, accel_t, accel_x) -> np.ndarray:
        """Road speed from recorded wheel speed and forward specific force."""
        f = box_mean(accel_t, accel_x, np.asarray(wheel_t, float), self.force_window_s)
        return np.asarray(wheel_v, float) / (1.0 + self.kappa * f)


class SlipCorrector:
    """Streaming form of :meth:`SlipModel.correct`. Output lags by half the force window."""

    def __init__(self, model: SlipModel):
        self.model = model
        self._force = SignalBuffer(horizon_s=max(2.0, 4 * model.force_window_s))
        self._wait: deque[tuple[float, float]] = deque(maxlen=1024)

    def push_accel(self, t: float, forward: float) -> list[tuple[float, float]]:
        self._force.push(t, forward)
        return self._drain()

    def push_wheel(self, t: float, v: float) -> list[tuple[float, float]]:
        self._wait.append((t, v))
        return self._drain()

    def _drain(self) -> list[tuple[float, float]]:
        out, w = [], self.model.force_window_s
        while self._wait and self._wait[0][0] + w / 2 <= self._force.newest:
            t, v = self._wait.popleft()
            f, _ = self._force.mean_and_slope(t, w)
            out.append((t, v / (1.0 + self.model.kappa * f)))
        return out


class ReferenceSpeed:
    """Reference speed built from wheels (slow motion) and accelerometer (fast motion).

    The two sensors fail in opposite ways. Integrated acceleration is precise from
    one moment to the next but drifts with road grade. Slip-corrected wheel speed
    does not drift but is unreliable during fast changes. Over a window of
    ``crossover_s`` seconds the anchor takes the mean from the wheels and the shape
    within the window from the accelerometer::

        anchor = mean_T(v_wheel_corrected) + u - mean_T(u),      u = integral of f
    """

    def __init__(self, slip: SlipModel, crossover_s: float = 3.0):
        self.slip, self.crossover_s = slip, float(crossover_s)
        horizon = max(4 * crossover_s, 4.0)
        self._corrector = SlipCorrector(slip)
        self._wheel, self._u = SignalBuffer(horizon), SignalBuffer(horizon)
        self._last: tuple[float, float] | None = None
        self._wait: deque[tuple[float, float]] = deque(maxlen=8192)

    @property
    def delay_s(self) -> float:
        """How far the output trails the newest input. It delays the offset estimate, not the fused data."""
        return 0.5 * (self.crossover_s + self.slip.force_window_s)

    def push_wheel(self, t: float, v: float) -> list[tuple[float, float]]:
        for tt, vv in self._corrector.push_wheel(t, v):
            self._wheel.push(tt, vv)
        return self._drain()

    def push_accel(self, t: float, forward: float) -> list[tuple[float, float]]:
        for tt, vv in self._corrector.push_accel(t, forward):
            self._wheel.push(tt, vv)
        if self._last is None or t > self._last[0]:
            u = 0.0
            if self._last is not None:
                u = self._u.view()[1][-1] + 0.5 * (forward + self._last[1]) * (t - self._last[0])
            self._last = (t, forward)
            self._u.push(t, u)
            self._wait.append((t, u))
        return self._drain()

    def _drain(self) -> list[tuple[float, float]]:
        out, half = [], 0.5 * self.crossover_s
        while self._wait and self._wait[0][0] + half <= min(self._wheel.newest, self._u.newest):
            t, u = self._wait.popleft()
            if t - half < max(self._wheel.oldest, self._u.oldest):
                continue
            slow, _ = self._wheel.mean_and_slope(t, self.crossover_s)
            mean_u, _ = self._u.mean_and_slope(t, self.crossover_s)
            out.append((t, slow + u - mean_u))
        return out

    def run(self, wheel_t, wheel_v, accel_t, accel_x) -> tuple[np.ndarray, np.ndarray]:
        """Whole recording at once. Returns times and anchor speed."""
        t, f, _ = integral(accel_t, accel_x)
        wt, wv, _ = integral(wheel_t, wheel_v)
        _, _, u = integral(t, f)
        w = self.slip.correct(wt, wv, t, f)
        half = 0.5 * self.crossover_s
        lo, hi = max(t[0], wt[0] + 0.5 * self.slip.force_window_s), min(t[-1], wt[-1])
        k = (t - half >= lo) & (t + half <= hi)
        return t[k], box_mean(wt, w, t[k], self.crossover_s) + u[k] - box_mean(t, u, t[k], self.crossover_s)
