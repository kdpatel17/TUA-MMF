"""Settings of a sensor pair and of a car, learned from recordings. No message needs this while driving.

``fit_pair`` and ``calibrate_std`` need no labels: they choose the settings that make the recordings most probable. ``fit_slip`` compares the
wheel speed with a speed that has no slip.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Sequence

import numpy as np
from scipy.optimize import minimize

from tuahub import AlignmentTracker, OffsetFilter, PairModel, SlipModel
from tuahub.onboard.wheel_slip import box_mean


def fit_pair(logs: Sequence[tuple], start: PairModel, max_iter: int = 60, **filter_args) -> tuple[PairModel, float]:
    """Choose the noise terms of ``start`` that make the logs most probable.

    ``logs`` holds ``(ref_t, ref_x, remote_stamps, remote_y)`` tuples. The offset is
    integrated out by the filter, so no ground-truth offset is needed and the logs
    may themselves be misaligned. Terms that are zero in ``start`` stay zero.
    Returns the model and its mean log evidence per sample.
    """
    logs = list(logs)
    names = [n for n in ("noise", "bias_walk", "rate_walk") if getattr(start, n) > 0]

    def model(p):
        return replace(start, **{n: float(np.exp(v)) for n, v in zip(names, p)})

    def cost(p):
        f = OffsetFilter(model(p), **filter_args)
        total = n = 0.0
        for log in logs:
            r = f.run(*log)
            total += r[:, 4].sum()
            n += len(r)
        return -total / max(n, 1.0)

    p0 = np.log([getattr(start, n) for n in names])
    simplex = np.vstack([p0, p0 + 0.7 * np.eye(len(p0))])
    res = minimize(cost, p0, method="Nelder-Mead",
                   options=dict(maxiter=max_iter, xatol=0.05, fatol=1e-4, initial_simplex=simplex))
    return model(res.x), float(-res.fun)


def calibrate_std(logs: Sequence[tuple], model: PairModel, settle_s: float = 8.0, **tracker_args) -> PairModel:
    """Scale the reported std so that 95% intervals cover 95% on fault-free logs.

    Needs no ground truth either: in fault-free logs of one sensor pair the offset is a
    single unknown constant, so the scatter around its median is the error.
    """
    e, s = [], []
    for log in logs:
        r = AlignmentTracker(replace(model, std_scale=1.0), **tracker_args).run(*log)
        if len(r):
            r = r[r[:, 0] > r[0, 0] + settle_s]
            e.append(r[:, 1])
            s.append(r[:, 2])
    e, s = np.concatenate(e), np.concatenate(s)
    z = np.abs(e - np.median(e)) / s
    return replace(model, std_scale=float(max(1.0, np.quantile(z, 0.95) / 1.96)))


def fit_slip(logs, force_window_s: float = 0.3, passes: int = 6) -> tuple[SlipModel, float]:
    """Least squares over ``(wheel_t, wheel_v, accel_t, accel_x, ref_t, ref_v)`` logs.

    ``ref_v`` is any slip-free speed, for example GNSS. The regression contains a
    ``dv/dt`` column, so a constant clock offset between the logs is estimated
    beside kappa and not confused with it. That column is only a first-order model of
    an offset, so the fit is repeated with the stamps moved by the offset found so far;
    one pass is far off when the reference is late by 100 ms or more. Returns the model
    and the offset in seconds (reference stamp minus true time).
    """
    lead = 0.0
    for _ in range(passes):
        N, c = normal_equations(logs, lead, force_window_s)
        k, _, more = np.linalg.solve(N.sum(0), c.sum(0))
        lead += more
        if abs(more) < 1e-5:
            break
    return SlipModel(float(k), force_window_s), float(lead)


def normal_equations(logs, lead: float, force_window_s: float) -> tuple[np.ndarray, np.ndarray]:
    """Per-log least-squares sums for ``[kappa, scale, remaining offset]``; add them up to solve."""
    N, c = [], []
    for wt, wv, at, ax, rt, rv in logs:
        stamp = np.asarray(rt, float)[20:-20]
        t, h = stamp - lead, 0.1
        v = np.interp(t, wt, wv)
        slope = (np.interp(stamp + h, rt, rv) - np.interp(stamp - h, rt, rv)) / (2 * h)
        X = np.c_[v * box_mean(at, ax, t, force_window_s), v, slope]
        e = v - np.asarray(rv, float)[20:-20]
        X, e = X - X.mean(0), e - e.mean()
        N.append(X.T @ X)
        c.append(X.T @ e)
    return np.array(N), np.array(c)
