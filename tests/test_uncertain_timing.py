"""Tests for the uncertainty-aware timing modules. Run: python -m pytest tests -q"""
import numpy as np
import pytest

from tuahub import AlignmentTracker, DelayedFuser, OffsetFilter, PairModel, StampMonitor
from tuahub.onboard import _kernels as kernel

T = 0.1


def messages(n=400, seed=0, jitter=0.002):
    """Capture time, stamp and arrival time of a 10 Hz sensor with one-sided transport delay."""
    rng = np.random.default_rng(seed)
    t = 5 + T * np.arange(n)
    delay = 0.05 + np.abs(rng.normal(0, 0.006, n)) + (rng.random(n) < 0.05) * rng.exponential(0.03, n)
    return t, t + rng.normal(0, jitter, n), np.maximum.accumulate(t + delay + 1e-6 * np.arange(n))


def p_step(r):
    return sum(p for p, _ in r.steps)


# ---- what the message sequence can tell ---------------------------------------
@pytest.mark.parametrize("size", [0.03, 0.07, 0.1, 0.2, -0.1, 5.0])
def test_arrival_times_prove_a_clock_step(size):
    _, s, a = messages()
    s[200:] += size
    r = StampMonitor().run(s, a)
    assert len(r) == len(s) and [q.index for q in r] == list(range(len(s)))
    found = [q for q in r if p_step(q) > 0.5]
    assert [q.index for q in found] == [200]
    assert p_step(found[0]) > 0.99 and found[0].steps[0][1] == pytest.approx(size, abs=0.01)


@pytest.mark.parametrize("arrivals", [False, True])
def test_lost_messages_and_spikes_are_not_steps(arrivals):
    _, s, a = messages()
    keep = np.r_[0:200, 202:400]
    r = StampMonitor().run(s[keep], a[keep] if arrivals else None)
    assert r[200].missing == pytest.approx(2, abs=0.05) and max(map(p_step, r)) < 0.05
    s[200] += 0.04
    r = StampMonitor().run(s, a if arrivals else None)
    assert max(map(p_step, r)) < 0.05 and r[200].time == pytest.approx(s[200] - 0.04, abs=0.006)


@pytest.mark.parametrize("skips", [False, True])
def test_slower_transport_is_not_a_clock_step(skips):
    """The delay rises for good, a message is lost, the delay comes back. The clock was right all the time.

    For a sensor that leaves out periods at will, "the delay fell" and "the clock stepped and one period less was
    left out" are about equally good stories. The monitor must not pretend to know.
    """
    _, s, a = messages(600)
    a[200:400] += 0.1
    a = np.maximum.accumulate(a + 1e-6 * np.arange(len(a)))
    keep = np.arange(len(s)) != 230
    if skips:  # like a camera that leaves out trigger ticks
        keep &= np.random.default_rng(1).random(len(s)) > 0.4
    r = StampMonitor().run(s[keep], a[keep])
    assert max(map(p_step, r)) < (0.5 if skips else 0.05)


def test_a_step_of_one_period_stays_an_open_question_without_arrival_times():
    _, s, _ = messages()
    s[200:] += T
    r = StampMonitor().run(s)
    assert r[200].missing > 0.9 and 1e-4 < p_step(r[200]) < 0.5  # "probably a lost message", but not certainly


def test_jitter_of_arrival_stamps_is_filtered_out():
    t, _, a = messages(1000)
    m = StampMonitor(arrival_stamped=True)
    r = m.run(a)
    raw, clean = a - t, np.array([q.time for q in r]) - t
    assert np.std(clean[20:]) < 0.25 * np.std(raw[20:])
    claimed = np.hypot(r[-1].jitter_std, m.wander_std)
    assert np.mean(np.abs(clean[20:] - np.median(clean)) < 2 * claimed) > 0.9


def test_monitor_stays_passive_without_a_rhythm():
    s = np.cumsum(np.random.default_rng(0).uniform(0.02, 0.2, 300))
    m = StampMonitor()
    r = m.run(s)
    assert not m.regular and len(r) == len(s)
    assert np.array_equal([q.time for q in r], s) and max(map(p_step, r)) == 0


def test_monitor_follows_a_change_of_rate():
    s = np.r_[np.arange(0, 20, 0.1), np.arange(20, 40, 0.05)]
    m = StampMonitor()
    r = m.run(s)
    assert m.regular and m.period_s == pytest.approx(0.05, abs=1e-4) and max(map(p_step, r)) < 0.5


# ---- both sources in one filter ------------------------------------------------
def test_shift_moves_exactly_the_stated_probability():
    f = OffsetFilter(PairModel(0.03, 0.01))
    f._m[:, 0], f._logw[:] = 1.0, -200.0
    f._logw[7], f._m[7, 3] = 0.0, 0.004
    before, *_ = kernel.summarise(f.centres, f._m, f._P, f._logw, f.cell_s)
    kernel.shift_cells(f.centres, f._m, f._P, f._logw, np.array([0.3]), np.array([0.113]), f.cell_s, f._cells)
    mean, std, _ = kernel.summarise(f.centres, f._m, f._P, f._logw, f.cell_s)
    assert mean == pytest.approx(before + 0.3 * 0.113, abs=1e-9)
    assert std == pytest.approx(0.113 * np.sqrt(0.3 * 0.7), abs=1e-9)


def drive(seed, size=0.0, lost=0, noise=0.03, dur=60.0):
    rng = np.random.default_rng(seed)
    w, ph, a = rng.uniform(0.2, 1.8, 8), rng.uniform(0, 6.28, 8), rng.uniform(0.3, 1.0, 8)
    x = lambda t: 15 + np.sin(np.multiply.outer(t, w) + ph) @ a
    rt = np.arange(0, dur + 8, 0.01)
    t, s, arr = messages(int(10 * dur), seed)
    y = 1.05 * x(t) + 0.4 + rng.normal(0, noise, len(t))
    th = 0.12 + size * (np.arange(len(t)) >= len(t) // 2)
    k = np.ones(len(t), bool)
    k[len(t) // 2 : len(t) // 2 + lost] = False
    return rt, x(rt), (t + 0)[k], (s + th)[k], y[k], arr[k], th[k]


MD = PairModel(0.03, 0.005, support_s=0.01, block_s=0.2)


def live(tracker, rt, rx, s, y, arr, use_arrivals=True):
    out, now = [], []
    for a, kind, i in sorted([(a, 0, i) for i, a in enumerate(rt)] + [(a, 1, i) for i, a in enumerate(arr)]):
        if kind:
            out += tracker.push_remote(s[i], y[i], arr[i] if use_arrivals else None)
            now.append(tracker.now())
        else:
            out += tracker.push_reference(rt[i], rx[i])
    return out, now


@pytest.mark.parametrize("size,arrivals", [(0.0, False), (0.1, False), (0.07, False), (0.1, True)])
def test_streaming_with_stamps_equals_offline(size, arrivals):
    rt, rx, _, s, y, arr, _ = drive(1, size, dur=40)
    out, _ = live(AlignmentTracker(MD, stamps=StampMonitor(), horizon_s=100), rt, rx, s, y, arr, arrivals)
    r = AlignmentTracker(MD, stamps=StampMonitor()).run(rt, rx, s, y, arr if arrivals else None)
    n = min(len(r), len(out))
    assert n > 100 and len(r) - n <= 3
    assert np.allclose(r[:n, 1], [e.offset for e in out[:n]], atol=1e-8)
    assert np.allclose(r[:n, 2], [e.std for e in out[:n]], atol=1e-8)


def test_motion_settles_what_the_stamps_cannot():
    for seed in range(3):
        for size, lost in ((T, 0), (0.0, 1)):  # same stamps, different truth
            rt, rx, t, s, y, _, th = drive(seed, size, lost)
            r = AlignmentTracker(MD, stamps=StampMonitor()).run(rt, rx, s, y)
            late = r[:, 0] > s[len(s) // 2] + 5
            assert np.abs(r[late, 1] - th[-1]).max() < 0.02


def test_offset_is_right_from_the_first_message_after_a_step():
    rt, rx, t, s, y, arr, th = drive(2, 0.1)
    tracker = AlignmentTracker(MD, stamps=StampMonitor(), horizon_s=10)
    _, now = live(tracker, rt, rx, s, y, arr)
    i = np.arange(len(s) // 2, len(s) // 2 + 60)
    e = np.array([now[k].offset - (s[k] - t[k]) for k in i])  # against the exact error of this very stamp
    sd = np.array([np.hypot(now[k].std, now[k].jitter_std) for k in i])
    assert np.abs(e).max() < 0.015 and np.mean(np.abs(e) < 2 * sd) > 0.85
    blind = AlignmentTracker(MD, horizon_s=10)
    _, old = live(blind, rt, rx, s, y, arr)
    assert abs(old[i[0]].offset - (s[i[0]] - t[i[0]])) > 0.08  # the motion alone needs seconds


def test_an_impossible_step_is_not_taken_over_without_proof():
    rt, rx, t, s, y, _, th = drive(0, 0.0)
    keep = np.r_[0:300, 308:600]
    s = s.copy()
    s[308:] += 0.004  # restarted after a gap at a slightly different phase
    tracker = AlignmentTracker(MD, stamps=StampMonitor())
    r = tracker.run(rt, rx, s[keep], y[keep])
    assert not tracker.steps and np.abs(r[r[:, 0] > 45, 1] - 0.12).max() < 0.02


# ---- nothing arrives before it was captured ----------------------------------------
def test_arrival_times_exclude_impossible_offsets():
    """A periodic manoeuvre fits two offsets equally well. One of them means that messages arrive before their capture."""
    rt = np.arange(0, 60, 0.01)
    x = lambda t: np.sin(4 * np.pi * t)  # repeats every 0.5 s, so 0.12 and -0.38 both lie in the +-0.5 s range
    t, md = np.arange(2, 58, 0.05), PairModel(0.05, 0.005, support_s=0.01)
    alone = []
    for seed in range(4):
        s, y = t + 0.12, x(t) + np.random.default_rng(seed).normal(0, 0.05, len(t))
        alone.append(AlignmentTracker(md).run(rt, x(rt), s, y)[-1, 1])
        bound = AlignmentTracker(md, stamps=StampMonitor()).run(rt, x(rt), s, y, t + 0.08)[-1]
        assert bound[1] == pytest.approx(0.12, abs=0.01) and bound[2] < 0.02
    assert min(alone) == pytest.approx(-0.38, abs=0.01)  # the motion alone picks one of the two by chance


@pytest.mark.parametrize("event", ["nothing", "clock step", "slower transport"])
def test_a_known_transport_delay_carries_a_sensor_without_motion(event):
    """Driving straight at constant speed shows no offset. The arrival times and the usual delay still do."""
    t, s, a = messages(600)
    s, truth = s + 0.12, np.full(len(s), 0.12)
    if event == "clock step":
        s[300:] += 0.1
        truth[300:] += 0.1
    if event == "slower transport":
        a[300:] += 0.1
    out = {}
    for delay in (None, (0.055, 0.015)):
        tr = AlignmentTracker(PairModel(noise=0.02, bias_walk=0.01, support_s=0.08), stamps=StampMonitor(), delay=delay)
        j, est = 0, []
        rt = np.arange(0, 70, 0.01)
        for i in range(len(s)):
            while rt[j] <= a[i]:
                tr.push_reference(rt[j], 20.0)
                j += 1
            tr.push_remote(s[i], 20.0 + 0.02 * np.sin(1.7 * i), a[i])
            est.append(tr.now())
        out[delay] = est
    known = out[0.055, 0.015]
    err = np.array([q.offset - x for q, x in zip(known[40:], truth[40:])])
    assert np.abs(err).max() < 0.02 and max(q.std for q in known[40:]) < 0.04
    assert out[None][-1].std > 3 * known[-1].std


def test_the_bound_does_not_bias_a_fast_link():
    rt, rx, t, s, y, _, th = drive(3, 0.0)
    r = AlignmentTracker(MD, stamps=StampMonitor()).run(rt, rx, s, y, t + 0.001)  # received 1 ms after capture
    free = AlignmentTracker(MD, stamps=StampMonitor()).run(rt, rx, s, y)
    assert np.abs(r[len(r) // 2:, 1] - free[len(r) // 2:, 1]).max() < 0.004


def test_a_known_delay_does_not_hide_older_data():
    """The data get 100 ms older inside the sensor. Stamps and arrivals look perfect, only the motion can tell."""
    rng = np.random.default_rng(3)
    motion = lambda q: 0.2 * np.sin(0.8 * q) + 0.12 * np.sin(2.1 * q)
    t, s, a = messages(600)
    tr = AlignmentTracker(PairModel(noise=0.003, bias_walk=0.003, support_s=0.08), stamps=StampMonitor(), delay=(0.055, 0.015))
    j, rt, est = 0, np.arange(0, 70, 0.01), []
    for i in range(len(s)):
        while rt[j] <= a[i]:
            tr.push_reference(rt[j], motion(rt[j]))
            j += 1
        tr.push_remote(s[i], motion(t[i] - (0.1 if i >= 300 else 0.0)) + rng.normal(0, 0.003), a[i])
        est.append(tr.now().offset if tr.now() else np.nan)
    assert np.nanmedian(est[100:300]) == pytest.approx(0.0, abs=0.005)
    assert np.median(est[400:]) == pytest.approx(0.1, abs=0.01)


def test_stamps_that_cannot_be_checked_are_not_called_exact():
    rng = np.random.default_rng(0)
    t = np.cumsum(rng.uniform(0.02, 0.12, 600))  # no rhythm
    arrival = np.maximum.accumulate(t + 0.05 + rng.normal(0, 0.003, 600))
    m = StampMonitor()
    r = m.run(t + rng.normal(0, 0.03, 600), arrival)
    assert not m.ready and np.median([q.jitter_std for q in r[50:]]) == pytest.approx(0.03, rel=0.25)


# ---- fusion and budget -----------------------------------------------------------
def test_new_doubt_about_a_clock_is_not_blamed_on_old_errors():
    """The clock becomes uncertain (0.25 s) after a good start: the camera must then hardly move the track."""
    f = DelayedFuser(2, accel_std=0.5)
    for a in np.arange(0, 4, 0.1):
        f.add(a, [10 * a, 0.0], 0.01 * np.eye(2), 0)
        f.add(a + 0.05, [10 * a + 0.5, 0.0], 0.01 * np.eye(2), 1, 0.0, 0.004)
    for a in np.arange(4, 6, 0.1):  # from here on the camera stamps are 0.25 s off, and the clock filter says so
        f.add(a, [10 * a, 0.0], 0.01 * np.eye(2), 0)
        f.add(a + 0.05, [10 * a + 0.5 - 2.5, 0.0], 0.01 * np.eye(2), 1, 0.0, 0.25)
    x, P = f.predict(6.0)
    assert abs(x[0] - 60.0) < 0.15 and np.linalg.eigvalsh(P).min() > 0


def test_own_jitter_is_priced_and_averages_out():
    """NEES must stay near 2 with jittered stamps, and be far too large when the jitter is ignored."""
    score = {0.0: [], 0.04: []}
    for seed in range(40):
        t = np.arange(0, 6, 0.05)
        for told in score:
            f = DelayedFuser(1, accel_std=0.5)
            q = np.random.default_rng(seed)
            for a in t:
                late = q.normal(0, 0.04)
                f.add(a, np.array([20 * (a - late), 0.0]) + q.normal(0, 0.05, 2), 0.0025 * np.eye(2), jitter_std=told)
            x, P = f.predict(t[-1])
            d = x[:2] - [20 * t[-1], 0]
            score[told].append(d @ np.linalg.solve(P[:2, :2], d))
    assert 1.0 < np.mean(score[0.04]) < 3.5 < 10 < np.mean(score[0.0])
