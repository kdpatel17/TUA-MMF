"""Only for comparison, not part of the hub. Reference method: windowed Pearson lag search followed by an offset + skew Kalman filter.

Re-implemented from the project notes so new methods can be compared on equal data.
"""
from __future__ import annotations

import numpy as np


def lag_search(ref_t, ref_x, t, y, max_lag: float = 0.5, step: float = 0.01,
               n_eff: float = 6.0) -> tuple[float, float, float]:
    """Lag that maximises Pearson correlation, its curvature sigma, and the correlation.

    ``n_eff`` (independent samples per window) is set so the median sigma on comma2k19
    matches the 14.6 ms recorded in note 06.
    """
    lags = np.arange(-max_lag, max_lag + step / 2, step)
    X = np.interp((t[None, :] - lags[:, None]).ravel(), ref_t, ref_x).reshape(len(lags), -1)
    X = X - X.mean(1, keepdims=True)
    y = y - y.mean()
    c = (X @ y) / np.sqrt((X * X).sum(1) * (y @ y) + 1e-18)
    i = int(np.argmax(c))
    lag, rho, curv = lags[i], float(c[i]), 0.0
    if 0 < i < len(lags) - 1:
        a, b, d = c[i - 1], c[i], c[i + 1]
        q = a - 2 * b + d
        if q < 0:
            lag += 0.5 * (a - d) / q * step
            curv = -q / step**2
    sigma = np.sqrt(max(1 - rho**2, 1e-9) / (n_eff * max(rho, 1e-3) * curv)) if curv > 0 else max_lag
    return float(lag), float(min(sigma, max_lag)), rho


class WindowedClockFilter:
    """Two-state clock filter on window lags, with a 4-sigma gate and covariance matching."""

    def __init__(self, rho_min=0.5, prior_offset=0.3, prior_skew=1e-4, q_offset=1e-7, q_skew=1e-12):
        self.x, self.P = np.zeros(2), np.diag([prior_offset**2, prior_skew**2])
        self.Q = np.diag([q_offset, q_skew])
        self.rho_min, self.scale, self.accepted, self.rejected = rho_min, 4.0, 0, 0
        self.t = None

    def update(self, t: float, lag: float, sigma: float, rho: float) -> tuple[float, float]:
        if self.t is not None:
            F = np.array([[1.0, t - self.t], [0.0, 1.0]])
            self.x, self.P = F @ self.x, F @ self.P @ F.T + self.Q
        self.t = t
        if rho >= self.rho_min:
            r = self.scale * sigma**2
            S, nu = self.P[0, 0] + r, lag - self.x[0]
            if self.accepted < 3 or nu * nu <= 16 * S:
                K = self.P[:, 0] / S
                self.x = self.x + K * nu
                self.P = self.P - np.outer(K, self.P[0])
                fresh = max(min(nu * nu, 9 * S) - self.P[0, 0], 0.0) / sigma**2
                self.scale = max(1.0, 0.9 * self.scale + 0.1 * fresh)
                self.accepted += 1
        return float(self.x[0]), float(np.sqrt(self.P[0, 0]))


def windowed_clock(ref_t, ref_x, t, y, window=10.0, stride=2.0, max_lag=0.5, rho_min=0.5):
    """Run the baseline over a recording. Rows: window end, window centre, offset, std, lag, sigma, rho, accepted."""
    f, rows = WindowedClockFilter(rho_min), []
    end = t[0] + window
    while end <= t[-1] + 1e-9:
        m = (t > end - window) & (t <= end)
        if m.sum() > 10 and np.std(y[m]) > 1e-9:
            lag, sg, rho = lag_search(ref_t, ref_x, t[m], y[m], max_lag)
            c = end - window / 2
            th, sd = f.update(c, lag, sg, rho)
            rows.append((end, c, th, sd, lag, sg, rho, f.accepted))
        end += stride
    return np.array(rows).reshape(-1, 8)
