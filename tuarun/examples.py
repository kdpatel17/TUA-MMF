"""Examples for the page Playground. Each example has a known answer, thus you can compare the result of TUA with it."""
from __future__ import annotations

import json
import math

import numpy as np

from . import drives

ZERO = 1e-9  # s. In your own data, an empty value and the value 0 mean that the true clock error is not known


def _turn(t: float) -> float:
    """Give the yaw rate of the car at one time."""
    return 0.3 * math.sin(0.9 * t) + 0.15 * math.sin(2.3 * t)


def _text(sources: dict, rows: list[dict]) -> str:
    """Write messages as JSON, one message on each line, in the sequence of their arrival."""
    rows.sort(key=lambda r: r["arrival"])
    lines = ",\n".join(json.dumps(r) for r in rows)
    return json.dumps(dict(sources=sources), indent=1)[:-2] + f',\n "messages": [\n{lines}\n]}}'


def camera() -> str:
    """Make a camera with a clock that is 80 ms ahead, and a gyro with a correct clock."""
    rng = np.random.default_rng(1)
    rows = [dict(source="gyro", arrival=round(t + 0.001, 4), stamp=round(t, 4), value=round(_turn(t), 5)) for t in np.arange(0, 20, 0.01).tolist()]
    rows += [dict(source="camera", arrival=round(t + 0.04 + d, 4), stamp=round(t + 0.08, 4), value=round(_turn(t) + n, 5), truth=0.08)
             for t, d, n in zip(np.arange(0, 20, 0.05).tolist(), rng.exponential(0.004, 400).tolist(), rng.normal(0, 0.004, 400).tolist())]
    return _text(dict(gyro=dict(kind="reference"), camera=dict(kind="own", reference="gyro", delay=[0.044, 0.01], model=dict(noise=0.004, bias_walk=0.003))), rows)


def jump() -> str:
    """Make a vehicle that sends only time stamps. After 20 s, its clock jumps 150 ms ahead."""
    rng = np.random.default_rng(2)
    rows = [dict(source="car 5", arrival=round(t + 0.04 + d, 4), stamp=round(t + (0.15 if t >= 20 else 0.0), 4), truth=0.15 if t >= 20 else ZERO) for t, d in zip(np.arange(0, 40, 0.1).tolist(), rng.exponential(0.015, 400).tolist())]
    return _text({"car 5": dict(kind="remote", delay=[0.04, 0.01])}, rows)


def shared() -> str:
    """Make a car and a roadside station that see the same four vehicles. The clock of the station is 120 ms behind."""
    rng = np.random.default_rng(3)
    start, speed = np.array([[0, 0], [60, 4], [-20, 30], [25, -40]], float), np.array([[13, 0], [-11, 0], [0, -9], [1, 12]], float)
    rows = [dict(source="lidar", arrival=round(t + 0.02, 4), stamp=round(t, 4), xy=np.round(start + speed * t + rng.normal(0, 0.1, (4, 2)), 3).tolist(), ids=[1, 2, 3, 4]) for t in np.arange(0, 15, 0.05).tolist()]
    rows += [dict(source="station", arrival=round(t + 0.05 + d, 4), stamp=round(t - 0.12, 4), xy=np.round(start + speed * t + rng.normal(0, 0.25, (4, 2)), 3).tolist(), velocity=speed.tolist(), std=[0.25] * 4, origin=[20, 10], truth=-0.12)
             for t, d in zip(np.arange(0.5, 14.5, 0.1).tolist(), rng.exponential(0.015, 140).tolist())]
    return _text(dict(lidar=dict(kind="reference"), station=dict(kind="remote", delay=[0.05, 0.05])), rows)


def examples() -> list[dict]:
    """List all examples with their input data, their known answer, and a part of TUA that fits them."""
    out = [
        dict(id="traffic", name="A street with 6 senders", text="A camera, a station and other vehicles send messages. Each sender has a different clock error.", answer="The clock errors are different. The picture of each source shows the true value.",
             part="hub:Hub.push", spec=dict(name="demo")),
        dict(id="camera", name="A camera with a clock that is ahead", text="A gyro and a camera measure the same turns of the car. The clock of the camera is 80 ms ahead.", answer="The correct answer is +80 ms for the camera.",
             part="onboard/offset_filter:OffsetFilter.update", spec=dict(text=camera())),
        dict(id="jump", name="A clock that jumps", text="A vehicle sends only time stamps. After 20 s, its clock jumps 150 ms ahead.", answer="The correct answer is 0 ms before the jump, and +150 ms after it.",
             part="remote/remote_clock:RemoteClock.now", spec=dict(text=jump())),
        dict(id="shared", name="Two senders see the same vehicles", text="The car and a station see the same four vehicles. The clock of the station is 120 ms behind.", answer="The correct answer is -120 ms for the station.",
             part="remote/shared_objects:SharedObjectClock", spec=dict(text=shared())),
    ]
    try:
        name = drives.comma2k19_names()[0]
    except (FileNotFoundError, IndexError):  # the dataset is not on this computer
        return out
    return [*out, dict(id="real", name="A real drive", text="A real drive of comma2k19 with satellite receiver and wheel speed. The program adds 100 ms to the time stamps.", answer="The correct answer is +100 ms for \"fused pose\". The data of \"gnss\" are older, thus its value is larger.",
                       part="onboard/alignment_tracker:AlignmentTracker", spec=dict(name=f"comma2k19/{name}", clock_error=100, step=0))]
