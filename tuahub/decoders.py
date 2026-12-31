"""Decoders: from bytes to ``Message``. JSON and MessagePack with any layout, V2X messages (CAM, CPM), and the usual time scales.

A decoder is a function ``decode(raw, arrival, topic)`` that returns a :class:`Message` or several of them. If it raises an
error, the message is counted as broken and dropped.
"""
from __future__ import annotations

import json
import math
import re
from collections import deque
from dataclasses import fields
from datetime import datetime, timezone

import numpy as np

from .messages import Message

GPS_START, ETSI_START = 315964800.0, 1072915200.0  # Unix time of 1980-01-06 and of 2004-01-01
TAI_UTC = 37.0  # s since 2017. A forgotten leap second does no harm, the hub finds whole seconds by itself
TURN = 65536.0  # ms after which the generation time of a CAM starts again
MOST = 1000  # objects in one message. The standard for collective perception allows 255


def _iso_to_unix(x: str) -> float:
    t = datetime.fromisoformat(x)
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp()


SCALES = {  # to Unix time in seconds
    "s": float,
    "ms": lambda x: float(x) * 1e-3,
    "us": lambda x: float(x) * 1e-6,
    "ns": lambda x: float(x) * 1e-9,
    "iso": _iso_to_unix,  # "2026-12-25T12:00:00.250Z"
    "ros": lambda x: x["sec"] + x["nanosec"] * 1e-9,
    "tai": lambda x: float(x) - TAI_UTC,
    "gps": lambda x: float(x) + GPS_START + 19.0 - TAI_UTC,  # seconds since 1980. GPS time stays 19 s behind TAI
    "etsi": lambda x: float(x) * 1e-3 + ETSI_START + 32.0 - TAI_UTC,  # TimestampIts: ms since 2004, when TAI was 32 s ahead of UTC
}


def unwrap_cam_time(ms: float, arrival: float) -> float:
    """Unix time of the generation time of a CAM, which only holds the last 65.5 s. ``arrival`` has to be Unix time as well."""
    now = (arrival - SCALES["etsi"](0)) * 1e3
    return SCALES["etsi"](now + math.remainder(ms - now, TURN))


def read_path(d, path: str):
    """``read_path(d, "header.stamp")`` is ``d["header"]["stamp"]``. A number picks from a list."""
    for key in path.split("."):
        d = d[int(key)] if isinstance(d, list) else d[key]
    return d


def find_value(d, *keys):
    """The value of the first of ``keys`` that turns up, however deep it is wrapped. The outermost one wins."""
    todo = deque([d])
    while todo:
        x = todo.popleft()
        if isinstance(x, dict):
            for k in keys:
                if k in x:
                    return x[k]
            todo.extend(x.values())
        elif isinstance(x, list):
            todo.extend(x)
    return None


class Fields:
    """Decoder for messages whose layout can be written down as paths.

    ``Fields("header.t", "ms", source="bus {id}", value="speed", factor=1 / 3.6)`` reads the time from ``d["header"]["t"]`` in
    milliseconds and a speed in km/h. ``source`` is the name of the sender; braces hold ``topic`` or the path of a field. Give
    senders from outside a prefix of their own, so that none of them can pass for an own sensor.
    ``objects`` is the path of a list. ``xy``, ``velocity``, ``std`` and ``ids`` are paths inside of its entries, ``std`` may also be a number.
    """

    def __init__(self, stamp: str, scale: str = "s", source: str = "{topic}", value: str | None = None, factor: float = 1.0, behind: float = 0.0,
                 count: str | None = None, objects: str | None = None, xy=("x", "y"), velocity=None, std: str | float | None = None,
                 ids: str | None = None, origin=None, in_car: bool = False, load=json.loads):
        self.stamp, self.scale, self.source, self.value, self.factor, self.behind = stamp, SCALES[scale], source, value, factor, behind
        self.count, self.objects, self.xy, self.velocity, self.std, self.ids = count, objects, xy, velocity, std, ids
        self.origin, self.in_car, self.load = origin, in_car, load

    def __call__(self, raw: bytes, arrival: float, topic: str = "") -> Message:
        d, o = self.load(raw), {}
        if self.objects is not None:
            rows = read_path(d, self.objects)
            table = lambda paths: np.array([[float(read_path(r, p)) for p in paths] for r in rows]).reshape(-1, len(paths))
            o = {"xy": table(self.xy), "in_car": self.in_car}
            if self.velocity is not None:
                o["velocity"] = table(self.velocity)
            if self.std is not None:
                o["std"] = table([self.std])[:, 0] if isinstance(self.std, str) else np.full(len(rows), float(self.std))
            if self.ids is not None:
                o["ids"] = [read_path(r, self.ids) for r in rows]
        return Message(
            re.sub(r"\{([^}]+)\}", lambda m: topic if m[1] == "topic" else str(read_path(d, m[1])), self.source), arrival, self.scale(read_path(d, self.stamp)),
            value=math.nan if self.value is None else self.factor * float(read_path(d, self.value)), behind=self.behind,
            count=None if self.count is None else int(read_path(d, self.count)),
            origin=None if self.origin is None else np.array([float(read_path(d, p)) for p in self.origin]), **o)


class LocalFrame:
    """Metres east and north of a point. Good for some kilometres around it."""

    def __init__(self, latitude: float, longitude: float):
        s, a, e2 = math.sin(math.radians(latitude)), 6378137.0, 0.00669437999014
        n = a / math.sqrt(1 - e2 * s * s)
        self.zero = longitude, latitude
        self.scale = math.radians(n * math.cos(math.radians(latitude))), math.radians(n * (1 - e2) / (1 - e2 * s * s))

    def __call__(self, latitude: float, longitude: float) -> np.ndarray:
        return np.array([(longitude - self.zero[0]) * self.scale[0], (latitude - self.zero[1]) * self.scale[1]])


def _place(position) -> tuple[float, float, bool]:
    """Latitude and longitude in degrees, and whether the message holds the integers of the standard or numbers in degrees and metres."""
    lat, lon = position["latitude"], position["longitude"]
    integers = abs(lat) > 90
    if integers:
        lat, lon = lat * 1e-7, lon * 1e-7
    if abs(lat) > 90 or abs(lon) > 180:
        raise ValueError("no position")
    return lat, lon, integers


def _station(d, topic) -> str:
    name = find_value(d, "stationID", "stationId", "station_id")
    return f"station {topic if name is None else name}"


def cam_json(frame: LocalFrame, std: float | None = None):
    """Decoder for a Cooperative Awareness Message that a V2X stack such as Vanetza-NAP hands on as JSON.

    The sender is an object itself: the own sensors see it as well. Its speed can be compared with that of the own radar.
    """

    def decode(raw, arrival, topic=""):
        d = json.loads(raw)
        lat, lon, integers = _place(find_value(d, "referencePosition"))
        fast = find_value(d, "basicVehicleContainerHighFrequency") or {}
        speed, heading = (fast.get("speed") or {}).get("speedValue", 1e9), (fast.get("heading") or {}).get("headingValue", 1e9)
        if integers:
            speed, heading = speed * 0.01, heading * 0.1
        at, known = frame(lat, lon), speed < 163.8  # above: out of range or not available
        velocity = [[speed * math.sin(math.radians(heading)), speed * math.cos(math.radians(heading))]] if known and heading <= 360 else None
        return Message(_station(d, topic), arrival, unwrap_cam_time(find_value(d, "generationDeltaTime"), arrival), value=speed if known else math.nan, xy=at[None],
                       velocity=None if velocity is None else np.array(velocity), std=None if std is None else np.array([std]), origin=at)

    return decode


def cpm_json(frame: LocalFrame, std: float | None = None, axes: str = "east"):
    """Decoder for a Collective Perception Message (ETSI TS 103 324) as JSON.

    Objects are measured at different times. They are moved to the reference time with their own velocity. ``axes``: "east" for
    x to the east and y to the north as in the standard, "vehicle" for x forward and y left as in older messages.
    """

    def decode(raw, arrival, topic=""):
        d = json.loads(raw)
        lat, lon, integers = _place(find_value(d, "referencePosition"))
        unit, origin, rows = 0.01 if integers else 1.0, frame(lat, lon), []
        for o in find_value(d, "perceivedObjects") or ():
            p, v = o["position"], find_value(o.get("velocity"), "cartesianVelocity")
            v = [math.nan] * 2 if v is None else [v[k]["value"] * unit for k in ("xVelocity", "yVelocity")]
            rows.append([p["xCoordinate"]["value"] * unit, p["yCoordinate"]["value"] * unit, *(v if max(map(abs, v)) < 163.8 else [math.nan] * 2),
                         o.get("measurementDeltaTime", 0) * 1e-3])
        x = np.array(rows, float).reshape(-1, 5)
        moving = np.isfinite(x[:, 2:4]).all(1)
        x = x[moving] if moving.any() else x
        xy, velocity = x[:, :2], x[:, 2:4] if moving.any() else None
        if velocity is not None:
            xy = xy - velocity * x[:, 4:]  # negative: measured before the reference time
        if axes == "vehicle":
            h = math.radians(find_value(d, "orientationAngle")["value"] * (0.1 if integers else 1.0))
            R = np.array([[math.sin(h), math.cos(h)], [-math.cos(h), math.sin(h)]])
            xy, velocity = xy @ R, None if velocity is None else velocity @ R
        return Message(_station(d, topic), arrival, SCALES["etsi"](find_value(d, "referenceTime")), xy=origin + xy, velocity=velocity,
                       std=None if std is None else np.full(len(xy), std), origin=origin)

    return decode


def pack(m: Message) -> bytes:
    """A message in the format of this package, for own programs and for recordings."""
    import msgpack

    d = {f.name: getattr(m, f.name) for f in fields(Message)}
    keep = {k: np.asarray(v).tolist() if isinstance(v, (np.ndarray, list, tuple)) else v for k, v in d.items()
            if not (v is None or v is False or isinstance(v, float) and math.isnan(v))}
    return msgpack.packb(keep, default=lambda x: x.item())


def unpack(raw: bytes, arrival: float, topic: str = "") -> Message:
    """Decoder for :func:`pack`."""
    import msgpack

    d = msgpack.unpackb(raw)
    return Message(**{**{k: np.asarray(v, float) if k in ("xy", "velocity", "std", "origin") else v for k, v in d.items()}, "arrival": arrival})


def validate(m: Message) -> Message:
    """The message, or a ValueError. One "NaN" from outside would spoil a filter for good."""
    n = 0 if m.xy is None else len(m.xy)
    if n > MOST:
        raise ValueError(f"{n} objects in one message")
    for name, shape in (("xy", (n, 2)), ("velocity", (n, 2)), ("std", (n,)), ("origin", (2,))):
        x = getattr(m, name)
        if x is not None and n + (name == "origin") and (np.shape(x) != shape or not np.isfinite(np.asarray(x, float)).all()):
            raise ValueError(f"{name} of {m.source!r} is not made of {shape} finite numbers")
    if not (math.isfinite(m.arrival) and math.isfinite(m.stamp)) or m.std is not None and n and min(m.std) <= 0 or m.ids is not None and len(m.ids) != n:
        raise ValueError(f"time, accuracy or ids of {m.source!r} cannot be used")
    return m
