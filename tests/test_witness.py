"""The witness on small worlds in which the answer is known."""
import numpy as np
import pytest

from tuahub import EgoObjectTracks, SharedObjectClock

VARIED = [(0, 0, 0, 0), (30, 8, 0, 0), (-10, -6, 12, 0), (40, 4, -11, 0), (15, 20, 0, 7), (5, -12, 0, 0)]  # x, y, vx, vy
ALIKE = [(0, 0, 10, 0), (30, 4, 10, 0), (-25, 0, 10, 0), (55, 4, 10, 0)]


def drive(objects=VARIED, clock=0.0, clock_step=0.0, slower=0.0, pose=(0.0, 0.0), pose_step=(0.0, 0.0), seed=0, seconds=30.0, blind=(99, 99), wander=0.06, **options):
    """Messages every 0.1 to 0.3 s, the change happens at half time. Returns the clock and one row per message."""
    rng = np.random.default_rng(seed)
    w = np.array(objects, float)
    at = lambda t: w[:, :2] + w[:, 2:] * t
    t = np.cumsum(rng.uniform(0.1, 0.3, int(seconds / 0.2)))
    late = t >= seconds / 2
    a = t + 0.05 + slower * late + rng.exponential(wander, len(t))
    s = t + clock + clock_step * late
    own, c, k, rows = EgoObjectTracks(), None, 0, []
    c = SharedObjectClock(own, **options)
    for i in np.argsort(a):
        while k * 0.1 + 0.1 <= a[i]:
            own.push(k * 0.1, np.arange(len(w)), at(k * 0.1) + rng.normal(0, 0.25, (len(w), 2)))
            k += 1
        shift = np.array(pose) + np.array(pose_step) * late[i]
        seen = at(t[i]) + shift + rng.normal(0, 0.3, (len(w), 2))
        o = c.push(s[i], a[i], () if blind[0] <= t[i] < blind[1] else seen, origin=at(t[i])[0] + shift)
        rows.append((t[i], o.offset - (s[i] - t[i]), o.std, *(o.pose - shift), o.least_delay))
    return c, np.array(rows)


def after(rows, seconds=1.0, middle=15.0):
    return rows[rows[:, 0] >= middle + seconds]


def test_a_steady_source():
    c, r = drive(clock=0.12, pose=(0.6, -0.4))
    assert np.abs(r[30:, 1]).mean() < 0.015 and np.abs(r[30:, 3:5]).mean() < 0.12
    assert max(c.change_probabilities(3.0).values()) < 0.1


@pytest.mark.parametrize("what, change", [("clock", dict(clock_step=-0.1)), ("clock", dict(clock_step=0.1)), ("network", dict(slower=0.1)),
                                          ("position", dict(pose_step=(1.5, 0.0)))])
def test_it_tells_what_changed(what, change):
    for seed in range(4):
        c, r = drive(seed=seed, clock=0.03, **change)
        p = c.change_probabilities(14.0)
        assert p[what] > 0.8 and sum(p.values()) - p[what] < 0.3, (seed, p)
        assert np.abs(after(r, 2.0)[:, 1]).mean() < 0.02


def test_it_learns_the_smallest_delay():
    _, r = drive(least_delay=(0.15, 0.05))  # in truth 0.05
    assert abs(r[-1, 5] - 0.05) < 0.02 and np.abs(r[-20:, 1]).mean() < 0.02


def test_each_witness_covers_the_blind_spot_of_the_other():
    """All objects move alike: a clock 100 ms back and a position 1 m ahead give the same reports. Only the arrival times differ."""
    clock, position = dict(clock_step=-0.1), dict(pose_step=(1.0, 0.0))
    alone = [drive(ALIKE, use_arrivals=False, **k)[0].change_probabilities(14.0)["clock"] for k in (clock, position)]
    assert abs(alone[0] - alone[1]) < 0.1
    both = [drive(ALIKE, **k)[0].change_probabilities(14.0) for k in (clock, position)]
    assert both[0]["clock"] > 0.9 and both[1]["position"] > 0.9 and both[1]["clock"] < 0.1


def test_clock_and_delay_do_not_creep_away_together():
    for seed in range(4):
        _, r = drive(ALIKE, seed=seed, seconds=60.0)
        assert np.abs(r[-30:, 1]).mean() < 0.04 and abs(r[-1, 5] - 0.05) < 0.04


def test_arrivals_settle_it_if_objects_move_alike():
    for seed in range(4):
        c, r = drive(ALIKE, seed=seed, clock_step=-0.1)
        assert c.change_probabilities(14.0)["clock"] > 0.8 and np.abs(after(r, 2.0)[:, 1]).mean() < 0.04


def test_the_place_is_right_even_if_the_reason_is_open():
    c, _ = drive(ALIKE, clock_step=-0.1, use_arrivals=False)
    p, C = c.correct_position((10.0, 0.0), (10.0, 0.0))
    # the object is reported at 10 m, 0.1 s old by its stamp; at the time stamp - offset it was here
    truth = 10.0 - 10.0 * (c.now().offset + 0.1)
    assert abs(p[0] - truth) < 0.4 and np.sqrt(C[0, 0]) < 0.35


def test_a_gap_without_shared_objects_is_bridged():
    _, r = drive(clock=0.12, blind=(16.0, 26.0))
    q = r[(r[:, 0] > 17) & (r[:, 0] < 26)]
    assert np.abs(q[:, 1]).mean() < 0.02


def test_without_objects_it_works_on_arrival_times():
    _, r = drive(clock=0.12, use_objects=False)
    assert np.abs(r[60:, 1]).mean() < 0.03


def test_own_tracks_follow_a_moving_object():
    own = EgoObjectTracks()
    for k in range(20):
        own.push(0.1 * k, [7, 9], [[3.0 * 0.1 * k, 1.0], [0.0, -2.0]])
    ids, p, v, *_ = own.at(1.23)
    assert list(ids) == [7, 9] and np.allclose(p, [[3.69, 1.0], [0.0, -2.0]]) and np.allclose(v, [[3.0, 0.0], [0.0, 0.0]], atol=1e-9)
    assert len(own.at(5.0)[0]) == 0


def test_own_tracks_know_their_errors():
    """Variance of position and velocity and their covariance, against 4000 repetitions. The newest scan is at the moment asked for."""
    rng, own = np.random.default_rng(0), EgoObjectTracks(bend=0.0)
    n, t = 4000, np.arange(0, 2.01, 0.1)
    for k in t:
        own.push(k, np.arange(n), np.c_[8.0 * k + rng.normal(0, 0.25, n), rng.normal(0, 0.25, n)])
    _, p, v, pvar, vvar, link = own.at(2.0)
    e, f = p[:, 0] - 16.0, v[:, 0] - 8.0
    assert np.var(e) == pytest.approx(pvar[0], rel=0.1) and np.var(f) == pytest.approx(vvar[0], rel=0.1)
    assert np.mean(e * f) == pytest.approx(link[0], rel=0.1) and link[0] > 0.01


def test_a_wrong_pair_is_not_followed():
    """The own car does not see the sender but the car beside it, which then drives away."""
    rng, own = np.random.default_rng(3), EgoObjectTracks()
    c = SharedObjectClock(own)
    for k in range(200):
        t = 0.1 * k
        beside = [8.0 * t, 2.5 + 0.02 * k]
        own.push(t, [4, 5], np.array([beside, [40.0, -5.0]]) + rng.normal(0, 0.25, (2, 2)))
        if k > 5 and k % 2 == 0:
            o = c.push(t - 0.1, t - 0.05, np.array([[8.0 * (t - 0.1), 0.0], [40.0, -5.0]]) + rng.normal(0, 0.1, (2, 2)), origin=(8.0 * (t - 0.1), 0.0))
    assert np.abs(o.pose).max() < 0.4 and abs(o.offset) < 0.03 and max(c.change_probabilities(0.5).values()) < 0.2


def test_nothing_arrives_before_it_was_measured():
    """Messages that arrive 70 ms before their stamp, no objects, and hardly any belief about the delay: the clock must be at least that far ahead."""
    c = SharedObjectClock(least_delay=(0.05, 0.05))
    for k in range(100):
        o = c.push(0.1 * k + 0.12, 0.1 * k + 0.05)
    assert o.least_delay > 0 and o.offset > 0.07 and abs(o.offset - 0.12) < 2 * o.std


def test_the_bound_against_random_draws():
    from tuahub.remote._kernels import enforce_causality

    rng = np.random.default_rng(0)
    A = rng.normal(0, 0.05, (5, 5))
    x, P = np.array([[0.1, -0.03, 1.0, 0.0, 0.0]]), (A @ A.T)[None]
    s = rng.multivariate_normal(x[0], P[0], 400000)
    s = s[s[:, 1] >= 0]
    y, Q, logw = enforce_causality(x, P, np.zeros(1))
    assert np.allclose(y[0], s.mean(0), atol=2e-3) and np.allclose(Q[0], np.cov(s.T), atol=2e-4) and np.exp(logw[0]) == pytest.approx(len(s) / 400000, abs=3e-3)
