"""Compiled inner loops of :mod:`tuahub.remote.shared_objects`. Plain Python without numba: same numbers, far slower.

The state of an explanation is ``[clock, smallest delay, x, y, heading]``. ``x, P, logw, wrong`` are changed in place.
"""
from __future__ import annotations

import math

import numpy as np

from ..onboard._kernels import njit

LOG2PI = math.log(2 * math.pi)


@njit(cache=True)
def fit_tracks(t, ids, xy, at, near, far, var, bend, parked):
    """Every object at time ``at``: position from the close detections, velocity from more of them, and what is known about their errors."""
    n = len(t)
    order, k, m = np.empty(n, np.int64), np.empty(n, np.int64), 0
    closest = np.inf
    for i in range(n):
        d = abs(t[i] - at)
        k[i] = -1
        if d > far:
            continue
        closest = min(closest, d)
        for q in range(m):
            if order[q] == ids[i]:
                k[i] = q
                break
        if k[i] < 0:
            k[i], order[m] = m, ids[i]
            m += 1
    if closest > near:
        m = 0
    S = np.zeros((m, 11))  # n, t, tt, x, y, tx, ty, close: n, t, x, y
    for i in range(n):
        if k[i] < 0 or m == 0:
            continue
        s, d = S[k[i]], t[i] - at
        s[0] += 1
        s[1] += d
        s[2] += d * d
        s[3] += xy[i, 0]
        s[4] += xy[i, 1]
        s[5] += d * xy[i, 0]
        s[6] += d * xy[i, 1]
        if abs(d) <= near:
            s[7] += 1
            s[8] += d
            s[9] += xy[i, 0]
            s[10] += xy[i, 1]
    out, name, g = np.empty((m, 7)), np.empty(m, np.int64), 0
    for q in range(m):
        s = S[q]
        det = s[0] * s[2] - s[1] * s[1]
        if s[0] < 4 or det < 0.05 or s[7] < 2:
            continue
        vx, vy, vv = (s[0] * s[5] - s[1] * s[3]) / det, (s[0] * s[6] - s[1] * s[4]) / det, var * s[0] / det
        lever = s[8] / s[7]
        link = var * (s[0] * lever - s[1]) / det
        if vx * vx + vy * vy < parked * parked * vv:
            vx = vy = vv = link = 0.0
        name[g] = order[q]
        out[g] = (s[9] / s[7] - vx * lever, s[10] / s[7] - vy * lever, vx, vy, var / s[7] + lever * lever * vv - 2 * lever * link + bend * bend, vv, link - lever * vv)
        g += 1
    return name[:g], out[:g]


@njit(cache=True)
def match_objects(z, zv, shift, turn, origin, own, gate):
    """Reported and own objects that are nearest to each other, not farther apart than ``gate`` (m, and m/s if ``zv`` is given)."""
    n, m = len(z), len(own)
    first, near_z = np.full(n, -1), np.full(n, gate)
    second, near_o = np.full(m, -1), np.full(m, gate)
    for i in range(n):
        ax, ay = -(z[i, 1] - origin[1]), z[i, 0] - origin[0]
        px, py = z[i, 0] - shift[0] - turn * ax, z[i, 1] - shift[1] - turn * ay
        for j in range(m):
            if len(zv) and math.hypot(zv[i, 0] - own[j, 2], zv[i, 1] - own[j, 3]) > gate:
                continue
            d = math.hypot(px - own[j, 0], py - own[j, 1])
            if d < near_z[i]:
                near_z[i], first[i] = d, j
            if d < near_o[j]:
                near_o[j], second[j] = d, i
    i = np.array([k for k in range(n) if first[k] >= 0 and second[first[k]] == k], np.int64)
    return i, first[i]


@njit(cache=True)
def _log_cdf(z):
    if z > -8.0:
        return math.log(0.5 * math.erfc(-z / math.sqrt(2.0)))
    q = 1 / (z * z)
    return -0.5 * z * z - math.log(-z) - 0.5 * LOG2PI + math.log(1 - q * (1 - 3 * q * (1 - 5 * q)))


@njit(cache=True)
def update_from_arrival(x, P, logw, d, mean_delay, jitter_var, burst, odd):
    """``d`` = clock error - delay. The delay is never below the smallest one, the rest of it is exponential, and a few messages are held up."""
    for k in range(len(x)):
        h = P[k, :, 0] - P[k, :, 1]
        mean, var = x[k, 0] - x[k, 1], h[0] - h[1] + jitter_var
        sd = math.sqrt(var)
        w, mu, s2 = np.empty(2), np.empty(2), np.empty(2)
        for q in range(2):
            m = np.inf if burst else (mean_delay if q == 0 else 1.0)
            c = mean - var / m
            z = (c - d) / sd
            cut = _log_cdf(z)
            ratio = math.exp(-0.5 * z * z - 0.5 * LOG2PI - cut)
            mu[q], s2[q] = c + sd * ratio, var * min(max(1 - z * ratio - ratio * ratio, 1e-4), 1.0)
            w[q] = cut + (0.0 if burst else -math.log(m) - (mean - d) / m + 0.5 * var / (m * m)) + math.log(odd if q else 1 - odd)
        top = max(w[0], w[1])
        a, b = math.exp(w[0] - top), math.exp(w[1] - top)
        total = a + b
        a, b = a / total, b / total
        new = a * mu[0] + b * mu[1]
        new_var = a * (s2[0] + (mu[0] - new) ** 2) + b * (s2[1] + (mu[1] - new) ** 2)
        logw[k] += top + math.log(total)
        x[k] += h * (new - mean) / var
        P[k] -= np.outer(h, h) * (1 - new_var / var) / var


@njit(cache=True)
def enforce_causality(x, P, logw):
    """What each explanation says once the smallest delay is known to be >= 0: nothing arrives before it was measured.

    Returns new arrays. The bound holds for the answer and is not worked into the filter: there it would count with every message.
    """
    x, P, logw = x.copy(), P.copy(), logw.copy()
    for k in range(len(x)):
        var, h = P[k, 1, 1], P[k, :, 1].copy()
        sd = math.sqrt(var)
        z = x[k, 1] / sd
        cut = _log_cdf(z)
        ratio = math.exp(-0.5 * z * z - 0.5 * LOG2PI - cut)
        logw[k] += cut
        x[k] += h * ratio / sd
        P[k] -= np.outer(h, h) * (1 - min(max(1 - z * ratio - ratio * ratio, 1e-4), 1.0)) / var
    return x, P, logw


@njit(cache=True)
def _solve(M, B):
    """Solve ``M X = B`` in place of ``B`` and return log |det M|."""
    n, logdet = len(M), 0.0
    for i in range(n):
        p = i
        for r in range(i + 1, n):
            if abs(M[r, i]) > abs(M[p, i]):
                p = r
        if p != i:
            for c in range(n):
                M[i, c], M[p, c] = M[p, c], M[i, c]
            for c in range(B.shape[1]):
                B[i, c], B[p, c] = B[p, c], B[i, c]
        logdet += math.log(abs(M[i, i]))
        for r in range(n):
            if r != i:
                f = M[r, i] / M[i, i]
                if f != 0.0:
                    for c in range(i, n):
                        M[r, c] -= f * M[i, c]
                    for c in range(B.shape[1]):
                        B[r, c] -= f * B[i, c]
    for i in range(n):
        for c in range(B.shape[1]):
            B[i, c] /= M[i, i]
    return logdet


@njit(cache=True)
def update_from_objects(x, P, logw, wrong, column, y, v, arm, r, vvar, link, theta, area):
    """Shared objects, for every explanation: which pairs are wrong, and what the others say."""
    n = len(y)
    H = np.zeros((n, 2, 5))
    for j in range(n):
        H[j, 0, 0], H[j, 0, 2], H[j, 0, 4] = -v[j, 0], 1.0, arm[j, 0]
        H[j, 1, 0], H[j, 1, 3], H[j, 1, 4] = -v[j, 1], 1.0, arm[j, 1]
    for k in range(len(x)):
        A, c, gain, noise = np.zeros((5, 5)), np.zeros(5), 0.0, 0.0
        for j in range(n):
            V, e = np.zeros((2, 2)), np.empty(2)
            for a in range(2):
                e[a] = y[j, a]
                for p in range(5):
                    e[a] -= H[j, a, p] * x[k, p]
                for b in range(2):
                    for p in range(5):
                        if H[j, a, p] != 0.0:
                            for q in range(5):
                                V[a, b] += H[j, a, p] * P[k, p, q] * H[j, b, q]
            a, b, d = V[0, 0] + r[j], V[0, 1], V[1, 1] + r[j]
            det = a * d - b * b
            before = 0.98 * wrong[k, column[j]] + 0.01 * (1 - wrong[k, column[j]])
            fits = math.log1p(-before) - 0.5 * (d * e[0] ** 2 - 2 * b * e[0] * e[1] + a * e[1] ** 2) / det - 0.5 * math.log(det) - LOG2PI
            fails = math.log(before) - math.log(area)
            top = max(fits, fails)
            wrong[k, column[j]] = min(max(math.exp(fails - top) / (math.exp(fits - top) + math.exp(fails - top)), 1e-4), 1 - 1e-4)
            if fits <= fails:
                logw[k] += fails
                continue
            logw[k] += math.log1p(-before) - 0.5 * (y[j, 0] ** 2 + y[j, 1] ** 2) / r[j] - math.log(2 * math.pi * r[j])
            for a in range(2):
                for p in range(5):
                    c[p] += H[j, a, p] * y[j, a] / r[j]
                    for q in range(5):
                        A[p, q] += H[j, a, p] * H[j, a, q] / r[j]
            noise += 2 * vvar[j] / r[j]
            gain += 2 * link[j] / r[j]
        if noise > 0:  # the own velocity is not exact and its error is linked to that of the position: take out what this adds on average
            B = A[2:, :1].copy()
            _solve(A[2:, 2:] + 1e-6 * np.eye(3), B)
            real = A[0, 0] - A[0, 2] * B[0, 0] - A[0, 3] * B[1, 0] - A[0, 4] * B[2, 0]
            less = min(noise, 0.9 * max(real, 0.0))  # never more than there is
            c[0] -= gain + less * theta
            A[0, 0] -= less
        M = np.eye(5)
        for a in range(5):
            for b in range(5):
                for p in range(5):
                    M[a, b] += P[k, a, p] * A[p, b]
        N = P[k].copy()
        logdet = _solve(M, N)
        old, q = x[k].copy(), c.copy()
        for a in range(5):
            for b in range(5):
                q[a] -= A[a, b] * old[b]
        for a in range(5):
            logw[k] += 0.5 * old[a] * (c[a] + q[a])
            for b in range(5):
                x[k, a] += N[a, b] * q[b]
                P[k, a, b] = 0.5 * (N[a, b] + N[b, a])
                logw[k] += 0.5 * q[a] * N[a, b] * q[b]
        logw[k] -= 0.5 * logdet
