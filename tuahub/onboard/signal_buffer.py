"""Buffer for one time-stamped signal, with constant-time appends and exact box averages."""
from __future__ import annotations

import numpy as np

from ._kernels import box


class SignalBuffer:
    """Bounded history of one scalar signal, for example wheel speed or yaw rate.

    It answers two questions about any past instant ``tau``:

    * the mean of the signal over ``[tau - w/2, tau + w/2]``;
    * the slope of that mean with respect to ``tau``.

    Both come from the running integral of the signal, so the slope needs no
    numerical differentiation of noisy samples. ``w`` should match the time a
    remote sample integrates over (a camera yaw rate spans two frames, a LiDAR
    yaw rate spans one sweep).
    """

    def __init__(self, horizon_s: float = 10.0, rate_hint_hz: float = 200.0):
        self._cap = max(64, int(2 * horizon_s * rate_hint_hz))
        self.horizon_s = float(horizon_s)
        self._t = np.empty(self._cap)
        self._x = np.empty(self._cap)
        self._i = np.empty(self._cap)  # running integral of x
        self._lo = self._hi = 0
        self.dropped = 0

    @property
    def newest(self) -> float:
        return self._t[self._hi - 1] if self._hi > self._lo else -np.inf

    @property
    def oldest(self) -> float:
        return self._t[self._lo] if self._hi > self._lo else np.inf

    def push(self, t: float, x: float) -> bool:
        """Append one sample. Non-finite, repeated or out-of-order samples are counted and dropped."""
        if not (np.isfinite(t) and np.isfinite(x)) or t <= self.newest:
            self.dropped += 1
            return False
        if self._hi == self._cap:
            self._compact()
        k = self._hi
        self._t[k], self._x[k] = t, x
        if k > self._lo:
            self._i[k] = self._i[k - 1] + 0.5 * (x + self._x[k - 1]) * (t - self._t[k - 1])
        else:
            self._i[k] = 0.0
        self._hi += 1
        return True

    def _compact(self) -> None:
        lo = np.searchsorted(self._t[self._lo : self._hi], self.newest - self.horizon_s) + self._lo
        if self._hi - lo > self._cap // 2:  # faster than the rate hint: grow instead of losing history
            self._cap *= 2
            for name in ("_t", "_x", "_i"):
                old = getattr(self, name)
                new = np.empty(self._cap)
                new[: self._hi] = old[: self._hi]
                setattr(self, name, new)
        n = self._hi - lo
        for a in (self._t, self._x, self._i):
            a[:n] = a[lo : self._hi].copy()
        self._lo, self._hi = 0, n

    def view(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Time, value and running integral of everything currently held (no copy)."""
        sl = slice(self._lo, self._hi)
        return self._t[sl], self._x[sl], self._i[sl]

    def mean_and_slope(self, tau: float, width: float) -> tuple[float, float]:
        """Box mean over ``width`` seconds centred at ``tau``, and its derivative."""
        return box(*self.view(), float(tau), float(width))


def integral(t, x) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Clean a recorded signal (finite, strictly increasing time) and add its running integral."""
    t, x = np.asarray(t, float), np.asarray(x, float)
    ok = np.isfinite(t) & np.isfinite(x)
    t, x = t[ok], x[ok]
    o = np.argsort(t, kind="stable")
    t, x = t[o], x[o]
    keep = np.r_[True, np.diff(t) > 0]
    t, x = t[keep], x[keep]
    return t, x, np.r_[0.0, np.cumsum(0.5 * (x[1:] + x[:-1]) * np.diff(t))]
