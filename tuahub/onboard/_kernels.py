"""Compiled inner loops of the offset filter (``bayes_step``) and of the object fusion (``cv_predict``, ``cv_update``).

``bayes_step`` does the whole update of :class:`tuahub.onboard.offset_filter.OffsetFilter` for one remote
sample. Everything is compiled with numba when numba is installed and runs as plain Python
otherwise (same numbers, far slower).
"""
from __future__ import annotations

import math

import numpy as np

try:
    from numba import njit
except ImportError:  # pragma: no cover - exercised only without numba

    def njit(*args, **kwargs):
        return args[0] if args and callable(args[0]) else (lambda f: f)


LOG2PI = math.log(2 * math.pi)
RELOCK = 0.8  # running outlier share above which gain and bias are re-initialised


@njit(cache=True)
def _lookup(t, x, ig, q):
    """Value and running integral of a piecewise-linear signal at time q (held at the ends)."""
    n = t.shape[0]
    if q <= t[0]:
        return x[0], ig[0] + (q - t[0]) * x[0]
    if q >= t[n - 1]:
        return x[n - 1], ig[n - 1] + (q - t[n - 1]) * x[n - 1]
    lo, hi = 0, n - 1
    while hi - lo > 1:
        mid = (lo + hi) >> 1
        if t[mid] <= q:
            lo = mid
        else:
            hi = mid
    u = q - t[lo]
    v = x[lo] + (x[hi] - x[lo]) * u / (t[hi] - t[lo])
    return v, ig[lo] + 0.5 * (x[lo] + v) * u


@njit(cache=True)
def box(t, x, ig, tau, width):
    """Box mean of width ``width`` centred at tau, and its slope."""
    xa, ia = _lookup(t, x, ig, tau - 0.5 * width)
    xb, ib = _lookup(t, x, ig, tau + 0.5 * width)
    return (ib - ia) / width, (xb - xa) / width


@njit(cache=True)
def init_cells(t, x, ig, centres, m, P, logw, stamp, y, support, noise, gain, gain_std, rate_std, sc, cell, keep_offset):
    """Initialise gain, bias and drift from one sample. ``keep_offset`` re-locks them without touching the offset."""
    n = centres.shape[0]
    for i in range(n):
        d, pd = (m[i, 3], P[i, 3, 3]) if keep_offset else (0.0, 0.25 * cell**2)
        v, _ = box(t, x, ig, stamp - centres[i] - d, support)
        m[i, 0], m[i, 1], m[i, 2], m[i, 3] = gain, y - gain * v, 0.0, d
        P[i, :, :] = 0.0
        P[i, 0, 0] = gain_std**2
        # b starts from y itself, so its error is tied to the error of the gain
        P[i, 0, 1] = P[i, 1, 0] = -v * gain_std**2
        P[i, 1, 1] = (noise * sc[i]) ** 2 + (v * gain_std) ** 2
        P[i, 2, 2] = rate_std**2
        P[i, 3, 3] = pd
        if not keep_offset:
            logw[i] = -math.log(n)


@njit(cache=True)
def reopen_cells(centres, m, P, logw, h, cell, per_scale):
    """With probability h the offset jumped anywhere in range: merge a fresh prior into each cell."""
    n = centres.shape[0]
    # the nuisances survive a clock step, so the fresh prior keeps their pooled posterior
    m0, P0 = np.zeros(4), np.zeros((4, 4))
    for i in range(n):
        w = math.exp(logw[i])
        for a in range(3):
            m0[a] += w * m[i, a]
    for i in range(n):
        w = math.exp(logw[i])
        for a in range(3):
            for c in range(3):
                P0[a, c] += w * (P[i, a, c] + (m[i, a] - m0[a]) * (m[i, c] - m0[c]))
    P0[3, 3] = 0.25 * cell**2
    d = np.zeros(4)
    for i in range(n):
        if i % per_scale == 0:  # a clock step says nothing about the noise level, so mass stays within its scale
            mass = 0.0
            for j in range(i, i + per_scale):
                mass += math.exp(logw[j])
        add = h * mass / per_scale
        new = (1 - h) * math.exp(logw[i]) + add + 1e-300
        r = add / new
        for a in range(4):
            d[a] = m0[a] - m[i, a]
        for a in range(4):
            for c in range(4):
                P[i, a, c] = (1 - r) * P[i, a, c] + r * P0[a, c] + r * (1 - r) * d[a] * d[c]
        for a in range(4):
            m[i, a] += r * d[a]
        logw[i] = math.log(new)


@njit(cache=True)
def shift_cells(centres, m, P, logw, prob, size, cell, per_scale):
    """The clock may have moved: with probability ``prob[q]`` the offset is now larger by ``size[q]``.

    Each cell is copied to where the step would take it and merged with what is there. An
    uncertain step thus leaves two peaks, and the next samples decide between them.
    """
    n, stay = centres.shape[0], 1.0
    for q in range(prob.shape[0]):
        stay -= prob[q]
    stay = max(stay, 1e-6)
    W, M, C = np.zeros(n), np.zeros((n, 4)), np.zeros((n, 4, 4))
    x = np.zeros(4)
    for i in range(n):
        lo = i - i % per_scale
        for q in range(-1, prob.shape[0]):
            w = math.exp(logw[i]) * (stay if q < 0 else prob[q]) + (1e-300 if q < 0 else 0.0)
            mu = centres[i] + m[i, 3] + (0.0 if q < 0 else size[q])
            k = i if q < 0 else lo + int(round((mu - centres[lo]) / cell))
            if k < lo or k >= lo + per_scale:
                continue  # leaves the range that is searched
            x[:] = m[i]
            x[3] = mu - centres[k]
            W[k] += w
            for a in range(4):
                M[k, a] += w * x[a]
                for c in range(4):
                    C[k, a, c] += w * (P[i, a, c] + x[a] * x[c])
    tot = W.sum()
    for k in range(n):
        for a in range(4):
            m[k, a] = M[k, a] / W[k]
        for a in range(4):
            for c in range(4):
                P[k, a, c] = C[k, a, c] / W[k] - m[k, a] * m[k, c]
        logw[k] = math.log(W[k] / tot)


@njit(cache=True)
def truncate_below(centres, m, P, logw, floor):
    """Offsets smaller than ``floor`` are impossible. Each cell keeps the share of it that respects the bound.

    The motion evidence is not touched, so the ratio used by the step detector stays a ratio of
    proper densities.
    """
    tot = 0.0
    for i in range(centres.shape[0]):
        z = (centres[i] + m[i, 3] - floor) / math.sqrt(P[i, 3, 3] + 1e-6)
        logw[i] += math.log(0.5 * math.erfc(-z / math.sqrt(2.0)) + 1e-12)
        tot += math.exp(logw[i])
    for i in range(centres.shape[0]):
        logw[i] -= math.log(tot)


@njit(cache=True)
def bayes_step(t, x, ig, centres, m, P, logw, stamp, y, dt, support, noise, walk, rate_walk, h, drift_var, p_out, k_out, sc, cell,
               per_scale, jit2):
    """Predict and update every cell with one remote sample.

    ``jit2`` is the variance of this sample's own timing error. It acts as extra noise where the
    signal is steep: a sample can never say more about the offset than its own jitter allows.
    Returns the log predictive density and the probability that the sample was an outlier.
    """
    n = centres.shape[0]
    if h > 0:
        reopen_cells(centres, m, P, logw, h, cell, per_scale)
    lin, lout = math.log1p(-p_out), math.log(p_out) if p_out > 0 else -np.inf
    q11 = walk * walk * dt + rate_walk * rate_walk * dt**3 / 3
    q12, q22 = rate_walk * rate_walk * dt * dt / 2, rate_walk * rate_walk * dt
    a, out = np.zeros(4), np.zeros(n)
    top = -np.inf
    for i in range(n):
        # predict: b <- b + c dt
        m[i, 1] += m[i, 2] * dt
        for c in range(4):
            P[i, 1, c] += dt * P[i, 2, c]
        for c in range(4):
            P[i, c, 1] += dt * P[i, c, 2]
        c2 = sc[i] * sc[i]
        P[i, 1, 1] += c2 * q11
        P[i, 1, 2] += c2 * q12
        P[i, 2, 1] += c2 * q12
        P[i, 2, 2] += c2 * q22
        P[i, 3, 3] += drift_var * dt
        # update with H = [x, 1, 0, -g dx]
        v, dv = box(t, x, ig, stamp - centres[i] - m[i, 3], support)
        h0, h3 = v, -m[i, 0] * dv
        for r in range(4):
            a[r] = P[i, r, 0] * h0 + P[i, r, 1] + P[i, r, 3] * h3
        S = h0 * a[0] + a[1] + h3 * a[3] + c2 * noise * noise + h3 * h3 * jit2
        nu = y - (m[i, 0] * v + m[i, 1])
        z2 = nu * nu / S
        # Gaussian inlier + Cauchy outlier: a proper density whose heavy tail makes far outliers nearly neutral
        base = -0.5 * (LOG2PI + math.log(S))
        l1 = lin + base - 0.5 * z2
        l2 = lout - math.log(math.pi * k_out) - 0.5 * math.log(S) - math.log1p(z2 / (k_out * k_out))
        big = max(l1, l2)
        l = big + math.log(math.exp(l1 - big) + math.exp(l2 - big))
        beta = math.exp(l1 - l)
        out[i] = 1.0 - beta
        shrink = (beta * S - beta * (1 - beta) * nu * nu) / (S * S)
        for r in range(4):
            m[i, r] += beta * nu * a[r] / S
            for c in range(4):
                P[i, r, c] -= shrink * a[r] * a[c]
        logw[i] += l
        top = max(top, logw[i])
    tot = 0.0
    for i in range(n):
        tot += math.exp(logw[i] - top)
    lp = top + math.log(tot)
    p = 0.0
    for i in range(n):
        logw[i] -= lp
        p += math.exp(logw[i]) * out[i]
    return lp, p


@njit(cache=True)
def summarise(centres, m, P, logw, cell):
    mean = 0.0
    for i in range(centres.shape[0]):
        mean += math.exp(logw[i]) * (centres[i] + m[i, 3])
    var = mass = 0.0
    for i in range(centres.shape[0]):
        w, d = math.exp(logw[i]), centres[i] + m[i, 3] - mean
        var += w * (P[i, 3, 3] + d * d)
        if abs(d) <= cell:
            mass += w
    return mean, math.sqrt(max(var, 0.0)), mass


@njit(cache=True)
def run_filter(t, x, ig, s, y, centres, support, noise, walk, rate_walk, gain, gain_std, rate_std, rate, drift_var, p_out, k_out, sc,
        cell, per_scale):
    """Offline pass over a whole recording. Returns [stamp, mean, std, mass, log predictive] per sample."""
    n = centres.shape[0]
    m, P, logw = np.zeros((n, 4)), np.zeros((n, 4, 4)), np.zeros(n)
    out = np.zeros((s.shape[0], 5))
    bad = 0.0
    for k in range(s.shape[0]):
        lp = 0.0
        if k == 0:
            init_cells(t, x, ig, centres, m, P, logw, s[0], y[0], support, noise, gain, gain_std, rate_std, sc, cell, False)
        else:
            dt = max(0.0, s[k] - s[k - 1])
            h = -math.expm1(-rate * dt)
            lp, p = bayes_step(t, x, ig, centres, m, P, logw, s[k], y[k], dt, support, noise, walk, rate_walk, h, drift_var,
                               p_out, k_out, sc, cell, per_scale, 0.0)
            bad = 0.8 * bad + 0.2 * p
            if bad > RELOCK:  # after scoring, so the evidence stays a proper density
                init_cells(t, x, ig, centres, m, P, logw, s[k], y[k], support, noise, gain, gain_std, rate_std, sc, cell, True)
                bad = 0.0
        mu, sd, mass = summarise(centres, m, P, logw, cell)
        out[k, 0], out[k, 1], out[k, 2], out[k, 3], out[k, 4] = s[k], mu, sd, mass, lp
    return out


@njit(cache=True)
def blend(mu_a, sd_a, mu_b, sd_b, log_odds):
    """Mean and std of a two-part mixture; ``log_odds`` favours b."""
    w = 1.0 / (1.0 + math.exp(-log_odds)) if log_odds > -700 else 0.0
    mu = mu_a + w * (mu_b - mu_a)
    return mu, math.sqrt((1 - w) * (sd_a**2 + (mu_a - mu) ** 2) + w * (sd_b**2 + (mu_b - mu) ** 2))


@njit(cache=True)
def run_filter_pair(t, x, ig, s, y, centres, support, noise, walk, rate_walk, gain, gain_std, rate_std, rate, drift_var, p_out,
             k_out, sc, cell, per_scale, temper, warmup, arl_s, blend_rate, jit2, floor, move_at, move_p, move_x):
    """Offline form of ``AlignmentTracker``. Returns [stamp, offset, std, alarm, log L, incoherence].

    ``floor`` is the smallest possible offset at each sample (-inf: not known). ``move_*`` lists
    possible clock steps: before which sample, with what probability, by how much.
    """
    n = centres.shape[0]
    ma, Pa, wa = np.zeros((n, 4)), np.zeros((n, 4, 4)), np.zeros(n)
    mb, Pb, wb = np.zeros((n, 4)), np.zeros((n, 4, 4)), np.zeros(n)
    out = np.zeros((s.shape[0], 6))
    ba = bb = 0.0
    log_r = -np.inf
    j = 0
    for k in range(s.shape[0]):
        log_l, alarm = 0.0, 0.0
        i = j
        while j < move_at.shape[0] and move_at[j] <= k:
            j += 1
        if j > i and k > 0:
            shift_cells(centres, ma, Pa, wa, move_p[i:j], move_x[i:j], cell, per_scale)
            shift_cells(centres, mb, Pb, wb, move_p[i:j], move_x[i:j], cell, per_scale)
        if k > 0 and floor[k] > -np.inf:
            truncate_below(centres, ma, Pa, wa, floor[k])
            truncate_below(centres, mb, Pb, wb, floor[k])
        if k == 0:
            init_cells(t, x, ig, centres, ma, Pa, wa, s[0], y[0], support, noise, gain, gain_std, rate_std, sc, cell, False)
            init_cells(t, x, ig, centres, mb, Pb, wb, s[0], y[0], support, noise, gain, gain_std, rate_std, sc, cell, False)
        else:
            dt = max(0.0, s[k] - s[k - 1])
            la, p = bayes_step(t, x, ig, centres, ma, Pa, wa, s[k], y[k], dt, support, noise, walk, rate_walk, 0.0,
                               drift_var, p_out, k_out, sc, cell, per_scale, jit2[k])
            lb, q = bayes_step(t, x, ig, centres, mb, Pb, wb, s[k], y[k], dt, support, noise, walk, rate_walk,
                               -math.expm1(-rate * dt), drift_var, p_out, k_out, sc, cell, per_scale, jit2[k])
            ba, bb = 0.8 * ba + 0.2 * p, 0.8 * bb + 0.2 * q
            log_l = lb - la
            out[k, 5] = ba
            if ba > RELOCK:
                init_cells(t, x, ig, centres, ma, Pa, wa, s[k], y[k], support, noise, gain, gain_std, rate_std, sc, cell, True)
                ba = 0.0
            if bb > RELOCK:
                init_cells(t, x, ig, centres, mb, Pb, wb, s[k], y[k], support, noise, gain, gain_std, rate_std, sc, cell, True)
                bb = 0.0
            if s[k] - s[0] > warmup:
                log_r = (math.log1p(math.exp(log_r)) if log_r < 30 else log_r) + temper * log_l
                if log_r >= math.log(arl_s / max(dt, 1e-3)):
                    alarm, log_r = 1.0, -np.inf
                    ma[:], Pa[:], wa[:] = mb, Pb, wb
                    ba = bb
        mu, sd, _ = summarise(centres, ma, Pa, wa, cell)
        if blend_rate > 0 and k > 0 and log_r > -np.inf:
            mu2, sd2, _ = summarise(centres, mb, Pb, wb, cell)
            mu, sd = blend(mu, sd, mu2, sd2, log_r + math.log(blend_rate * max(s[k] - s[k - 1], 1e-3)))
        out[k, 0], out[k, 1], out[k, 2], out[k, 3], out[k, 4] = s[k], mu, sd, alarm, log_l
    return out


@njit(cache=True)
def cv_predict(x, P, d, accel_var, tau):
    """Move the state of :class:`tuahub.DelayedFuser` by ``d`` seconds, forward or back."""
    n, c, a = x.shape[0], abs(d), math.exp(-abs(d) / tau)
    # an array, not variables: from 12 states on, Intel's MKL 2025.0 overwrites registers that may hold them (docs/07_hub.md, section 6)
    q = np.array([accel_var * c**3 / 3, accel_var * c**2 / 2, accel_var * c, 1 - a * a])
    F = np.eye(n)
    F[0, 2] = F[1, 3] = d
    for j in range(4, n):
        F[j, j] = a
    new = F @ P @ F.T
    for i in range(2):
        new[i, i] += q[0]
        new[i, i + 2] += q[1]
        new[i + 2, i] += q[1]
        new[i + 2, i + 2] += q[2]
    for j in range(4, n):
        new[j, j] += P[j, j] * q[3]  # stationary: the clock error keeps its variance
    return F @ x, new


@njit(cache=True)
def cv_update(x, P, z, R, frame_v, shared, own, j, consider):
    """Fuse one measurement whose capture time is uncertain. ``shared`` and ``own`` are timing variances, ``j`` the clock state.

    Captured ``err`` seconds before the corrected stamp says, so the position reads ``v * err`` short,
    with ``v`` the velocity relative to the car.
    """
    n, k = x.shape[0], z.shape[0]
    P, R, H = P.copy(), R.copy(), np.zeros((k, n))
    for i in range(k):
        H[i, i] = 1.0
    v = x[2:4] - frame_v
    white = own if consider else own + shared
    for a in range(2):
        for b in range(2):
            R[a, b] += (shared + own) * P[2 + a, 2 + b] + white * v[a] * v[b]  # first term: velocity is uncertain too
    if consider:
        if P[j, j] != shared:  # follow the clock filter: new doubt is unrelated to the old errors, new knowledge removes a part of them
            r = min(1.0, shared / P[j, j]) if P[j, j] > 0 else 0.0
            P[j, :] *= r
            P[:, j] *= r
            P[j, j] = shared
        H[0, j], H[1, j] = -v[0], -v[1]
    PH = P @ H.T
    K = np.linalg.solve(H @ PH + R, PH.T).T.copy()
    K[4:] = 0.0  # consider states are never corrected
    IKH = np.eye(n) - K @ H
    return x + K @ (z - H @ x), IKH @ P @ IKH.T + K @ R @ K.T
