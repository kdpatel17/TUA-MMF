"""Decoders, collectors, recordings and the service. The client libraries are the real ones, the servers are small local stand-ins."""
import asyncio
import json
import math
import threading
import time
from datetime import datetime, timezone

import msgpack
import numpy as np
import pytest

from brokers import KafkaBroker, MqttBroker, _Server
from tuahub import (SCALES, Aligned, Fields, Hub, Kafka, LocalFrame, Message, Mqtt, Recorder, Replay, Service, Source, WebSocket, cam_json, cpm_json,
                    unpack, pack, unwrap_cam_time)
from tuahub.collectors import Frame
from tuahub.decoders import validate

NOW = datetime(2026, 12, 25, 12, tzinfo=timezone.utc).timestamp()


# ---- formats -------------------------------------------------------------------------------------------------------
def test_time_scales():
    assert [SCALES[k](x) for k, x in (("s", NOW), ("ms", NOW * 1e3), ("us", NOW * 1e6), ("ns", int(NOW) * 10**9), ("iso", "2026-12-25T12:00:00Z"),
                                      ("iso", "2026-12-25T13:00:00+01:00"), ("iso", "2026-12-25T12:00:00"), ("ros", {"sec": int(NOW), "nanosec": 0}),
                                      ("tai", NOW + 37), ("gps", NOW - 315964800 + 18))] == pytest.approx([NOW] * 10, abs=1e-6)
    # ETSI's own example is 2007-01-01T00:00:00Z = 94,694,401,000 ms, with one leap second since 2004. Four more have come since then
    assert SCALES["etsi"](94694401000) == 1167609600 - 4


@pytest.mark.parametrize("wrong", [-30.0, -0.3, 0.0, 0.3, 30.0])
def test_the_short_time_of_a_cam(wrong):
    for t in NOW + np.linspace(0, 200, 57):
        ms = round((t + wrong - SCALES["etsi"](0)) * 1e3) % 65536
        assert unwrap_cam_time(ms, t + 0.05) == pytest.approx(t + wrong, abs=6e-4)


def test_any_layout():
    d = {"head": {"t": NOW * 1e3}, "id": 7, "v": 36.0, "seen": [{"p": [1.0, 2.0], "v": {"x": 3, "y": 4}, "n": 5}, {"p": [6.0, 7.0], "v": {"x": 8, "y": 9}, "n": 10}], "at": {"x": 11, "y": 12}}
    options = dict(source="bus {id}/{topic}", value="v", factor=1 / 3.6, objects="seen", xy=("p.0", "p.1"), velocity=("v.x", "v.y"), std=0.4, ids="n", origin=("at.x", "at.y"))
    for m in (Fields("head.t", "ms", **options)(json.dumps(d).encode(), 1.0, "line 5"), Fields("head.t", "ms", load=msgpack.unpackb, **options)(msgpack.packb(d), 1.0, "line 5")):
        assert (m.source, m.arrival, m.stamp, m.value, m.ids) == ("bus 7/line 5", 1.0, pytest.approx(NOW), pytest.approx(10.0), [5, 10])
        assert m.xy.tolist() == [[1, 2], [6, 7]] and m.velocity.tolist() == [[3, 4], [8, 9]] and m.std.tolist() == [0.4, 0.4] and m.origin.tolist() == [11, 12]
    assert Fields("t", objects="seen")(b'{"t": 1, "seen": []}', 0.0).xy.shape == (0, 2)
    with pytest.raises(KeyError):
        Fields("time")(b'{"t": 1}', 0.0)


def test_metres_on_the_ellipsoid():
    f = LocalFrame(45.0, 8.0)
    np.testing.assert_allclose(f(45.01, 8.01), [788.47, 1111.32], atol=0.02)  # one degree at 45°: 78,846.8 m and 111,131.7 m


def cam(integers, t, speed=10.0, heading=90.0):
    k = (1e7, 100, 10) if integers else (1, 1, 1)
    cast = (lambda x: int(round(x))) if integers else float
    return json.dumps({"header": {"stationID": 42}, "generationDeltaTime": round((t - SCALES["etsi"](0)) * 1e3) % 65536, "camParameters": {
        "basicContainer": {"referencePosition": {"latitude": cast(40.63 * k[0]), "longitude": cast(-8.65 * k[0])}},
        "highFrequencyContainer": {"basicVehicleContainerHighFrequency": {"heading": {"headingValue": cast(heading * k[2])}, "speed": {"speedValue": cast(speed * k[1])}}}}}).encode()


def cpm(integers, t, heading=90):
    k = (1e7, 100) if integers else (1, 1)
    cast = (lambda x: int(round(x))) if integers else float
    objects = [{"objectId": 1, "measurementDeltaTime": -100, "position": {"xCoordinate": {"value": cast(20 * k[1])}, "yCoordinate": {"value": cast(5 * k[1])}},
                "velocity": {"cartesianVelocity": {"xVelocity": {"value": cast(10 * k[1])}, "yVelocity": {"value": cast(-2 * k[1])}}}},
               {"objectId": 2, "measurementDeltaTime": 0, "position": {"xCoordinate": {"value": cast(k[1])}, "yCoordinate": {"value": cast(k[1])}}}]
    return json.dumps({"stationID": 42, "fields": {"payload": {"managementContainer": {"referenceTime": round((t - SCALES["etsi"](0)) * 1e3), "referencePosition": {
        "latitude": cast(40.63 * k[0]), "longitude": cast(-8.65 * k[0])}}, "cpmContainers": [
        {"containerId": 1, "containerData": {"orientationAngle": {"value": cast(heading * (10 if integers else 1))}}}, {"containerId": 5, "containerData": {"perceivedObjects": objects}}]}}}).encode()


@pytest.mark.parametrize("integers", [False, True])
def test_v2x_messages(integers):
    """Scaled values as in Vanetza-NAP and the integers of the standard give the same message, and one station has one name."""
    frame = LocalFrame(40.63, -8.66)
    a, b = cam_json(frame, std=0.5)(cam(integers, NOW), NOW + 0.05), cpm_json(frame)(cpm(integers, NOW), NOW + 0.08)
    assert a.source == b.source == "station 42" and a.stamp == pytest.approx(NOW, abs=6e-4) and b.stamp == pytest.approx(NOW, abs=6e-4)
    np.testing.assert_allclose(a.velocity, [[10.0, 0.0]], atol=1e-9)  # 90° is east
    np.testing.assert_allclose(b.xy - b.origin, [[21.0, 4.8]], atol=1e-6)  # moved on by 0.1 s; the object without velocity is left out
    for heading, there in ((90, [[10.0, -2.0]]), (0, [[2.0, 10.0]]), (180, [[-2.0, -10.0]])):  # 10 m/s forward and 2 m/s to the right
        np.testing.assert_allclose(cpm_json(frame, axes="vehicle")(cpm(integers, NOW, heading), NOW).velocity, there, atol=1e-6)
    assert a.value == pytest.approx(10.0) and a.std.tolist() == [0.5] and np.allclose(a.origin, b.origin)
    none = cam_json(frame)(cam(integers, NOW, speed=163.83, heading=360.1), NOW)
    assert none.velocity is None and math.isnan(none.value)


def test_messages_that_would_spoil_a_filter_are_refused():
    good = dict(source="a", arrival=1.0, stamp=1.0, xy=[[1.0, 2.0]], velocity=[[0.0, 0.0]], std=[0.3], ids=[4], origin=[0.0, 0.0])
    assert validate(Message(**good)).stamp == 1.0 and validate(Message("a", 1.0, 1.0)) and validate(Message("a", 1.0, 1.0, xy=np.empty((0, 2)), std=[]))
    for bad in (dict(stamp=math.nan), dict(xy=[[math.inf, 0.0]]), dict(velocity=[[0.0]]), dict(std=[0.0]), dict(std=[0.1, 0.2]), dict(origin=[1.0]), dict(ids=[1, 2]), dict(xy=np.zeros((2000, 2)))):
        with pytest.raises(ValueError):
            validate(Message(**{**good, **bad}))


def test_own_format_keeps_everything():
    m = Message("camera", 5.0, NOW, value=0.1, behind=0.02, count=3, xy=np.array([[1.0, 2.0]]), velocity=np.array([[3.0, 4.0]]), std=np.array([0.3]), ids=np.array([9]), origin=np.array([5.0, 6.0]), in_car=True)
    n = unpack(pack(m), 7.0)
    assert (n.source, n.arrival, n.stamp, n.value, n.behind, n.count, list(n.ids), n.in_car) == ("camera", 7.0, NOW, 0.1, 0.02, 3, [9], True)
    assert all(np.array_equal(getattr(m, k), getattr(n, k)) for k in ("xy", "velocity", "std", "origin"))
    assert unpack(pack(Message("bus", 1.0, 2.0)), 1.0).xy is None


# ---- collectors ------------------------------------------------------------------------------------------------------
class Listen:
    """A hub that only writes down what it gets, and is slow if asked to be."""

    def __init__(self, seconds=0.0):
        self.got, self.seconds = [], seconds

    def push(self, m):
        time.sleep(self.seconds)
        self.got.append(m)


def until(f, seconds=8.0):
    end = time.monotonic() + seconds
    while not f():
        assert time.monotonic() < end, "nothing came in time"
        time.sleep(0.005)


class WebSocketServer(_Server):
    def __init__(self):
        self.sockets, self.hello, self.paths = [], [], []
        super().__init__()
        self.close_plain, self.stopped = self.server, False
        from websockets.asyncio.server import serve

        async def talk(ws):
            self.paths.append((ws.request.path, ws.request.headers.get("Authorization")))
            self.sockets.append(ws)
            async for x in ws:
                self.hello.append(x)

        async def begin():
            return await serve(talk, "127.0.0.1", 0)

        self.web = asyncio.run_coroutine_threadsafe(begin(), self.loop).result(5)
        self.port = self.web.sockets[0].getsockname()[1]

    def send(self, x):
        asyncio.run_coroutine_threadsafe(self.sockets[-1].send(x), self.loop).result(5)

    def drop_all(self):
        for ws in self.sockets:
            self.call(ws.transport.abort)


SIMPLE = Fields("t", source="bus {n}")
line = lambda n: json.dumps({"t": time.time(), "n": n}).encode()


@pytest.fixture(autouse=True)
def short_waits(monkeypatch):
    import websockets.client as c

    monkeypatch.setattr(c, "BACKOFF_INITIAL_DELAY", 0.1)


def test_websocket_comes_back_after_a_break():
    with WebSocketServer() as server:
        url, hub = f"ws://user:secret@127.0.0.1:{server.port}/v2x?token=abc", Listen()
        c = WebSocket({url: SIMPLE}, hello="subscribe")
        assert list(c.decoders) == [f"ws://127.0.0.1:{server.port}/v2x"]  # nothing secret in logs and recordings
        with Service(hub, [c]) as s:
            until(lambda: server.hello == ["subscribe"])
            server.send(line(1))
            until(lambda: len(hub.got) == 1)
            server.drop_all()
            until(lambda: len(server.hello) == 2)
            server.send(line(2).decode())
            until(lambda: len(hub.got) == 2)
        assert [m.source for m in hub.got] == ["bus 1", "bus 2"] and all(-0.02 < m.arrival - m.stamp < 0.1 for m in hub.got) and s.lost == 0
        assert server.paths[0][0] == "/v2x?token=abc" and server.paths[0][1].startswith("Basic ")


def test_mqtt_comes_back_and_ignores_kept_messages():
    with MqttBroker(kept={"fleet/9/state": line(9)}) as broker:
        hub = Listen()
        with Service(hub, [Mqtt("127.0.0.1", {"fleet/+/state": SIMPLE}, port=broker.port)]):
            until(lambda: broker.filters)
            broker.call(broker.send, "fleet/1/state", line(1))
            broker.call(broker.send, "other", line(5))
            until(lambda: len(hub.got) == 1)
            broker.drop_all()
            until(lambda: not broker.filters)
            until(lambda: broker.filters)
            broker.call(broker.send, "fleet/2/state", line(2))
            until(lambda: len(hub.got) == 2)
        assert [m.source for m in hub.got] == ["bus 1", "bus 2"] and all(-0.02 < m.arrival - m.stamp < 0.1 for m in hub.got)


def test_kafka_reads_from_now_on():
    from kafka import KafkaProducer

    with KafkaBroker() as broker:
        address, hub = f"127.0.0.1:{broker.port}", Listen()
        producer = KafkaProducer(bootstrap_servers=address)
        producer.send("bus", line(0), partition=0).get(5)  # older than the consumer
        with Service(hub, [Kafka(address, {"bus": SIMPLE})]) as s:
            end = time.monotonic() + 8
            while not hub.got and time.monotonic() < end:  # the consumer starts somewhere in between
                producer.send("bus", line(1), partition=0).get(5)
                time.sleep(0.05)
            s.push(Message("gyro", s.clock(), s.clock(), value=0.3))
            until(lambda: any(m.source == "gyro" for m in hub.got))
        assert {m.source for m in hub.got} == {"bus 1", "gyro"} and all(-0.02 < m.arrival - m.stamp < 0.4 for m in hub.got)
        producer.close()


def test_a_wrong_address_is_reported():
    with pytest.raises(Exception):
        with Service(Listen(), [WebSocket({"http://127.0.0.1:1/x": SIMPLE})]):
            time.sleep(0.2)


def test_a_slow_hub_does_not_change_the_time_of_receipt():
    with MqttBroker() as broker:
        hub = Listen(0.02)
        with Service(hub, [Mqtt("127.0.0.1", {"#": SIMPLE}, port=broker.port)]):
            until(lambda: broker.filters)
            for k in range(60):
                broker.call(broker.send, "bus", line(k))
                time.sleep(0.004)
        late = [m.arrival - m.stamp for m in hub.got]
        assert len(late) == 60 and np.median(late) < 0.01 and late[-1] < 0.05  # answered up to a second later


# ---- service and recordings --------------------------------------------------------------------------------------------
def test_a_recording_gives_the_same_answers(tmp_path):
    """Own sensors and a bus, live from two threads. Afterwards the file alone."""
    from test_hub import SOURCES, traffic

    messages, live, again = traffic(6.0, camera=0.05, clock=0.03), [], []
    s = Service(Hub(SOURCES), out=live.append, record=Recorder(tmp_path / "drive.tua"), waiting=10**6)
    own = [m for m, _ in messages if m.source != "van"]
    with s:
        threads = [threading.Thread(target=lambda part=part: [s.push(m) for m in part]) for part in (own, [m for m, _ in messages if m.source == "van"])]
        [t.start() for t in threads], [t.join() for t in threads]
    Service(Hub(SOURCES), [Replay(tmp_path / "drive.tua")], out=again.append, waiting=50).start().join()
    assert len(live) > 150 and [(a.message.source, a.offset, a.std) for a in live] == [(a.message.source, a.offset, a.std) for a in again]
    assert all(np.array_equal(a.xy, b.xy) for a, b in zip(live, again) if a.xy is not None)
    with pytest.raises(FileExistsError):
        Recorder(tmp_path / "drive.tua")


def test_replay_at_the_original_pace(tmp_path):
    r = Recorder(tmp_path / "x")
    for k in range(5):
        r.write(Frame(100 + 0.1 * k, "bus", "bus", line(k)))
    r.close()
    hub, began = Listen(), time.monotonic()
    Service(hub, [Replay(tmp_path / "x", {"bus": SIMPLE}, speed=2.0)]).start().join()
    assert 0.19 < time.monotonic() - began < 0.6 and [m.arrival for m in hub.got] == pytest.approx([100, 100.1, 100.2, 100.3, 100.4])


def test_broken_messages_are_counted_and_the_rest_goes_on(tmp_path):
    r = Recorder(tmp_path / "x")
    for k, raw in enumerate((line(1), b"{", b"\xff\xfe", b'{"n": 1}', b'{"t": NaN, "n": 1}', b"[" * 100_000, line(2))):
        r.write(Frame(float(k), "bus", "bus", raw))
    r.close()
    hub = Listen()
    s = Service(hub, [Replay(tmp_path / "x", {"bus": SIMPLE})]).start()
    s.join()
    assert [m.source for m in hub.got] == ["bus 1", "bus 2"] and s.broken == {"bus": 5}


def test_a_full_inbox_drops_the_oldest():
    hub = Listen(0.01)
    with Service(hub, waiting=10) as s:
        for k in range(60):
            s.push(Message(f"bus {k}", 1.0 * k, 1.0 * k))
    assert s.lost + len(hub.got) == 60 and s.lost >= 40 and hub.got[-1].source == "bus 59"


def test_an_error_in_the_hub_is_not_swallowed():
    def out(a: Aligned):
        raise RuntimeError("disk full")

    s = Service(Hub({"bus": Source()}), out=out).start()
    s.push(Message("bus", 1.0, 1.0))
    with pytest.raises(RuntimeError, match="disk full"):
        s.close()


def test_hub_behind_a_live_socket():
    """The whole chain: three buses over one MQTT broker, one with a clock that is 80 ms fast."""
    with MqttBroker() as broker:
        got = []
        with Service(Hub(remote=Source(delay=(0.002, 0.002))), [Mqtt("127.0.0.1", {"bus/+": Fields("t", source="{topic}")}, port=broker.port)], out=got.append):
            until(lambda: broker.filters)
            for k in range(90):
                broker.call(broker.send, f"bus/{k % 3}", json.dumps({"t": time.time() + 0.08 * (k % 3 == 1)}).encode())
                time.sleep(0.005)
        last = {a.message.source: a.offset for a in got}
        assert last["bus/1"] == pytest.approx(0.08, abs=0.01) and abs(last["bus/0"]) < 0.01 and abs(last["bus/2"]) < 0.01
