"""Unit tests on synthetic signals with a known answer. Run: python -m pytest tests -q"""
import numpy as np
import pytest

from evaluation.baseline import lag_search
from evaluation.calibration import fit_pair, fit_slip
from tuahub import (AlignmentTracker, DelayedFuser, ReferenceSpeed, OffsetFilter, PairModel, SignalBuffer, SlipModel)
from tuahub.onboard._kernels import cv_predict

G = 9.81


def smooth(t, seed, scale=1.0, base=15.0):
    rng = np.random.default_rng(seed)
    w, p, a = rng.uniform(0.2, 1.8, 8), rng.uniform(0, 6.28, 8), rng.uniform(0.3, 1.0, 8)
    return base + scale * sum(ai * np.sin(wi * t + pi) for wi, pi, ai in zip(w, p, a))


def pair(seed=0, theta=0.12, skew=0.0, step=0.0, dur=60.0, noise=0.03, gain=1.05, bias=0.4, walk=0.0):
    rng = np.random.default_rng(seed)
    rt = np.arange(0, dur, 0.01)
    t = np.arange(1, dur - 1, 0.1)
    th = theta + skew * t + step * (t > dur / 2)
    y = gain * smooth(t, seed) + bias + rng.normal(0, noise, len(t)) + walk * np.sqrt(0.1) * np.cumsum(rng.normal(size=len(t)))
    return (rt, smooth(rt, seed), t + th, y), th


MD = PairModel(noise=0.03, bias_walk=0.005, support_s=0.01)


def test_buffer_box_mean_slope_and_bad_samples():
    b = SignalBuffer(horizon_s=5, rate_hint_hz=10)  # rate hint far too low: must grow, not lose data
    t = np.arange(0, 20, 0.001)
    for a in t:
        b.push(a, 3 * a)
    m, s = b.mean_and_slope(18.0, 0.5)
    assert m == pytest.approx(54.0) and s == pytest.approx(3.0)
    assert b.oldest <= t[-1] - 5
    assert not b.push(5.0, 1.0) and not b.push(21.0, np.nan) and b.dropped == 2


@pytest.mark.parametrize("theta", [-0.31, 0.0, 0.007, 0.12, 0.44])
def test_offset_found_anywhere_in_range_despite_gain_and_bias(theta):
    log, _ = pair(theta=theta)
    r = OffsetFilter(MD).run(*log)
    assert abs(r[-1, 1] - theta) < 0.004 and r[-1, 2] < 0.004


def test_offset_uncertainty_is_calibrated():
    z = []
    for s in range(60):
        log, _ = pair(seed=s, theta=0.12, dur=25, walk=0.05)
        r = OffsetFilter(PairModel(0.03, 0.05, support_s=0.01)).run(*log)
        z.append((r[-1, 1] - 0.12) / r[-1, 2])
    assert 0.6 < np.sqrt(np.mean(np.square(z))) < 1.4


def test_tracks_skew_and_step():
    log, th = pair(theta=0.05, skew=3e-4, step=0.1, dur=120)
    r = OffsetFilter(MD).run(*log)
    truth = np.interp(r[:, 0], log[2], th)
    after = r[:, 0] > 60 + 5
    assert np.abs(r[after, 1] - truth[after]).max() < 0.02


def test_streaming_equals_offline():
    log, _ = pair(dur=30)
    md = PairModel(0.03, 0.01, 0.02, 0.05, rate_std=0.05, block_s=0.3)
    f, out = OffsetFilter(md, horizon_s=100), []
    ev = sorted([(a, 0, b) for a, b in zip(log[0], log[1])] + [(a, 1, b) for a, b in zip(log[2], log[3])])
    for t, kind, v in ev:
        out += f.push_remote(t, v) if kind else f.push_reference(t, v)
    r = OffsetFilter(md).run(*log)
    n = min(len(r), len(out))
    assert n > 60 and len(r) - n <= 3
    assert np.allclose(r[:n, 1], [e.offset for e in out[:n]], atol=1e-9)
    assert np.allclose(r[:n, 2], [e.std for e in out[:n]], atol=1e-9)


def test_no_excitation_means_no_claim():
    rt = np.arange(0, 40, 0.01)
    t = np.arange(1, 39, 0.1)
    for x in (lambda s: 0 * s + 10, lambda s: 10 + 0.5 * s):  # parked / constant acceleration
        y = x(t) + np.random.default_rng(0).normal(0, 0.03, len(t))
        r = OffsetFilter(MD).run(rt, x(rt), t + 0.12, y)
        assert r[-1, 2] > 0.1


def test_outliers_have_bounded_influence():
    log, _ = pair()
    y = log[3].copy()
    y[::25] += 40.0
    r = OffsetFilter(MD).run(log[0], log[1], log[2], y)
    assert abs(r[-1, 1] - 0.12) < 0.006


def test_frozen_stream_is_noticed():
    log, _ = pair(dur=60)
    for freeze in (False, True):
        f = OffsetFilter(MD, horizon_s=100)
        for a, b in zip(log[0], log[1]):
            f.reference.push(a, b)
        y = np.where((log[2] > 30) & freeze, log[3][290], log[3])
        for s, v in zip(log[2][10:-10], y[10:-10]):
            f.update(s, v)
        assert (f.relocks > 0) == freeze


def test_fit_pair_recovers_noise_without_offset_labels():
    logs = [pair(seed=s, theta=t)[0] for s, t in enumerate((-0.2, 0.0, 0.3))]
    md, _ = fit_pair(logs, PairModel(noise=0.2, bias_walk=0.05, support_s=0.01))
    f = OffsetFilter(md, horizon_s=200)
    for a, b in zip(*logs[0][:2]):
        f.reference.push(a, b)
    for a, b in zip(logs[0][2][10:-10], logs[0][3][10:-10]):
        f.update(a, b)
    # the pair model is defined up to the noise level the filter picks per recording
    assert md.noise * f.noise_scale == pytest.approx(0.03, rel=0.2)


def test_slip_looks_like_a_delay_and_is_removed():
    t = np.arange(0, 120, 0.01)
    v = smooth(t, 3, scale=1.0, base=30.0)
    grade = 0.03 * np.sin(0.05 * t)
    f = np.gradient(v, t) + G * grade
    wheel = v * (1 + 0.0025 * f)
    rt, rv = t[100:-100:5], v[100:-100:5]
    lag, _, _ = lag_search(t, wheel, rt, rv)
    assert lag == pytest.approx(0.0025 * 30, abs=0.02)  # phantom offset, about 75 ms
    m, lead = fit_slip([(t, wheel, t, f, rt, rv)])
    assert m.kappa == pytest.approx(0.0025, rel=0.1) and abs(lead) < 0.005
    lag, _, _ = lag_search(t, m.correct(t, wheel, t, f), rt, rv)
    assert abs(lag) < 0.01


def test_streaming_anchor_equals_offline():
    t = np.arange(0, 20, 0.01)
    v = smooth(t, 5)
    f = np.gradient(v, t) + 0.2
    w = SlipModel(0.0022).correct(t, v, t, -f)
    a, out = ReferenceSpeed(SlipModel(0.0022), 3.0), []
    for i in range(len(t)):
        out += a.push_accel(t[i], f[i]) + a.push_wheel(t[i] + 0.003, w[i])
    out = np.array(out)
    rt, rv = ReferenceSpeed(SlipModel(0.0022), 3.0).run(t + 0.003, w, t, f)
    k = (rt > 5) & (rt < 15)
    assert np.allclose(np.interp(rt[k], out[:, 0], out[:, 1]), rv[k], atol=2e-3)


def test_tracker_quiet_without_step_and_fast_with_step():
    hits = 0
    for s in range(15):
        log, _ = pair(seed=s, dur=80)
        assert AlignmentTracker(MD).run(*log)[:, 3].sum() == 0
        log, th = pair(seed=s, dur=80, step=0.05)
        r = AlignmentTracker(MD).run(*log)
        al = r[r[:, 3] > 0, 0]
        hits += len(al) == 1 and 40 <= al[0] <= 55 and abs(r[-1, 1] - 0.17) < 0.01
    assert hits >= 13


def test_likelihood_ratio_has_mean_at_most_one():
    L = [np.exp(AlignmentTracker(MD).run(*pair(seed=100 + s, dur=40)[0])[20:, 4]) for s in range(40)]
    assert np.mean(np.concatenate(L)) < 1.02


def test_streaming_tracker_equals_offline():
    log, _ = pair(seed=2, dur=80, step=0.1)
    m, out = AlignmentTracker(MD, horizon_s=200), []
    ev = sorted([(a, 0, b) for a, b in zip(log[0], log[1])] + [(a, 1, b) for a, b in zip(log[2], log[3])])
    for t, kind, v in ev:
        out += m.push_remote(t, v) if kind else m.push_reference(t, v)
    r = AlignmentTracker(MD).run(*log)
    n = min(len(r), len(out))
    assert len(m.alarms) == 1 and n > 700
    assert np.allclose(r[:n, 1], [e.offset for e in out[:n]], atol=1e-6)
    assert np.array_equal(r[:n, 3] > 0, [e.alarm for e in out[:n]])


def test_fuser_late_data_equals_in_order():
    rng = np.random.default_rng(0)
    msgs = [(0.1 * k, np.array([k * 1.0, 0.5 * k]) + rng.normal(0, 0.1, 2), k % 2) for k in range(15)]
    R = np.eye(2) * 0.01
    a, b = DelayedFuser(2), DelayedFuser(2)
    for t, z, s in msgs:
        a.add(t, z, R, s, 0.0, 0.02)
    for i in [0, 2, 1, 4, 3, 6, 5, 8, 7, 9, 12, 10, 11, 14, 13]:
        t, z, s = msgs[i]
        b.add(t, z, R, s, 0.0, 0.02)
    xa, Pa = a.predict(1.5)
    xb, Pb = b.predict(1.5)
    assert np.allclose(xa, xb, atol=1e-6) and np.allclose(Pa, Pb, atol=1e-6)


@pytest.mark.parametrize("sources", range(17))
def test_compiled_prediction_equals_plain_python(sources):
    """From 8 sources on, the matrix library once put wrong numbers into the compiled version (docs/07_hub.md, section 6)."""
    rng, n = np.random.default_rng(sources), 4 + sources
    for d in (-1.0, -0.115, -0.01, 0.0, 0.01, 0.115, 1.0):
        A = rng.normal(size=(n, n))
        now = rng.normal(size=n), A @ A.T, d, 4.0, 30.0
        for fast, plain in zip(cv_predict(*now), cv_predict.py_func(*now)):
            np.testing.assert_allclose(fast, plain, atol=1e-9)


def test_consider_state_keeps_shared_clock_error_honest():
    def nees(consider):
        out = []
        for s in range(150):
            rng = np.random.default_rng(s)
            f, err = DelayedFuser(1, accel_std=0.5, consider=consider), rng.normal(0, 0.05)
            for k in range(60):
                t = 0.1 * k
                f.add(t, np.array([20 * (t - err), 0.0]) + rng.normal(0, 0.1, 2), np.eye(2) * 0.01, 0, 0.0, 0.05)
            x, P = f.predict(5.9)
            e = x[:2] - [20 * 5.9, 0]
            out.append(e @ np.linalg.solve(P[:2, :2], e))
        return np.mean(out)

    assert 1.4 < nees(True) < 2.7  # ideal is 2
    assert nees(False) > 4


def test_wrong_stamp_from_a_moving_car_misplaces_parked_objects():
    """Ego at 15 m/s, object parked: the clock error acts through the ego motion."""
    def nees(tell):
        out = []
        for s in range(150):
            rng = np.random.default_rng(s)
            f, err = DelayedFuser(1, accel_std=0.5), rng.normal(0, 0.05)
            for k in range(60):
                # detection seen at t - err, placed in the world with the ego pose of time t
                f.add(0.1 * k, np.array([15 * err, 0.0]) + rng.normal(0, 0.1, 2), np.eye(2) * 0.01, 0, 0.0, 0.05,
                      frame_velocity=(15.0, 0.0) if tell else (0.0, 0.0))
            x, P = f.predict(5.9)
            out.append(x[:2] @ np.linalg.solve(P[:2, :2], x[:2]))
        return np.mean(out)

    assert 1.4 < nees(True) < 2.7
    assert nees(False) > 10


def test_slip_fit_survives_a_late_reference():
    """A GNSS speed that is 160 ms late must not leak into the slip constant."""
    t = np.arange(0, 120, 0.01)
    v = 20 + 5 * np.sin(0.35 * t) + 2 * np.sin(1.1 * t + 1)
    a = np.gradient(v, t)
    rt = np.arange(1, 118, 0.1)
    log = (t, v * (1 + 0.0022 * a), t, a, rt, np.interp(rt - 0.16, t, v))
    slip, lead = fit_slip([log])
    assert abs(slip.kappa - 0.0022) < 1e-4 and abs(lead - 0.16) < 0.003
