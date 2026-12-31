"""Add-ons for remote sources: messages at any rate, late, early or missing."""
import numpy as np
import pytest

from evaluation.silence import SendRule, use_silence
from tuahub import AlignmentTracker, ArrivalMonitor, PairModel, RemoteClock, causal_offset


def stream(seed=0, n=300, change=None, size=0.1, at=150):
    """Irregular messages: capture, stamp, arrival, in the order of receipt."""
    rng = np.random.default_rng(seed)
    t = np.cumsum(0.05 + rng.exponential(0.25, n))
    a, s = t + 0.04 + rng.lognormal(np.log(0.05), 0.7, n), t + rng.normal(0, 0.002, n)
    late = t >= t[at]
    if change == "clock":
        s = s + size * late
    if change == "network":
        a = a + size * late
    k = np.argsort(a)
    return t[k], s[k], a[k], t[at]


def run(monitor, s, a):
    return [r for x, y in zip(s, a) for r in monitor.push(x, y)]


def test_a_clock_that_jumps_ahead_is_recognised_without_a_rhythm():
    found = 0
    for seed in range(10):
        _, s, a, when = stream(seed, change="clock")
        m = ArrivalMonitor()
        run(m, s, a)
        hits = [c for c in m.changes if abs(c[0] - when) < 3 and abs(c[1] - 0.1) < 0.04 and c[2] > 0.9]
        found += len(hits) == 1
    assert found >= 9


def test_a_clock_that_jumps_back_is_not_told_from_a_slower_network():
    p = []
    for kind, size in (("clock", -0.15), ("network", 0.15)):
        _, s, a, when = stream(3, change=kind, size=size)
        m = ArrivalMonitor()
        run(m, s, a)
        c = [c for c in m.changes if abs(c[0] - when) < 4]
        assert len(c) == 1 and abs(c[0][1] + 0.15) < 0.05
        p.append(c[0][2])
    assert p[0] == pytest.approx(p[1], abs=0.05) and p[0] < 0.5


def test_false_changes_are_rare_and_reports_are_complete():
    changes = 0
    for seed in range(10):
        _, s, a, _ = stream(100 + seed)
        m = ArrivalMonitor()
        r = run(m, s, a)
        assert [x.index for x in r] == list(range(len(s) - m.lag))
        changes += len(m.changes)
    assert changes <= 3


def test_a_jam_that_is_released_is_no_clock_step():
    _, s, a, _ = stream(5)
    jam = (a > a[150]) & (a < a[150] + 1.5)
    a[jam] = a[150] + 1.5 + 0.002 * np.arange(jam.sum())
    m = ArrivalMonitor()
    run(m, s, a)
    assert not [c for c in m.changes if abs(c[0] - s[150]) < 4]


def test_the_monitor_works_inside_the_alignment_tracker():
    t, s, a, when = stream(1, change="clock")
    rng, speed = np.random.default_rng(2), lambda q: 15 + 3 * np.sin(0.5 * q) + 2 * np.sin(1.3 * q)
    tr = AlignmentTracker(PairModel(noise=0.12, bias_walk=0.01, support_s=0.05), stamps=ArrivalMonitor(), delay=(0.05, 0.02))
    q, err = 0.0, []
    for ti, si, ai in zip(t, s, a):
        while q + 0.05 <= ai:
            tr.push_reference(q, speed(q) + rng.normal(0, 0.1))
            q += 0.05
        tr.push_remote(si, speed(ti) + rng.normal(0, 0.05), ai)
        c = tr.now()
        if c is not None and ti > when + 5:
            err.append(c.offset - (si - ti))
    assert np.mean(np.abs(err)) < 0.02


def test_nothing_arrives_before_it_was_captured():
    assert causal_offset(0.1, 0.01, 10.0, 10.5) == pytest.approx((0.1, 0.01), abs=1.1e-3)  # far from the bound: unchanged
    x = np.arange(0.05, 2.5, 1e-4)
    for std in (0.05, 0.3):  # compared with the exact product of both densities, bound at 0.05
        w = np.exp(-0.5 * (x / std) ** 2 - (x - 0.05) / 0.1)
        mean = (w * x).sum() / w.sum()
        o, sd = causal_offset(0.0, std, 10.05, 10.0)
        assert o == pytest.approx(mean, abs=2e-3) and sd == pytest.approx(np.sqrt((w * (x - mean) ** 2).sum() / w.sum()), abs=2e-3)
    o, sd = causal_offset(0.0, 0.005, 10.2, 10.0, (0.05, 0.02))  # refuted: arrival and smallest delay are left
    assert o == pytest.approx(0.25) and sd == pytest.approx(0.02)


def follow_clock(change=None, offset=0.0, seed=1, size=0.1, **options):
    """Error of :class:`RemoteClock` per message, and the clock itself."""
    t, s, a, when = stream(seed, change=change, size=size)
    c, err = RemoteClock(**options), []
    for ti, si, ai in zip(t, s + offset, a):
        c.push_remote(si, np.nan, ai)
        err.append(c.now().offset - (si - ti))
    return np.array(err), t, when, c


def test_a_right_clock_is_left_alone_and_a_wrong_one_is_not():
    err, *_, c = follow_clock()
    assert np.abs(err[50:]).mean() < 0.006 and c.weights["right"] > 0.8
    for offset in (0.12, -0.12):  # the smallest delay is 40 ms here, 50 are assumed
        err, *_, c = follow_clock(offset=offset)
        assert np.abs(err[50:]).mean() < 0.025 and c.weights["right"] < 0.01


def test_a_clock_that_jumps_ahead_is_followed_and_messages_from_the_future_are_impossible():
    err, t, when, c = follow_clock("clock")
    assert np.abs(err[t > when + 3]).mean() < 0.03
    t, s, a, _ = stream(4, change="clock")
    c = RemoteClock()
    for si, ai in zip(s, a):
        c.push_remote(si, np.nan, ai)
        assert si - c.now().offset <= ai + 1e-9


def test_a_fall_leaves_two_explanations_open():
    _, _, _, c = follow_clock("network", offset=0.12, size=0.15)
    assert c.fallen > 0.1 and 0.1 < c.weights["back"] < 0.5 and c.now().std > 0.04


def test_silence_limits_the_speed_only_when_it_can_be_heard():
    x, P = np.array([1.0, 0, 3.0, 0]), np.diag([0.3, 0.3, 2.0, 2.0])
    sent = np.zeros(2), np.array([2.0, 0.0])
    y, Q = use_silence(x, P, *sent, 0.6)
    assert abs(y[2] - 2) < abs(x[2] - 2) and Q[2, 2] < P[2, 2] and np.linalg.eigvalsh(Q).min() > 0
    fast = np.array([12.0, 0, 20.0, 0])  # 12 m without a message: it was lost, the silence says nothing
    y, Q = use_silence(fast, P, np.zeros(2), np.array([20.0, 0.0]), 0.6)
    assert np.allclose(y, fast) and np.allclose(Q, P)
    y, _ = use_silence(x, P, *sent, 0.05)
    assert np.allclose(y, x)
    assert SendRule().position == 4.0
