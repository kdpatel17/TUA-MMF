"""The hub on small worlds in which every capture time is known."""
import math

import numpy as np
import pytest

from tuahub import AlignmentTracker, DelayedFuser, Hub, NetworkPath, Message, ObjectFuser, EgoObjectTracks, PairModel, RemoteClock, Source, StampMonitor, SharedObjectClock

CAMERA = PairModel(noise=0.003, bias_walk=0.003, support_s=0.02)
SOURCES = {"gyro": Source("reference"), "pose": Source("pose"), "camera": Source("own", CAMERA, delay=(0.05, 0.02)), "camera/objects": Source("own", clock="camera")}
OBJECTS = np.array([(0, 0, 0, 0), (30, 8, 0, 0), (-10, -6, 12, 0), (40, 4, -11, 0), (15, 20, 0, 7), (5, -12, 0, 0), (-60, 9, 13, 0)], float)
turn = lambda t: 0.2 * np.sin(0.8 * t) + 0.1 * np.sin(2.1 * t)  # yaw rate of the car
yaw = lambda t: 0.25 * (1 - np.cos(0.8 * t)) + 0.1 / 2.1 * (1 - np.cos(2.1 * t))
place = lambda t: OBJECTS[:, :2] + OBJECTS[:, 2:] * t
car = lambda t: np.array([8.0 * t - 40.0, -3.0])


def traffic(seconds=30.0, camera=0.0, clock=0.0, step=0.0, slower=0.0, in_car=False, seed=0, others=0, name="van"):
    """(message, true capture time) in the order of receipt. The change at the van happens at half time."""
    rng, out = np.random.default_rng(seed), []
    for t in np.arange(0, seconds, 0.01):
        out.append((Message("gyro", t, t, value=turn(t)), t))
        out.append((Message("pose", t, t, value=yaw(t), origin=car(t)), t))
    for t in np.arange(0.02, seconds, 0.08):
        a = t + 0.04 + rng.exponential(0.01)
        out.append((Message("camera", a, t + camera, value=turn(t) + rng.normal(0, 0.003)), t))
        seen = place(t) + rng.normal(0, 0.25, (len(OBJECTS), 2))
        if in_car:
            c, s = math.cos(yaw(t)), math.sin(yaw(t))
            seen = (seen - car(t)) @ np.array([[c, -s], [s, c]])
        out.append((Message("camera/objects", a + 0.03, t + camera, xy=seen, ids=np.arange(len(OBJECTS)), in_car=in_car, std=np.full(len(OBJECTS), 0.25)), t))
    for t in np.cumsum(rng.uniform(0.1, 0.3, int(seconds / 0.2))):
        late = t >= seconds / 2
        a, k = t + 0.05 + rng.exponential(0.06) + slower * late, [0, 1, 2, 3, 6]
        out.append((Message(name, a, t + clock + step * late, xy=place(t)[k] + rng.normal(0, 0.3, (5, 2)), velocity=OBJECTS[k, 2:], std=np.full(5, 0.3), origin=place(t)[0]), t))
    for q in range(others):
        for t in np.cumsum(rng.uniform(0.1, 0.5, int(seconds / 0.3))):
            out.append((Message(f"bus {q}", t + 0.04 + rng.exponential(0.06) + slower * (t >= seconds / 2), t + 0.02 * q), t))
    return sorted((x for x in out if x[0].arrival < seconds), key=lambda x: x[0].arrival)


def errors(hub, messages, source="van"):
    """Rows: arrival, error of the offset, claimed std."""
    out = []
    for m, t in messages:
        a = hub.push(m)
        if m.source == source and a is not None:
            out.append((m.arrival, a.offset - (m.stamp - t), a.std))
    return np.array(out)


late = lambda x, after: 1e3 * np.abs(x[x[:, 0] > after, 1]).mean()


def test_the_hub_gives_what_the_classes_give():
    hub, cam, tracks = Hub(SOURCES), AlignmentTracker(CAMERA, stamps=StampMonitor(), delay=(0.05, 0.02)), EgoObjectTracks()
    van, bus, doubt, n = SharedObjectClock(tracks), RemoteClock(None, (0.05, 0.05)), 0.0, 0
    for m, _ in traffic(20.0, camera=0.1, clock=0.03, step=-0.1, others=1):
        got = hub.push(m)
        if m.source == "gyro":
            cam.push_reference(m.stamp, m.value)
        elif m.source.startswith("camera"):
            if m.xy is None:
                cam.push_remote(m.stamp, m.value, m.arrival)
            want = cam.now()
            offset, std = (want.offset, want.std) if want is not None else (m.stamp - m.arrival + 0.05, 0.02)  # first seconds: the usual delay
            assert (got.offset, got.std, got.witness) == (offset, std, "motion" if want is not None else "delay")
            if m.xy is not None and std < 0.05:
                tracks.push(m.stamp - offset, m.ids, m.xy)
                doubt = std**2
        elif m.source == "van":
            want = van.push(m.stamp, m.arrival, m.xy, m.origin, m.velocity, m.std)
            assert (got.offset, got.std) == (want.offset, math.sqrt(want.std**2 + doubt))
            for i in range(len(m.xy)):
                z, C = van.correct_position(m.xy[i], m.velocity[i])
                np.testing.assert_allclose(got.xy[i], z, atol=1e-9)
                np.testing.assert_allclose(got.cov[i], C + doubt * np.outer(m.velocity[i], m.velocity[i]), atol=1e-9)
            n += 1
        elif m.source.startswith("bus"):
            bus.push_remote(m.stamp, math.nan, m.arrival)
            assert (got.offset, got.std) == (bus.now().offset, bus.now().std)
            n += 1
    assert n > 100


def test_an_error_of_the_own_clock_does_not_reach_the_others():
    messages = traffic(camera=0.12, clock=0.04)
    trusted = {**SOURCES, "camera": Source("own", CAMERA, lag=0.12)}  # as if nobody had noticed the 120 ms
    assert late(errors(Hub(SOURCES), messages), 10) < 12 and late(errors(Hub(trusted), messages), 10) > 80


def test_a_known_lag_of_the_pair_is_taken_out():
    signal = [(Message(m.source, m.arrival, m.stamp, value=turn(m.stamp - 0.02)) if m.source == "camera" else m, t) for m, t in traffic(20.0)]  # the image shows 20 ms old motion
    lag = {**SOURCES, "camera": Source("own", CAMERA, lag=0.02)}
    e = [np.median(errors(Hub(s), signal, "camera")[100:, 1]) for s in (SOURCES, lag)]
    assert e[0] == pytest.approx(0.02, abs=0.004) and abs(e[1]) < 0.004


def test_objects_seen_from_the_car_are_placed_at_the_right_time():
    hub, gap = Hub(SOURCES), []
    for m, t in traffic(20.0, camera=0.12, in_car=True):
        a = hub.push(m)
        if m.source == "camera/objects" and m.arrival > 8:
            gap.append(a.xy - place(t))
            arm = place(t) - car(t)
            np.testing.assert_allclose(a.carrier, np.array([8.0, 0.0]) + turn(t) * np.column_stack([-arm[:, 1], arm[:, 0]]), atol=1.0)  # the car turns below the object
    assert np.abs(np.mean(gap, 0)).max() < 0.15  # trusted stamps would be off by about a metre


def test_an_own_sensor_that_only_sends_objects():
    """The own camera corrects itself with the gyro, a second one that has no motion signal follows the objects of the first."""
    messages = traffic(camera=0.05, clock=0.15, name="side camera")
    e = errors(Hub({**SOURCES, "side camera": Source("own", delay=(0.05, 0.03))}), messages, "side camera")
    assert late(e, 10) < 12


@pytest.mark.parametrize("in_car, close", [(True, True), (False, False)])
def test_parked_cars_are_enough_seen_from_a_moving_car(in_car, close):
    """A smart camera that only sends objects, and all objects stand still. Seen from the car they move, on the map they do not."""
    hub, rng, rows, parked = Hub({"lidar": Source("reference"), "pose": Source("pose"), "smart camera": Source("own", delay=(0.05, 0.05))}), np.random.default_rng(0), [], np.array([[30, 6], [55, -8], [80, 7], [10, -9.0]])
    for t in np.arange(0, 12, 0.02):
        rows.append((t, Message("pose", t, t, value=yaw(t), origin=car(t)), t))
    for name, first, late_, wrong in (("lidar", 0.0, 0.05, 0.0), ("smart camera", 0.03, 0.12, 0.09)):
        for t in np.arange(first, 11.8, 0.1):
            c, s = math.cos(yaw(t)), math.sin(yaw(t))
            seen = (parked - car(t)) @ np.array([[c, -s], [s, c]]) if in_car else parked
            rows.append((t + late_, Message(name, t + late_, t + wrong, xy=seen + rng.normal(0, 0.15, seen.shape), ids=np.arange(4), in_car=in_car, std=np.full(4, 0.15)), t))
    e = [a.offset - 0.09 for _, m, t in sorted(rows, key=lambda x: x[0]) for a in [hub.push(m)] if m.source == "smart camera" and t > 6]
    assert (np.abs(e).mean() < 0.012) == close
    if in_car:
        assert hub.clocks["smart camera"].filter.now().std < 0.02


@pytest.mark.parametrize("change, cause", [(dict(step=-0.1), "clock"), (dict(slower=0.1), "network")])
def test_shared_objects_name_the_cause(change, cause):
    hub = Hub(SOURCES)
    e = errors(hub, [x for x in traffic(clock=0.03, **change) if x[0].arrival < 19.0])
    p = hub.cause("van", 4.5)
    assert p[cause] > 0.9 and p["position"] < 0.1 and late(e, 17.5) < 15


@pytest.mark.parametrize("change, clock", [(dict(back=0.1), True), (dict(slower=0.1), False)])
def test_other_senders_tell_a_clock_from_the_network(change, clock):
    """No objects, only stamps. Alone, the first sender cannot know. With two others on the same link it can."""
    said = {}
    for link in (None, "5G"):
        rng, hub, rows = np.random.default_rng(3), Hub(remote=Source(link=link)), []
        for q in range(3):
            for t in np.cumsum(rng.uniform(0.1, 0.5, 200)):
                late_ = t >= 30
                rows.append((t + 0.05 + rng.lognormal(math.log(0.06), 0.7) + change.get("slower", 0) * late_, q, t - change.get("back", 0) * (late_ and q == 0), t))
        for a, q, s, t in sorted(rows):
            m = hub.push(Message(f"bus {q}", a, s))
            if q == 0 and 40 < t < 50:
                said.setdefault(link, []).append((hub.cause("bus 0").get("clock", np.nan), abs(m.offset - (s - t))))
    alone, together = (np.nanmean(said[k], 0) for k in (None, "5G"))
    assert alone[0] == pytest.approx(0.25) and (together[0] > 0.7 if clock else together[0] < 0.05)
    assert together[1] < 0.75 * alone[1]


def test_link_without_others_knows_nothing_new():
    link = NetworkPath()
    for k in range(60):
        link.observe("a", 0.1 * k, 0.1 * k + 0.05 + 0.1 * (k > 40))
    assert link.clock_step_probability("a", 0.1) == pytest.approx(0.25)


@pytest.mark.parametrize("zero", [-1.7e9, 5.0, -37.0])
def test_other_time_scales(zero):
    """Seconds since the start of the device, forgotten leap seconds: same accuracy as without."""
    shifted = [(Message(m.source, m.arrival, m.stamp + zero * (m.source in ("camera", "camera/objects", "van")), m.value, xy=m.xy, velocity=m.velocity, std=m.std, ids=m.ids, origin=m.origin), t)
               for m, t in traffic(20.0, camera=0.05, clock=0.03)]
    hub = Hub(SOURCES)
    assert late(errors(hub, shifted), 10) < 15 and hub.clocks["van"].zero == pytest.approx(zero, abs=0.4)


def test_a_clock_that_is_set_and_a_single_wrong_stamp():
    e, hub = [], Hub(SOURCES)
    for k, (m, t) in enumerate((m, t) for m, t in traffic(30.0) if True):
        if m.source == "van":
            zero = -7200.0 if t < 10 else 0.0  # it gets satellite time after 10 s
            stamp = 0.0 if 20 < t < 20.2 else m.stamp + zero
            a = hub.push(Message("van", m.arrival, stamp, xy=m.xy, velocity=m.velocity, std=m.std, origin=m.origin))
            if stamp and a is not None:
                e.append((t, a.offset - (stamp - t)))
        else:
            hub.push(m)
    e = np.array(e)
    calm = (np.abs(e[:, 0] - 10) > 3) & (e[:, 0] > 3)
    assert 1e3 * np.abs(e[calm, 1]).mean() < 25 and hub.clocks["van"].zero == pytest.approx(0.0, abs=0.4)


def test_a_jam_does_not_move_the_time_scale():
    hub, stuck = Hub(SOURCES), []
    for m, t in traffic(30.0, clock=0.03):
        if m.source == "van" and 14 < m.arrival < 19:
            stuck.append(m)
            continue
        while stuck and m.arrival >= 19:
            q = stuck.pop(0)
            assert hub.push(Message("van", 19.0, q.stamp, xy=q.xy, velocity=q.velocity, std=q.std, origin=q.origin)) is not None
        hub.push(m)
    assert hub.clocks["van"].zero == 0.0


def test_late_scans_of_a_second_own_sensor():
    """A slow own sensor whose scans come 0.3 s late must not disturb the tracks of the fast one."""
    hub = Hub({**SOURCES, "lidar": Source("own", CAMERA, delay=(0.3, 0.01))})
    rows, rng = [], np.random.default_rng(5)
    for t in np.arange(0.05, 20, 0.1):
        rows.append((Message("lidar", t + 0.3, t, value=turn(t), xy=place(t) + rng.normal(0, 0.2, (len(OBJECTS), 2)), ids=np.arange(len(OBJECTS)) + 50), t))
    e = errors(hub, sorted(traffic(20.0, clock=0.03) + rows, key=lambda x: x[0].arrival))
    assert np.all(np.diff(hub.tracks._t) >= 0) and late(e, 8) < 15


def test_old_senders_are_forgotten():
    hub = Hub(SOURCES, remote=Source(link="5G"), forget_s=30.0)
    for k in range(6000):
        hub.push(Message(f"station {k // 100}", 0.1 * k + 0.05, 0.1 * k))
    assert len([n for n in hub.clocks if n.startswith("station")]) < 15 and len(hub.links["5G"]._heard) < 15 and "camera" in hub.clocks


def test_a_motion_model_needs_to_know_its_reference():
    with pytest.raises(ValueError, match="reference"):
        Hub({"gyro": Source("reference"), "wheels": Source("reference"), "camera": Source("own", CAMERA)})
    with pytest.raises(ValueError, match="kind"):
        Source("friend")
    hub = Hub({"lidar": Source("reference")})
    assert hub.push(Message("lidar", 0.05, 0.0, xy=[[10.0, 0.0]], ids=[1], in_car=True)).xy is None  # nobody has said where the car is
    with pytest.raises(ValueError, match="pose"):
        hub.push(Message("van", 0.05, 0.0, xy=[[10.0, 0.0]]))


def test_a_remote_speed_is_compared_with_the_radar():
    """The own radar measures the speed of the bus, the bus reports it too. That finds the 50 ms by which the usual delay is wrong."""
    speed = lambda t: 10 + 3 * np.sin(0.5 * t) + 1.5 * np.sin(1.3 * t)
    model, e = PairModel(noise=0.08, bias_walk=0.01, support_s=0.05), {}
    for name, source in (("with", Source(model=model, reference="radar/{}", delay=(0.05, 0.05))), ("without", Source(delay=(0.05, 0.05)))):
        hub, rng, rows = Hub({"radar/*": Source("reference")}, remote=source), np.random.default_rng(1), []
        for t in np.arange(0, 60, 0.05):
            rows.append((t, Message("radar/bus", t, t, value=speed(t) + rng.normal(0, 0.1)), t))
        for t in np.cumsum(rng.uniform(0.05, 0.25, 380)):
            a = t + 0.1 + rng.exponential(0.03)
            rows.append((a, Message("bus", a, t - 0.1, value=speed(t) + rng.normal(0, 0.05)), t))
        e[name] = np.mean([abs(a.offset + 0.1) for _, m, t in sorted(rows, key=lambda x: x[0]) for a in [hub.push(m)] if a is not None and m.arrival > 30])
    assert e["with"] < 0.015 and e["without"] > 0.04


# ---- fusion --------------------------------------------------------------------------------------------------------
def test_fuser_for_changing_senders():
    """Seven senders one after the other, three slots: the same result as with a slot for each."""
    rng, few, many = np.random.default_rng(0), ObjectFuser(slots=3, history_s=1.0), DelayedFuser(7, history_s=1.0)
    hub = Hub()
    for k in range(350):
        t, q = 0.05 * k, k // 50
        a = hub.push(Message(f"station {q}", t + 0.05, t, xy=[[8 * t + rng.normal(0, 0.3), 2.0]], std=[0.3], origin=[0, 0]))
        few.add(a)
        many.add(t, a.xy[0], 0.09 * np.eye(2) + a.cov[0], q, a.offset, a.std, jitter_std=a.jitter_std)
        for x, y in zip(few.predict(t + 0.1), many.predict(t + 0.1)):
            np.testing.assert_allclose(x, y, atol=1e-5)
    assert len(few._slot) == 3


def test_more_than_seven_slots_are_refused():
    """The hub was scored with the ``DelayedFuser`` that was wrong from 8 sources on (docs/07_hub.md, section 6), so it keeps this limit."""
    from tuahub.onboard._kernels import cv_predict

    for slots in range(1, 8):
        P = np.diag([0.1, 0.1, 225.0, 225.0] + [0.001] * slots)
        np.testing.assert_allclose(cv_predict(np.zeros(4 + slots), P, 0.115, 4.0, 30.0)[1], cv_predict.py_func(np.zeros(4 + slots), P, 0.115, 4.0, 30.0)[1], atol=1e-12)
    with pytest.raises(ValueError, match="slots"):
        ObjectFuser(slots=8)


def test_a_hidden_object_ends_up_in_the_right_place():
    """Only the van sees object 6. Its clock goes back by 100 ms and its position is 1 m off."""
    error = {}
    for name in ("hub", "stamps trusted"):
        hub, f, e = Hub(SOURCES), ObjectFuser(slots=2), []
        for m, t in traffic(30.0, camera=0.05, clock=0.1, step=-0.1, seed=2):
            if m.source == "van":
                m = Message("van", m.arrival, m.stamp, xy=m.xy + [0.8, -0.6], velocity=m.velocity, std=m.std, origin=m.origin + [0.8, -0.6])
            a = hub.push(m)
            if m.source == "van":
                if name == "hub":
                    f.add(a, 4)
                else:
                    f.fuser.add(m.stamp, m.xy[4], 0.09 * np.eye(2))
                x, P = f.predict(m.arrival)
                e.append((m.arrival, *(x[:2] - place(m.arrival)[6]), np.sqrt(np.trace(P[:2, :2]))))
        e = np.array(e)[25:]
        error[name] = np.sqrt((e[:, 1:3] ** 2).sum(1).mean())
        if name == "hub":
            assert np.mean((e[:, 1:3] ** 2).sum(1) < 6 * e[:, 3] ** 2) > 0.9
    assert error["hub"] < 0.5 * error["stamps trusted"]
