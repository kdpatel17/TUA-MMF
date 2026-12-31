"""Receive messages in real time, correct their time, and fuse the objects.

::

    from tuarun import collect_live

    with collect_live("my_live.json") as run:
        for state in run.updates(every=0.5):
            print(state["sources"], state["tracks"])

Without a file, TUA starts its own demo sender on this computer. The messages then also come through a real socket.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import threading
import time
from collections import deque
from pathlib import Path
from typing import Iterable, Iterator

import numpy as np

from tuahub import Aligned, Fields, Hub, Kafka, LocalFrame, Message, Mqtt, Recorder, Replay, Service, Source, SteadyClock, WebSocket, cam_json, cpm_json, unpack

from . import drives
from .object_map import ObjectMap
from .run import load

log = logging.getLogger("tuahub")
KEEP = 60.0  # s of clock errors that a live run keeps


# ---- from a settings file to collectors ------------------------------------------------------------------------------
def decoder(spec, place: LocalFrame | None):
    """Make the decoder for one stream from its settings.

    The types are ``message`` (JSON with the field names of a message), ``native`` (MessagePack), ``cam`` and ``cpm`` (V2X), and ``fields`` (all other JSON).
    """
    spec = {"decoder": spec} if isinstance(spec, str) else dict(spec)
    kind = spec.pop("decoder", "message")
    if kind == "message":
        return drives.message_json
    if kind == "native":
        return unpack
    if kind in ("cam", "cpm"):
        if place is None:
            raise ValueError(f"the decoder {kind!r} needs 'place': [latitude, longitude]")
        return (cam_json if kind == "cam" else cpm_json)(place, **spec)
    if kind == "fields":
        return Fields(**{k: tuple(v) if isinstance(v, list) else v for k, v in spec.items()})
    raise ValueError(f"unknown decoder: {kind!r}. Use message, native, cam, cpm or fields")


def _secret(spec: dict) -> str | None:
    """Read a password from an environment variable. The settings file must not contain passwords."""
    if "password" in spec:
        raise ValueError("do not write a password into the file. Write the name of an environment variable into 'password_env'")
    name = spec.pop("password_env", None)
    if name is None:
        return None
    if name not in os.environ:
        raise ValueError(f"the environment variable {name!r} is not set")
    return os.environ[name]


def collectors(config: dict) -> list:
    """Make all collectors from the settings: WebSocket, MQTT, Kafka, and recordings."""
    place, out = LocalFrame(*config["place"]) if config.get("place") else None, []
    for spec in config.get("collect", ()):
        spec = dict(spec)
        kind, streams = spec.pop("type"), {k: decoder(v, place) for k, v in spec.pop("streams", {}).items()}
        if kind == "websocket":
            out.append(WebSocket(streams, **spec))
        elif kind == "mqtt":
            password = _secret(spec)
            out.append(Mqtt(spec.pop("host"), streams, password=password, **spec))
        elif kind == "kafka":
            out.append(Kafka(spec.pop("servers"), streams, **spec))
        elif kind == "recording":
            out.append(Replay(spec.pop("path"), {"": unpack, **streams}, spec.pop("speed", 1.0)))
        else:
            raise ValueError(f"unknown type of connection: {kind!r}. Use websocket, mqtt, kafka or recording")
    return out


# ---- a sender for tests ------------------------------------------------------------------------------------------------
class Sender:
    """A WebSocket server on this computer that sends a drive at its real speed.

    It takes the place of real sensors and vehicles. The stamps are moved to the present time.
    """

    def __init__(self, rows: Iterable[tuple[Message, float]], start: float = 0.0):
        """Take the messages with their true clock errors, and the time of the first one."""
        self.rows, self.start, self.truth, self.done = rows, start, {}, False
        self.zero: float | None = None  # present time that belongs to the start of the drive
        self._clock, self._loop, self._ready = SteadyClock(), asyncio.new_event_loop(), threading.Event()
        self._end: asyncio.Event | None = None
        self._thread = threading.Thread(target=lambda: self._loop.run_until_complete(self._serve()), name="tuarun sender", daemon=True)

    def open(self) -> str:
        """Start the server and give its address."""
        self._thread.start()
        if not self._ready.wait(10):
            raise RuntimeError("the sender did not start")
        return f"ws://127.0.0.1:{self.port}/drive"

    def close(self) -> None:
        """Stop the server."""
        if self._thread.is_alive():
            self._loop.call_soon_threadsafe(self._end.set)
            self._thread.join(5)

    async def _serve(self) -> None:
        """Wait for a receiver until the end."""
        from websockets.asyncio.server import serve

        self._end = asyncio.Event()
        async with serve(self._send, "127.0.0.1", 0) as server:
            self.port = server.sockets[0].getsockname()[1]
            self._ready.set()
            await self._end.wait()

    async def _send(self, socket) -> None:
        """Send each message at its time."""
        from websockets.exceptions import ConnectionClosed

        self.zero = self._clock() + 0.2
        try:
            for m, truth in self.rows:
                wait = m.arrival - self.start - (self._clock() - self.zero)
                if wait > 0.002:
                    await asyncio.sleep(wait)
                d = json.loads(drives.to_json(m))
                d["stamp"] += self.zero - self.start
                d.pop("arrival")
                self.truth[m.source] = truth
                await socket.send(json.dumps(d))
            self.done = True
            await socket.wait_closed()
        except ConnectionClosed:
            pass


# ---- the live run --------------------------------------------------------------------------------------------------------
class LiveRun:
    """One live run: collectors, hub, and the fused map. Use it with ``with``."""

    def __init__(self, config: dict, record: str | Path | None = None, sender: Sender | None = None, objects=None):
        """Take the settings. ``sender`` and ``objects`` are only for drives with known truth."""
        self.config, self.sender, self.objects = config, sender, objects
        self.sources = {k: v if isinstance(v, Source) else drives.source(v) for k, v in config.get("sources", {}).items()}
        self.collectors = collectors(config)
        for c in self.collectors:
            c.decoders = {k: self._tap(d) for k, d in c.decoders.items()}
        self.hub, self.map = Hub(self.sources), ObjectMap()
        self._lock, self._last, self._count, self._errors = threading.RLock(), {}, {}, {}
        self._pose, self._answers, self.began = None, 0, None
        self._times: dict[str, deque] = {}
        self._stopped, self._stalls = threading.Event(), deque(maxlen=1000)
        writer = None
        if record is not None:
            writer = Recorder(record)
            Path(record).with_suffix(".json").write_text(json.dumps({"sources": {k: _plain(v) for k, v in self.sources.items()}}, indent=1), encoding="utf-8")
        self.service = Service(self.hub, self.collectors, self._out, record=writer)

    # ---- life ----
    def start(self) -> "LiveRun":
        """Start to receive."""
        load()
        self.began = time.time()
        self.service.start()
        threading.Thread(target=self._watch, name="tuarun watch", daemon=True).start()
        return self

    def stop(self) -> None:
        """Stop to receive and close all connections."""
        self._stopped.set()
        try:
            self.service.close()
        finally:
            if self.sender is not None:
                self.sender.close()

    def __enter__(self) -> "LiveRun":
        """Start the run."""
        return self.start()

    def __exit__(self, *_) -> None:
        """Stop the run."""
        self.stop()

    def _watch(self) -> None:
        """Measure if the computer is too busy. Then the arrival times are too late, and TUA cannot see this in the messages."""
        last = time.perf_counter()
        while not self._stopped.wait(0.01):
            now = time.perf_counter()
            if now - last > 0.06:
                self._stalls.append((time.time(), now - last))
            last = now

    def push(self, m: Message) -> None:
        """Add a message from a sensor in your own program."""
        self._note(m)
        self.service.push(m)

    # ---- data ----
    def _tap(self, decode):
        """Note the newest message of each source while it is decoded."""

        def read(raw, arrival, topic=""):
            got = decode(raw, arrival, topic)
            got = [got] if isinstance(got, Message) else list(got)
            for m in got:
                self._note(m)
            return got

        return read

    def _note(self, m: Message) -> None:
        """Keep a message as the newest one of its source."""
        with self._lock:
            self._last[m.source] = m
            self._count[m.source] = self._count.get(m.source, 0) + 1
            self._times.setdefault(m.source, deque(maxlen=50)).append(m.arrival)
            if self.hub.spec(m.source).kind == "pose" and m.origin is not None:
                self._pose = float(m.origin[0]), float(m.origin[1]), float(m.value)

    def _out(self, a: Aligned) -> None:
        """Get an answer of the hub and fuse its objects."""
        with self._lock:
            self._answers += 1
            self.map.add(a)
            if a.witness != "reference":
                truth = self.sender.truth.get(a.message.source, math.nan) if self.sender is not None else math.nan
                row = self._errors.setdefault(a.message.source, deque())
                row.append((a.message.arrival, a.offset, a.std, truth, a.witness))
                while row[0][0] < a.message.arrival - KEEP:
                    row.popleft()

    def latest(self) -> dict[str, Message]:
        """Give the newest message of each source, as it came in."""
        with self._lock:
            return dict(self._last)

    def tracks(self) -> list[dict]:
        """Give all vehicles on the fused map at this moment."""
        with self._lock:
            return self.map.now(self.service.clock())

    def state(self, since: float = 0.0) -> dict:
        """Give the full state of the run. ``since`` is a time of receipt. Older clock errors are left out."""
        now = self.service.clock()
        with self._lock:
            sources = {}
            for name, m in self._last.items():
                times, answers = self._times[name], self._errors.get(name)
                rate = (len(times) - 1) / (times[-1] - times[0]) if len(times) > 1 and times[-1] > times[0] else 0.0
                x = dict(kind=self.hub.spec(name).kind, count=self._count[name], rate=rate, age=now - m.arrival, stamp_age=m.arrival - m.stamp, objects=0 if m.xy is None else len(m.xy),
                         value=None if math.isnan(m.value) else m.value)
                if answers:
                    _, offset, std, truth, witness = answers[-1]
                    x.update(offset=offset, std=std, truth=None if math.isnan(truth) else truth, witness=witness, cause=self.hub.cause(name),
                             line=[(a, o, s, None if math.isnan(t) else t) for a, o, s, t, _ in answers if a > since])
                sources[name] = x
            tracks = [dict(k, xy=k["xy"].tolist(), velocity=k["velocity"].tolist()) for k in self.map.now(now)]
            truth = None
            if self.objects is not None and self.sender is not None and self.sender.zero is not None and now > self.sender.zero:
                truth = np.asarray(self.objects(now - self.sender.zero + self.sender.start)[1]).tolist()
            errors = [str(e) for e in [self.service.error, *(c.error for c in self.collectors)] if e is not None]
            stall = max((s for t, s in list(self._stalls) if t > time.time() - 10), default=0.0)
            return dict(now=now, stall=stall, seconds=time.time() - (self.began or time.time()), messages=sum(self._count.values()), answers=self._answers, lost=self.service.lost, broken=sum(self.service.broken.values()),
                        errors=errors, done=bool(self.sender is not None and self.sender.done), car=self._pose, sources=sources, tracks=tracks, truth=truth)

    def updates(self, every: float = 0.5, seconds: float | None = None) -> Iterator[dict]:
        """Give the state again and again. The end comes after ``seconds``, or when a drive is complete."""
        end = math.inf if seconds is None else time.time() + seconds
        while time.time() < end:
            time.sleep(every)
            s = self.state()
            yield s
            if s["errors"] or s["done"]:
                return


def _plain(s: Source) -> dict:
    """Write the settings of a source as a dictionary."""
    from dataclasses import asdict

    return {k: v for k, v in asdict(s).items() if v is not None}


def collect_live(config: str | Path | dict | None = None, play: str | None = None, record: str | Path | None = None, **options) -> LiveRun:
    """Make a live run. Use it with ``with``.

    ``config``: a JSON file or a dictionary with ``sources`` and ``collect``. ``play``: the name of a drive that TUA sends at its real speed.
    Without both, the demo sender starts. ``record``: a new file for all messages. ``options`` go to :func:`tuarun.drives.load`.
    """
    if config is not None:
        if not isinstance(config, dict):
            config = json.loads(Path(config).read_text(encoding="utf-8"))
        return LiveRun(config, record)
    if play in (None, "demo"):
        d = drives.Demo()
        sender, sources, objects = Sender(d.stream()), d.sources(), lambda t: (None, d.objects(t)[0])
    else:
        d = drives.load(play, **options)
        sender, sources, objects = Sender(zip(d.rows, d.truth), d.start), d.sources, d.objects
    return LiveRun({"sources": sources, "collect": [{"type": "websocket", "streams": {sender.open(): "message"}}]}, record, sender, objects)


def main(config=None, play=None, seconds=None, record=None) -> None:
    """Show a live run in the terminal."""
    run = collect_live(config, play, record)
    print("TUA receives messages. Push Ctrl+C to stop.\n")
    try:
        with run:
            for s in run.updates(every=1.0, seconds=seconds):
                print(f"--- {s['seconds']:.0f} s, {s['messages']} messages, {s['lost']} lost, {s['broken']} not readable, {len(s['tracks'])} vehicles on the map")
                for name, x in sorted(s["sources"].items()):
                    if "offset" in x:
                        truth = "" if x["truth"] is None else f"   true: {1e3 * x['truth']:+7.1f} ms"
                        print(f"  {name:16} {x['rate']:6.1f} per s   clock error {1e3 * x['offset']:+7.1f} ± {1e3 * x['std']:5.1f} ms   evidence: {x['witness']:9}{truth}")
                    else:
                        print(f"  {name:16} {x['rate']:6.1f} per s   {x['kind']}")
                for k in s["tracks"]:
                    print(f"    vehicle {k['number']:3} at ({k['xy'][0]:8.1f}, {k['xy'][1]:8.1f}) m, speed ({k['velocity'][0]:5.1f}, {k['velocity'][1]:5.1f}) m/s, from {', '.join(k['sources'])}")
                for e in s["errors"]:
                    print("  ERROR:", e)
    except KeyboardInterrupt:
        print("stopped")
