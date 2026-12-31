"""Messages that come seconds late: the simulated delays, the limits of the hub, and the option ``Source(late=...)``."""
import dataclasses
from datetime import datetime, timezone

import numpy as np
import pytest

import tuahub.hub
from evaluation import run_hub as H
from evaluation import run_long_delay as L
from tuahub import SCALES, Hub, Message, Source, unwrap_cam_time


def test_the_ways_in_which_a_message_is_late():
    t = np.arange(0, 40, 0.1)
    a, late = t + 0.1, lambda way, d: L.later(t, t + 0.1, way, d, 20.0, np.random.default_rng(0))
    np.testing.assert_allclose(late(L.ALWAYS, 3.0), a + 3)
    np.testing.assert_allclose(late(L.SUDDEN, 3.0), a + 3 * (t >= 20))
    np.testing.assert_allclose(late(L.BEHIND, 3.0), a)  # here the clock is wrong, not the network
    x = late(L.VARIES, 3.0) - a
    assert x.min() > 0 and x.mean() == pytest.approx(3.0, rel=0.1) and 0.5 < np.mean((x > 1.5) & (x < 4.5)) < 0.8
    x = late(L.LOST, 3.0)
    held = (a >= 20) & (a < 23)
    assert not ((x >= 20) & (x < 23)).any() and (np.diff(x[held]) > 0).all() and x[held].max() < 23.1  # silence, then all of them in order
    np.testing.assert_allclose(x[~held], a[~held])
    assert (L.later(t, a, L.LOST, 3.0, 20.0, None) >= t).all()


def test_the_short_time_of_a_cam_is_only_right_for_half_a_minute():
    t = datetime(2026, 12, 25, 12, tzinfo=timezone.utc).timestamp()
    ms = round((t - SCALES["etsi"](0)) * 1e3) % 65536
    age = lambda d: t + d - unwrap_cam_time(ms, t + d)
    assert [age(d) for d in (0.1, 5.0, 32.7)] == pytest.approx([0.1, 5.0, 32.7], abs=1e-3)
    assert age(33.0) == pytest.approx(33.0 - 65.536, abs=1e-3)  # looks as if it came from the future
    assert age(70.0) == pytest.approx(70.0 - 65.536, abs=1e-3)  # looks as if it was 4.5 s old


def answers(hub, delay=0.0, behind=0.0, T=30.0, since=0.0, objects=np.inf, others=()):
    """(arrival, answer, true clock error) per message. Two objects on different ways, seen by both cars; messages at 5 Hz, own LiDAR at 10 Hz.

    ``delay`` and ``behind``: seconds, from ``since`` on, or functions of the time. ``objects``: until when they are reported.
    ``others``: messages of other senders in between.
    """
    rng = np.random.default_rng(3)
    v = np.array([[9.0, 0.0], [-1.0, 7.0]])
    place, at = lambda t: np.array([[-60.0, 4.0], [20.0, -90.0]]) + v * t, lambda x, t: x(t) if callable(x) else x * (t >= since)
    rows = [(t + 0.1, Message("lidar", t + 0.1, t, xy=place(t) + rng.normal(0, 0.1, (2, 2)), ids=np.arange(2)), None) for t in np.arange(0, T, 0.1).tolist()]
    for t in np.arange(0.03, T, 0.2).tolist():
        a = t + 0.05 + at(delay, t) + rng.exponential(0.05)
        seen = dict(xy=place(t) + rng.normal(0, 0.2, (2, 2)), velocity=v + rng.normal(0, 0.2, (2, 2)), std=np.full(2, 0.3), origin=np.zeros(2))
        rows.append((a, Message("other car", a, t - at(behind, t), **(seen if t < objects else {})), -at(behind, t)))
    got = [(a, hub.push(m), truth) for a, m, truth in sorted([*rows, *((m.arrival, m, None) for m in others)], key=lambda r: r[0]) if a < T]
    return [x for x in got if x[2] is not None]


def errors(hub, delay=0.0, behind=0.0, T=30.0, since=0.0, last=None, **more):
    """Clock errors in the last 10 s, or with ``last``: (time, error)."""
    e = np.array([(a, abs(g.offset - truth) if g is not None else np.nan) for a, g, truth in answers(hub, delay, behind, T, since, **more) if a > T - (last or 10)])
    return e if last else e[:, 1]


def option(late=10.0):
    return Hub({"lidar": Source("reference")}, remote=Source(late=late))


def test_the_hub_takes_three_seconds_of_delay_for_another_time_scale():
    make = L.HUBS[L.AS_IS]
    assert np.median(errors(make())) < 0.02
    assert np.median(errors(make(), delay=5.0)) == pytest.approx(5.0, abs=0.2)  # the limit that docs/08 describes
    assert np.median(errors(make(), behind=5.0)) < 0.05  # that is what the rule is for


def test_a_delay_that_stays_is_found_out_too_late():
    """The hub is right at first. After 10 s of late messages it moves the time scale, and is wrong by the whole delay."""
    e = errors(L.HUBS[L.AS_IS](), delay=5.0, T=50.0, since=15.0, last=30.0)
    late = e[(e[:, 0] > 20)]
    assert np.median(late[late[:, 0] < 29, 1]) < 1.0 and np.median(late[late[:, 0] > 32, 1]) == pytest.approx(5.0, abs=0.2)
    for hub in (L.OtherSettings(), option()):
        assert np.median(errors(hub, delay=5.0, T=50.0, since=15.0, last=30.0)[:, 1]) < 0.05


def test_other_numbers_alone_cannot_tell_a_slow_message_from_a_clock_that_is_behind():
    before = dict(tuahub.hub.LATE)
    assert np.median(errors(L.OtherSettings())) < 0.02
    assert np.median(errors(L.OtherSettings(), delay=5.0)) < 0.05
    assert np.median(errors(L.OtherSettings(), behind=5.0)) > 1.0
    assert tuahub.hub.LATE == before  # the shared limit is only changed while a message is handled


# ---- the option ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("what", [dict(), dict(delay=5.0), dict(behind=5.0), dict(behind=3.0, since=12.0), dict(delay=3.0, since=12.0), dict(delay=1.0), dict(behind=1.0)])
def test_with_late_the_hub_finds_out_which_one_it_is(what):
    e = errors(option(), **what)
    assert np.isfinite(e).all() and np.median(e) < 0.02 and e.max() < 0.1


def test_a_clock_that_is_behind_and_then_a_slow_network():
    got = [(abs(g.offset + 3.0), g.std) for a, g, _ in answers(option(), behind=3.0, delay=lambda t: 2.0 * (t > 12)) if a > 15]
    assert max(e for e, _ in got) < 0.1 and np.median([s for _, s in got]) < 0.05


def test_a_small_change_of_the_delay_is_judged_as_without_late():
    """The objects end when the messages become 0.1 s slower. If only changes by seconds were expected, a clock would seem much more likely."""
    p = []
    for hub in (L.HUBS[L.AS_IS](), option()):
        answers(hub, delay=0.1, since=12.0, objects=12.0, T=20.0)
        p.append(hub.cause("other car", within=8.5)["clock"])
    assert p[1] == pytest.approx(p[0], abs=0.05)


def test_without_objects_the_stamp_is_believed_and_the_doubt_is_reported():
    got = answers(option(), delay=5.0, objects=0)
    assert all(g.offset == 0.0 and g.witness == "stamp" and g.std > 1.0 for _, g, _ in got)
    usual = [g for _, g, _ in answers(option(), objects=0)]
    assert all(g.offset == 0.0 for g in usual) and np.median([g.std for g in usual]) < 0.2
    assert np.median(errors(option(), behind=5.0, objects=0)) == pytest.approx(5.0)  # the price: nothing can tell
    assert np.median(errors(L.HUBS[L.AS_IS](), delay=5.0, objects=0)) > 4.0  # without the option the slow one is wrong


@pytest.mark.parametrize("objects", [np.inf, 0])
def test_a_device_that_counts_from_its_start_is_treated_as_without_late(objects):
    usual = Source(delay=(0.05, 0.02))
    e = [errors(Hub({"lidar": Source("reference")}, remote=s), behind=1.7e9, objects=objects) for s in (usual, dataclasses.replace(usual, late=10.0))]
    assert np.median(e[0]) < 0.1
    np.testing.assert_array_equal(*e)


def test_a_clock_that_is_set_right_is_believed_again_at_once():
    got = answers(option(), behind=lambda t: 4.0 * (t < 20))
    assert max(abs(g.offset - truth) for a, g, truth in got if a > 10) < 0.1


@pytest.mark.parametrize("what,cause", [(dict(behind=4.0), "clock"), (dict(delay=4.0), "network")])
def test_with_late_the_hub_names_the_cause(what, cause):
    hub, said = option(), []
    push = hub.push
    hub.push = lambda m: [push(m), said.append((m.arrival - what.get("delay", 0.0), hub.cause("other car")))][0]
    answers(hub, since=15.0, **what)
    assert max(c[cause] for a, c in said if 15 < a < 17) > 0.6
    assert all(max(c.values(), default=0.0) < 0.5 for a, c in said if 5 < a < 15 or a > 20)


@pytest.mark.parametrize("what", [dict(delay=5.0), dict(behind=5.0)])
def test_an_object_without_a_position_does_no_harm(what):
    """One in every own scan and one in every message. The latter moves like a real one."""
    hub, add = option(), lambda x, row: None if x is None else np.vstack([x, row])
    push = hub.push
    hub.push = lambda m: push(dataclasses.replace(m, xy=add(m.xy, [np.nan, np.nan]), velocity=add(m.velocity, [9.0, 0.0]), ids=None if m.ids is None else np.arange(3), std=None))
    got = [g for a, g, _ in answers(hub, **what) if a > 20]
    assert max(abs(g.offset + what.get("behind", 0.0)) for g in got) < 0.1 and max(g.std for g in got) < 0.1


def test_late_is_off_by_default_and_does_not_touch_the_others():
    assert Source().late is None and Hub().tracks.history == 3.0 and option(12.0).tracks.history > 12.0
    slow = [Message("slow car", t + 4.1, t, xy=np.array([[9.0 * t - 60, 4.0]]), velocity=np.array([[9.0, 0.0]])) for t in np.arange(0.03, 25, 0.2).tolist()]
    alone, both = L.HUBS[L.AS_IS](), Hub({"lidar": Source("reference"), "slow *": Source(late=10.0)}, remote=H.VEHICLE)
    want, got = ([(g.offset, g.std) for _, g, _ in answers(hub, others=x)] for hub, x in ((alone, ()), (both, slow)))
    assert want == got and abs(both.clocks["slow car"].offset) < 0.05


@pytest.mark.parametrize("bad", [dict(kind="own", late=5.0), dict(kind="reference", late=5.0), dict(late=0.0), dict(late=-1.0), dict(model=H.CAMERA, late=5.0)])
def test_late_is_refused_where_it_has_no_meaning(bad):
    with pytest.raises(ValueError, match="late"):
        Source(**bad)


def test_a_known_delay_of_seconds_is_no_problem_for_the_own_sensors():
    rate = lambda t: 0.2 * np.sin(0.8 * t) + 0.1 * np.sin(2.1 * t)
    rng, wrong = np.random.default_rng(1), 0.06
    rows = [Message("gyro", t, t, value=rate(t)) for t in np.arange(0, 30, 0.01).tolist()]
    rows += [Message("camera", t + 2.03 + rng.exponential(0.01), t + wrong, value=rate(t) + rng.normal(0, 0.003)) for t in np.arange(0.02, 27, 0.08).tolist()]
    e = {}
    for told in (0.03, 2.03):
        hub = Hub({"gyro": Source("reference"), "camera": Source("own", H.CAMERA, reference="gyro", delay=(told, 0.02))})
        got = [(m, hub.push(m)) for m in sorted(rows, key=lambda m: m.arrival)]
        e[told] = [abs(x.offset - wrong) for m, x in got if m.source == "camera" and m.arrival > 20 and x is not None]
    assert len(e[2.03]) > 50 and np.median(e[2.03]) < 0.01
    assert not e[0.03] or np.median(e[0.03]) > 0.3
