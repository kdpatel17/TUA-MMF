"""Collectors: receive raw messages from WebSocket, MQTT and Kafka, record them, and replay a recording.

Each collector notes the time of receipt first and does everything else later.

The time of receipt is a measurement here, not a detail: the arrival times are what bounds the clock of a sender. So it is
taken in the thread that reads the socket, on the clock of the car, before the message waits in any queue.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterable
from urllib.parse import urlsplit

from .messages import Message

log = logging.getLogger("tuahub")
Decoder = Callable[[bytes, float, str], "Message | Iterable[Message]"]


@dataclass(frozen=True, slots=True)
class Frame:
    arrival: float  # s, clock of the car
    stream: str  # which decoder reads it
    topic: str
    raw: bytes


class SteadyClock:
    """Unix time that never jumps: read once, then carried on by the monotonic clock.

    A correction of the computer's clock while driving would look like a jump of all other clocks. Own sensors on the same computer
    have to be stamped with this clock too. Windows needs Python 3.13 or newer, before that its monotonic clock has steps of 16 ms.
    """

    def __init__(self):
        self.zero = time.time() - time.monotonic()

    def __call__(self) -> float:
        return self.zero + time.monotonic()

    def of(self, monotonic: float) -> float:
        return self.zero + monotonic


class Collector:
    """Base: a thread that calls ``self.put(frame)``. ``decoders`` says for each stream how it is read."""

    waits = False  # only a recording waits until there is room

    def __init__(self, decoders: dict[str, Decoder]):
        self.decoders = dict(decoders)
        self.put: Callable[[Frame], None] | None = None
        self.clock: Callable[[], float] | None = None
        self.error: BaseException | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self, put, clock) -> None:
        self.put, self.clock = put, clock
        self._stop.clear()
        self._thread = threading.Thread(target=self._guard, name=f"tuahub {type(self).__name__}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.join()

    def join(self) -> None:
        if self._thread is not None:
            self._thread.join()

    def _guard(self) -> None:
        try:
            self._run()
        except BaseException as e:  # a wrong address or a refused login. The service reports it
            self.error = e
            log.exception("%s stopped", type(self).__name__)

    def _run(self) -> None:
        raise NotImplementedError


class WebSocket(Collector):
    """``WebSocket({"wss://host/objects": decoder})``. Connects again by itself. ``hello`` is sent after every connection, for example a subscription.

    ``options`` go to ``websockets.connect``, for example ``additional_headers`` with a token. The stream is named after the address without
    user and query, because those may hold secrets and the name is written into logs and recordings.
    """

    def __init__(self, decoders: dict[str, Decoder], hello: str | bytes | None = None, **options):
        self.addresses = {self.name(url): url for url in decoders}
        super().__init__({self.name(url): d for url, d in decoders.items()})
        self.hello, self.options, self._cancel = hello, options, None

    @staticmethod
    def name(url: str) -> str:
        u = urlsplit(url)
        return f"{u.scheme}://{u.netloc.rpartition('@')[2]}{u.path}"

    def _run(self):
        asyncio.run(self._all())

    async def _all(self):
        tasks, loop = [asyncio.ensure_future(self._one(*x)) for x in self.addresses.items()], asyncio.get_running_loop()
        self._cancel = lambda: [loop.call_soon_threadsafe(t.cancel) for t in tasks]
        if self._stop.is_set():
            self._cancel()
        try:
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            pass

    async def _one(self, stream, url):
        from websockets.asyncio.client import connect
        from websockets.exceptions import ConnectionClosed

        async for socket in connect(url, **self.options):
            try:
                if self.hello is not None:
                    await socket.send(self.hello)
                while True:
                    raw = await socket.recv(decode=False)
                    self.put(Frame(self.clock(), stream, stream, bytes(raw)))
            except ConnectionClosed as e:
                log.warning("%s closed (%s), connecting again", stream, e)

    def stop(self):
        self._stop.set()
        if self._cancel is not None and self._thread.is_alive():
            self._cancel()
        self.join()


class Mqtt(Collector):
    """``Mqtt("localhost", {"vanetza/out/cpm": cpm_json(frame), "fleet/+/state": Fields(...)})``. Connects again by itself.

    Messages that the broker has kept from before ("retained") are left out: they were not received now.
    """

    def __init__(self, host: str, decoders: dict[str, Decoder], port: int = 1883, qos: int = 0, user: str | None = None, password: str | None = None,
                 tls: bool = False, client_id: str = ""):
        super().__init__(decoders)
        self.host, self.port, self.qos, self.login, self.tls, self.client_id = host, port, qos, (user, password), tls, client_id
        self._client = None

    def start(self, put, clock):
        import paho.mqtt.client as paho

        self.put, self.clock = put, clock
        c = self._client = paho.Client(paho.CallbackAPIVersion.VERSION2, client_id=self.client_id)
        if self.login[0] is not None:
            c.username_pw_set(*self.login)
        if self.tls:
            c.tls_set()
        c.on_connect, c.on_disconnect = self._connected, self._disconnected
        for stream in self.decoders:
            c.message_callback_add(stream, lambda _c, _u, m, stream=stream: self._got(stream, m))
        c.reconnect_delay_set(1, 10)
        c.connect_async(self.host, self.port)
        c.loop_start()

    def _connected(self, client, _userdata, _flags, reason, _properties):
        if reason.is_failure:
            log.warning("MQTT %s:%s refused the connection: %s", self.host, self.port, reason)
        else:  # here and not after connecting once, or nothing would come after a break
            client.subscribe([(stream, self.qos) for stream in self.decoders])

    def _disconnected(self, _client, _userdata, _flags, reason, _properties):
        if reason.is_failure:
            log.warning("MQTT %s:%s lost (%s), connecting again", self.host, self.port, reason)

    def _got(self, stream, m):
        if not m.retain:
            self.put(Frame(self.clock.of(m.timestamp), stream, m.topic, m.payload))  # paho has noted the time when the message came in

    def stop(self):
        if self._client is not None:
            self._client.disconnect()
            self._client.loop_stop()

    def join(self):
        pass


class Kafka(Collector):
    """``Kafka("broker:9092", {"objects": decoder})`` reads what comes from now on.

    Kafka collects messages before it hands them on, and often runs on another machine. The time of receipt is the one at which this consumer got
    the message. So the smallest delay of its senders has to include the way through the broker.
    """

    def __init__(self, servers, decoders: dict[str, Decoder], **options):
        super().__init__(decoders)
        self.servers, self.topics, self.options = servers, list(decoders), options

    def _run(self):
        from kafka import KafkaConsumer

        c = KafkaConsumer(*self.topics, bootstrap_servers=self.servers, **{"enable_auto_commit": False, "group_id": None, "fetch_max_wait_ms": 100, **self.options})
        try:
            while not self._stop.is_set():
                got = c.poll(timeout_ms=100)
                now = self.clock()
                for records in got.values():
                    for r in records:
                        self.put(Frame(now, r.topic, r.topic, r.value))
        finally:
            c.close()


# ---- recordings ----------------------------------------------------------------------------------------------------
class Recorder:
    """Writes every message as it came, with its time of receipt. An existing file is not overwritten."""

    def __init__(self, path):
        self._file = open(path, "xb")

    def write(self, f: Frame) -> None:
        import msgpack

        self._file.write(msgpack.packb((f.arrival, f.stream, f.topic, f.raw)))

    def close(self) -> None:
        self._file.close()


class Replay(Collector):
    """Runs a recording again. ``speed``: 1 for the original pace, None for as fast as possible. The answers are the same."""

    waits = True

    def __init__(self, path, decoders: dict[str, Decoder] = {}, speed: float | None = None):
        super().__init__(decoders)
        self.path, self.speed = path, speed

    def _run(self):
        import msgpack

        with open(self.path, "rb") as file:
            first, began = None, time.monotonic()
            for row in msgpack.Unpacker(file, max_buffer_size=2**31 - 1):
                f = Frame(*row)
                first = f.arrival if first is None else first
                if self.speed is not None and self._stop.wait(max((f.arrival - first) / self.speed - (time.monotonic() - began), 0)) or self._stop.is_set():
                    return
                self.put(f)
