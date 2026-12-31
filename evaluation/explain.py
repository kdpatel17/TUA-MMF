"""One simulated drive through everything, to show how TUA works. Every function of ``tuahub`` that runs is noted, with its result.

    python -m evaluation.explain            writes logs/archify/trace.json, takes some minutes

The drive lasts 30 s and has one sender of each kind. All errors are set here, so every answer can be compared with the truth:

gyro, lidar, pose    own sensors whose stamps are right
camera               own sensor, clock 120 ms ahead: turn rate, and objects seen from the car. At 20 s its clock jumps another 80 ms ahead
radar                own sensor that measures the speed of the truck
station 7            roadside unit, objects as a V2X message (CPM): clock 80 ms behind, position wrong by (0.8, -0.4) m. At 20 s its clock jumps 100 ms back
car 12, 13, 14       only time stamps, one radio network. At 20 s the clock of car 12 jumps 100 ms back
truck 5              its own speed: clock 150 ms ahead
bus 3                objects over a mobile network: clock right, messages 2.5 s late

Afterwards three short parts: the same hub behind real sockets (MQTT, WebSocket, Kafka, with the small servers of the tests), what you call by hand, and
what only recordings and studies use.

The compiled loops run as plain Python here (``NUMBA_DISABLE_JIT``), so that they can be watched too. The numbers are the same.
"""
from __future__ import annotations

import os

os.environ["NUMBA_DISABLE_JIT"] = "1"

import json  # noqa: E402
import math  # noqa: E402
import sys  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
from collections import Counter, defaultdict  # noqa: E402
from pathlib import Path  # noqa: E402
import time  # noqa: E402

import numpy as np  # noqa: E402

import tuahub  # noqa: E402
from evaluation.calibration import calibrate_std, fit_pair, fit_slip  # noqa: E402
from tuahub import (Aligned, AlignmentTracker, ArrivalMonitor, Fields, Frame, Hub, Kafka, LocalFrame, Message, ReferenceSpeed,  # noqa: E402
                    Mqtt, ObjectFuser, OffsetFilter, PairModel, Recorder, Replay, Service, Source, StampMonitor, WebSocket,
                    cam_json, cpm_json, pack, unpack, warm_up)  # noqa: E402

HOME = Path(tuahub.__file__).resolve().parent
OUT = HOME.parent / "logs" / "archify" / "trace.json"
T0, LENGTH, EVENT = 1766664000.0, 30.0, 20.0  # Unix time of the start, s, s
CAMERA, STATION, TRUCK, BUS = 0.120, -0.080, 0.150, 0.0  # s, clock errors
CAMERA_JUMP, JUMP_BACK = 0.080, 0.100  # s, at EVENT
WRONG = np.array([0.8, -0.4])  # m, position error of the station
PLACE = 48.7665, 11.4258  # zero point of the map
FRAME = LocalFrame(*PLACE)
MODEL, SPEED_MODEL = PairModel(noise=0.001, bias_walk=0.003, support_s=0.08), PairModel(noise=0.05, bias_walk=0.01)


def decoders():
    return {
        "v2x/cpm": cpm_json(LocalFrame(*PLACE), std=0.3),
        "v2x/stamps": Fields("t", "ms", source="car {id}"),
        "v2x/speed": Fields("t", "ms", source="truck {id}", value="speed", factor=1 / 3.6),
        "mobile/objects": Fields("header.t", "ms", source="bus {id}", objects="objects", xy=("x", "y"), velocity=("vx", "vy"), std=0.3, origin=("x", "y")),
    }


def sources():
    return {
        "gyro": Source("reference"), "radar": Source("reference"), "lidar": Source("reference"), "pose": Source("pose"),
        "camera": Source("own", model=MODEL, reference="gyro", delay=(0.05, 0.01)), "camera/objects": Source("own", clock="camera"),
        "station *": Source("remote", delay=(0.05, 0.05)), "car *": Source("remote", delay=(0.05, 0.02), link="radio"), "truck *": Source("remote", model=SPEED_MODEL, reference="radar", delay=(0.05, 0.02)), "bus *": Source("remote", late=15.0),
    }


# ---- the drive -------------------------------------------------------------------------------------------------------
def turn(t):
    return 0.2 * np.sin(0.8 * t) + 0.1 * np.sin(2.1 * t)


def speed(t):
    return 14 + 2 * np.sin(0.5 * t) + np.sin(1.3 * t)


def ego(t):
    """Position and yaw of the own car: 8 m/s, on a winding road."""
    s = np.arange(0.0, t + 0.01, 0.01)
    yaw = 0.25 * (1 - np.cos(0.8 * s)) + 0.1 / 2.1 * (1 - np.cos(2.1 * s))
    return np.array([0.08 * np.cos(yaw).sum(), 0.08 * np.sin(yaw).sum()]), float(yaw[-1])


START = np.array([[30.0, 8.0], [60.0, -6.0], [90.0, 25.0], [45.0, 14.0], [70.0, 40.0]])  # 0 to 3: seen by all. 4: only the station sees it
SPEED = np.array([[9.0, 0.0], [5.0, 1.0], [6.0, -3.0], [0.0, 0.0], [7.0, -2.0]])


def objects(t):
    wave = 2.0 * np.sin(0.5 * t + np.arange(5.0))[:, None] * np.array([1.0, 0.3])  # they brake and accelerate
    moves = (np.hypot(*SPEED.T) > 0)[:, None]
    speed = SPEED + moves * np.cos(0.5 * t + np.arange(5.0))[:, None] * np.array([1.0, 0.3])
    return START + SPEED * t + moves * wave, speed


def drive():
    """Every message as it comes in: time of receipt, stream, bytes. Nothing is decoded yet."""
    rng, rows = np.random.default_rng(1), []

    def own(source, arrival, stamp, **what):
        rows.append((arrival, "", source, pack(Message(source, T0 + arrival, T0 + stamp, **what))))

    def seen(t, std, ids=4):
        (p, yaw), (xy, _) = ego(t), objects(t)
        R = np.array([[math.cos(yaw), -math.sin(yaw)], [math.sin(yaw), math.cos(yaw)]])
        return (xy[:ids] - p) @ R + rng.normal(0, std, (ids, 2))

    for t in np.arange(0.0, LENGTH, 0.02):
        p, yaw = ego(t)
        own("pose", t + 1e-4, t, value=yaw, origin=p)
        own("gyro", t + 2e-4, t, value=float(turn(t)))
        own("radar", t + 3e-4, t, value=float(speed(t) + rng.normal(0, 0.05)))
    for t in np.arange(0.0, LENGTH, 0.1):
        own("lidar", t + 0.05, t, xy=seen(t, 0.1), ids=[1, 2, 3, 4], in_car=True)
    for k, t in enumerate(np.arange(0.0, LENGTH, 0.08)):
        a = t + 0.04 + rng.exponential(0.01)
        stamp = t + CAMERA + CAMERA_JUMP * (t >= EVENT)
        own("camera", a, stamp, value=float(turn(t) + rng.normal(0, 0.003)))
        if k % 3 == 0:
            own("camera/objects", a + 0.001, stamp, xy=seen(t, 0.3), ids=[1, 2, 3, 4], in_car=True)
    lon0, lat0 = FRAME.zero
    for t in np.arange(0.03, LENGTH, 0.2):
        theta = STATION - JUMP_BACK * (t >= EVENT)
        xy, v = objects(t)
        at = np.array([40.0, 20.0])  # where it stands
        cm = lambda x: {"value": int(round(100 * x))}
        z = xy + rng.normal(0, 0.2, xy.shape) - at
        lat, lon = lat0 + (at + WRONG)[1] / FRAME.scale[1], lon0 + (at + WRONG)[0] / FRAME.scale[0]
        m = {"header": {"stationId": 7}, "payload": {"referenceTime": int(round((T0 + t + theta - tuahub.SCALES["etsi"](0)) * 1e3)),
             "referencePosition": {"latitude": int(round(lat * 1e7)), "longitude": int(round(lon * 1e7))},
             "perceivedObjects": [{"objectId": i, "measurementDeltaTime": 0, "position": {"xCoordinate": cm(p[0]), "yCoordinate": cm(p[1])},
                                   "velocity": {"cartesianVelocity": {"xVelocity": cm(q[0]), "yVelocity": cm(q[1])}}} for i, (p, q) in enumerate(zip(z, v))]}}
        rows.append((t + 0.05 + rng.exponential(0.015), "v2x/cpm", "v2x/cpm", json.dumps(m).encode()))
    for car, theta in ((12, 0.03), (13, -0.05), (14, 0.07)):
        for t in np.arange(0.01 * car, LENGTH, 0.15):
            wrong = theta - JUMP_BACK * (car == 12 and t >= EVENT)
            rows.append((t + 0.05 + rng.exponential(0.015), "v2x/stamps", "v2x/stamps", json.dumps({"id": car, "t": round((T0 + t + wrong) * 1e3, 3)}).encode()))
    for t in np.arange(0.07, LENGTH, 0.1):
        rows.append((t + 0.05 + rng.exponential(0.015), "v2x/speed", "v2x/speed",
                     json.dumps({"id": 5, "t": round((T0 + t + TRUCK) * 1e3, 3), "speed": round(3.6 * float(speed(t) + rng.normal(0, 0.05)), 3)}).encode()))
    for t in np.arange(0.05, LENGTH - 2.6, 0.5):
        xy, v = objects(t)
        table = [dict(x=round(p[0], 3), y=round(p[1], 3), vx=round(q[0], 3), vy=round(q[1], 3)) for p, q in zip(xy[:4] + rng.normal(0, 0.2, (4, 2)), v[:4])]
        rows.append((t + 2.5 + rng.exponential(0.02), "mobile/objects", "mobile/objects",
                     json.dumps({"header": {"t": round((T0 + t + BUS) * 1e3, 3)}, "id": 3, "x": 0.0, "y": 0.0, "objects": table}).encode()))
    return [Frame(T0 + a, stream, topic, raw) for a, stream, topic, raw in sorted(rows, key=lambda r: r[0])]


# ---- the watcher -----------------------------------------------------------------------------------------------------
def short(x, depth=0):
    """A value in a few words. Times are counted from the start of the drive."""
    if isinstance(x, (bool, np.bool_)) or x is None:
        return str(x)
    if isinstance(x, (float, np.floating)):
        x = float(x)
        return f"{x - T0:.3f} s" if abs(x - T0) < 1e4 else f"{x:.4g}"
    if isinstance(x, (int, np.integer)) and abs(int(x)) > 1e15:
        return "id"
    if isinstance(x, (int, np.integer, str)):
        return str(x) if len(str(x)) < 40 else str(x)[:37] + "..."
    if isinstance(x, bytes):
        return f"{len(x)} bytes"
    if isinstance(x, Aligned):
        return f"{x.message.source}: offset {1e3 * x.offset:+.1f} ± {1e3 * x.std:.1f} ms, by {x.witness}"
    if isinstance(x, Message):
        n = "" if x.xy is None else f", {len(x.xy)} objects"
        v = "" if math.isnan(x.value) else f", value {x.value:.4g}"
        if abs(x.arrival - T0) > 1e4:  # not part of the drive: received just now
            return f"{x.source}: stamp {1e3 * (x.arrival - x.stamp):.0f} ms before receipt{v}{n}"
        return f"{x.source}: stamp {x.stamp - T0:.3f} s, received {x.arrival - T0:.3f} s{v}{n}"
    if isinstance(x, Frame):
        return f"{len(x.raw)} bytes with their time of receipt"
    if isinstance(x, np.ndarray):
        flat = ", ".join(short(q) for q in x.ravel()[:4])
        return f"array{list(x.shape)} [{flat}{', ...' if x.size > 4 else ''}]" if x.size else f"array{list(x.shape)}"
    if isinstance(x, dict):
        return "{" + ", ".join(f"{short(k)}: {short(v, depth + 1)}" for k, v in list(x.items())[:5]) + "}"
    if hasattr(x, "__dataclass_fields__"):
        return type(x).__name__ + "(" + ", ".join(f"{k}={short(getattr(x, k), depth + 1)}" for k in list(x.__dataclass_fields__)[:9]) + ")"
    if isinstance(x, (tuple, list)):
        inner = ", ".join(short(q, depth + 1) for q in list(x)[:4 if depth else 8])
        return f"({inner}{', ...' if len(x) > (4 if depth else 8) else ''})" if isinstance(x, tuple) else f"list of {len(x)}" + (f" [{inner}]" if x and depth < 1 else "")
    return type(x).__name__


ms = lambda x: f"{1e3 * x:+.1f} ms"
sd = lambda x: f"± {1e3 * x:.1f} ms"
when = lambda t: f"{t - T0:.3f} s" if t > T0 / 2 else f"{t:.3f} s"
metres = lambda p: "(" + ", ".join(f"{q:.2f}" for q in np.ravel(p)[:2]) + ") m"
percent = lambda d: ", ".join(f"{k} {v:.0%}" for k, v in d.items()) or "nothing to report"


def estimate(x):
    """Offset and std of the answers that have both."""
    return f"offset {ms(x.offset)} {sd(x.std)}"


EFFECT = {  # functions that return nothing: what they have done
    "collectors:Collector.start": "receiving thread started", "collectors:Collector._guard": "thread has ended, no error", "collectors:Collector.join": "waited until the thread ended", "collectors:Collector.stop": "thread told to end",
    "collectors:Kafka._run": "every message handed on", "collectors:Mqtt.start": "client started",
    "collectors:Mqtt._connected": "streams ordered from the broker", "collectors:Mqtt._disconnected": "end of the connection noticed", "collectors:Mqtt._got": "message handed on with its time of receipt", "collectors:Mqtt.stop": "client stopped",
    "collectors:Recorder.close": "file closed", "collectors:Replay._run": "whole recording handed on", "collectors:WebSocket._run": "all addresses served", "collectors:WebSocket._all": "one task per address, all ended",
    "collectors:WebSocket._one": "messages handed on with their time of receipt", "collectors:WebSocket.stop": "tasks cancelled", "messages:Source.__post_init__": "settings make sense",
    "service:Service.start": "hub thread and collectors started", "service:Service.__enter__": "service started", "service:Service.__exit__": "service closed", "service:Service._guard": "queue is empty, thread has ended",
    "service:Service.close": "everything answered, threads ended", "service:Service.join": "recording played to its end", "service:Service.push": "own message put into the queue", "hub:Hub.push": "taken as a reference, no answer needed",
}
SAY = {  # what a function did, for functions whose return value alone says little. v: what it returned, q: its variables at that moment
    "collectors:Recorder.write": lambda v, q: f"{len(q['f'].raw)} bytes written, received {when(q['f'].arrival)}",
    "collectors:SteadyClock.__init__": lambda v, q: "zero point read once",
    "collectors:SteadyClock.__call__": lambda v, q: "time of receipt, unix s",
    "collectors:SteadyClock.of": lambda v, q: "the socket's own time, as unix s",
    "collectors:WebSocket.name": lambda v, q: "address without login and token",
    "service:Service._put": lambda v, q: f"{len(q['self']._inbox)} waiting, {q['self'].lost} lost",
    "service:Service._one": lambda v, q: f"{len(q.get('got', ()))} message, answered" if q.get("a") is not None else f"{len(q.get('got', ()))} message, no answer needed",
    "decoders:cpm_json": lambda v, q: "decoder for V2X objects", "decoders:cam_json": lambda v, q: "decoder for V2X vehicles",
    "decoders:_place": lambda v, q: f"{v[0]:.5f}°, {v[1]:.5f}°, integers of the standard: {v[2]}",
    "decoders:LocalFrame.__call__": lambda v, q: metres(v),
    "decoders:unwrap_cam_time": lambda v, q: "full unix time from the last 65 s",
    "hub:Hub.spec": lambda v, q: f"kind {v.kind}" + (f", delay {1e3 * v.delay[0]:.0f} ms" if v.delay else "") + (f", link {v.link}" if v.link else "") + (f", late {v.late:.0f} s" if v.late else ""),
    "hub:Hub._clock": lambda v, q: f"clock of '{v.name}', filter {type(v.filter).__name__}",
    "hub:Hub._to_time_scale": lambda v, q: f"{when(v)}, time scale shift {q['c'].zero:.0f} s",
    "hub:Hub._to_world": lambda v, q: "no objects" if v[0] is None else f"{len(v[0])} objects, first at {metres(v[0][0])}",
    "hub:Hub._store_objects": lambda v, q: "not needed" if q["m"].ids is None else f"{len(q['m'].ids)} own objects are witnesses now",
    "hub:Hub._start": lambda v, q: f"new {type(q['c'].filter).__name__}",
    "hub:Hub._reference": lambda v, q: f"compared with '{v}'",
    "hub:Hub._observe_path": lambda v, q: "no common network" if v is None else f"{len(v._heard)} senders on this network",
    "hub:Hub._interpret_stamp": lambda v, q: f"clock is behind: {q['c'].interpretation.behind:.1%}",
    "hub:Hub._remove_inactive": lambda v, q: f"{len(q['self'].clocks)} clocks kept", "hub:Hub.cause": lambda v, q: percent(v),
    "hub:warm_up": lambda v, q: "compiled parts are loaded",
    "messages:Aligned.time": lambda v, q: when(v),
    "ego_pose:EgoPoseHistory.push": lambda v, q: f"{len(q['self']._t)} poses held", "ego_pose:EgoPoseHistory.at": lambda v, q: "none" if v is None else f"at {metres(v[0])}, yaw {v[0][2]:.2f} rad",
    "ego_pose:EgoPoseHistory.world": lambda v, q: "none" if v is None else f"{len(v[0])} objects on the map, first at {metres(v[0][0])}",
    # own sensors
    "onboard/alignment_tracker:AlignmentTracker.now": lambda v, q: "nothing yet" if v is None else estimate(v) + f", jitter {1e3 * v.jitter_std:.1f} ms",
    "onboard/alignment_tracker:AlignmentTracker.push_reference": lambda v, q: f"new estimates: {len(v)}",
    "onboard/alignment_tracker:AlignmentTracker.push_remote": lambda v, q: f"new estimates: {len(v)}, waiting for a report: {len(q['self']._values)}",
    "onboard/alignment_tracker:AlignmentTracker._pair": lambda v, q: f"steady filter believed, log R = {q['self'].log_r:.1f}" + (f", {estimate(v[-1])}" if v else ""),
    "onboard/alignment_tracker:AlignmentTracker._correct": lambda v, q: f"time {when(v[0])}, open steps {len(v[1])}, accepted {ms(q['self']._bases[-1][1])}",
    "onboard/alignment_tracker:AlignmentTracker._base": lambda v, q: f"accepted steps {ms(v)}", "onboard/alignment_tracker:AlignmentTracker._with_delay": lambda v, q: f"{ms(v[0])} {sd(v[1])}",
    "onboard/alignment_tracker:AlignmentTracker.reference": lambda v, q: f"{v._hi - v._lo} samples held",
    "onboard/alignment_tracker:AlignmentTracker.run": lambda v, q: f"{len(v)} answers, last {ms(v[-1, 1])} {sd(v[-1, 2])}",
    "onboard/offset_filter:OffsetFilter.push_remote": lambda v, q: f"blocks waiting for the reference: {len(q['self']._pending)}", "onboard/offset_filter:OffsetFilter._drain": lambda v, q: f"blocks worked off: {len(v)}, waiting: {len(q['self']._pending)}",
    "onboard/offset_filter:OffsetFilter.push_reference": lambda v, q: f"{len(v)} estimates", "onboard/offset_filter:OffsetFilter.reset": lambda v, q: f"{len(q['self'].centres)} cells, all equally likely",
    "onboard/offset_filter:OffsetFilter.update": lambda v, q: estimate(v) + f", mass {v.mass:.2f}", "onboard/offset_filter:OffsetFilter.estimate": lambda v, q: estimate(v) + f", mass {v.mass:.2f}",
    "onboard/offset_filter:OffsetFilter._lock": lambda v, q: "gain and bias start from this sample", "onboard/offset_filter:OffsetFilter.run": lambda v, q: f"{len(v)} estimates, last {ms(v[-1, 1])}",
    "onboard/offset_filter:PairModel.width_s": lambda v, q: f"{1e3 * v:.0f} ms", "onboard/offset_filter:_blocks": lambda v, q: f"{len(v[0])} blocks",
    "onboard/signal_buffer:SignalBuffer.view": lambda v, q: f"{len(v[0])} samples, no copy", "onboard/signal_buffer:SignalBuffer.push": lambda v, q: f"kept: {v}", "onboard/signal_buffer:SignalBuffer._compact": lambda v, q: f"{q['self']._hi} samples kept",
    "onboard/signal_buffer:integral": lambda v, q: f"{len(v[0])} samples with running integral", "onboard/signal_buffer:SignalBuffer.mean_and_slope": lambda v, q: f"mean {v[0]:.2f}, slope {v[1]:.2f}",
    "onboard/_kernels:_lookup": lambda v, q: f"value {v[0]:.3f}, integral {v[1]:.3f}", "onboard/_kernels:box": lambda v, q: f"mean {v[0]:.3f}, slope {v[1]:.3f}",
    "onboard/_kernels:bayes_step": lambda v, q: f"log likelihood {v[0]:.2f}, outlier {v[1]:.1%}", "onboard/_kernels:summarise": lambda v, q: f"{ms(v[0])} {sd(v[1])}, mass {v[2]:.2f}",
    "onboard/_kernels:init_cells": lambda v, q: f"{len(q['m'])} cells set", "onboard/_kernels:reopen_cells": lambda v, q: f"{q['h']:.2%} of the weight may be anywhere", "onboard/_kernels:blend": lambda v, q: f"{ms(v[0])} {sd(v[1])}",
    "onboard/_kernels:truncate_below": lambda v, q: f"offsets below {ms(q['floor'])} are ruled out", "onboard/_kernels:shift_cells": lambda v, q: f"steps of {', '.join(ms(x) for x in q['size'][:2])} with p = {', '.join(f'{x:.2g}' for x in q['prob'][:2])}",
    "onboard/_kernels:run_filter": lambda v, q: f"{len(v)} samples", "onboard/_kernels:run_filter_pair": lambda v, q: f"{len(v)} samples",
    "onboard/_kernels:cv_predict": lambda v, q: f"moved by {q['d'] if 'd' in q else 0:.3f} s to {metres(v[0])}", "onboard/_kernels:cv_update": lambda v, q: f"object at {metres(v[0])}",
    "onboard/stamp_monitor:StampMonitor.push": lambda v, q: f"{len(v)} report, stories open: {len(q['self']._hyps)}", "onboard/stamp_monitor:StampMonitor._plain": lambda v, q: "fits the rhythm" if v else "does not fit: ask _branch",
    "onboard/stamp_monitor:StampMonitor._branch": lambda v, q: f"{len(q['new'])} explanations tried, {len(q['self']._hyps)} kept, best p = {math.exp(q['self']._hyps[0].lw):.2f}, kind {('regular', 'bad stamp', 'clock step', 'phase', 'slower')[q['self']._hyps[0].past[-1][4]]}",
    "onboard/stamp_monitor:StampMonitor._extend": lambda v, q: f"grid at {when(v.c)}, period {1e3 * v.T:.1f} ms", "onboard/stamp_monitor:StampMonitor._adapt": lambda v, q: f"jitter {1e3 * q['self'].jitter_std:.2f} ms learned",
    "onboard/stamp_monitor:StampMonitor._release": lambda v, q: f"time {when(v.time)}, steps " + (", ".join(f"{ms(x)} (p = {p:.2f})" for p, x in v.steps) or "none"), "onboard/stamp_monitor:StampMonitor._raw": lambda v, q: "passed on unchanged",
    "onboard/stamp_monitor:StampMonitor._learn": lambda v, q: f"period {1e3 * q['self'].period_s:.1f} ms" if q["self"]._hyps else f"{len(q['self']._start)} messages seen, no rhythm yet",
    "onboard/stamp_monitor:StampMonitor._explain": lambda v, q: f"period {1e3 * v[0]:.0f} ms explains {v[1][1]:.0%}", "onboard/stamp_monitor:_cauchy": lambda v, q: "density with long tails",
    "onboard/stamp_monitor:StampMonitor._tick_prior": lambda v, q: f"{q['m']} periods passed: p = {math.exp(v):.2g}", "onboard/stamp_monitor:StampMonitor._late_density": lambda v, q: f"{ms(q['e'])} later than usual: density {math.exp(v):.2g}",
    "onboard/stamp_monitor:StampMonitor.newest": lambda v, q: f"{when(v[0])} on the old grid, doubt {1e3 * v[1]:.1f} ms", "onboard/stamp_monitor:StampMonitor.delay": lambda v, q: f"arrival minus stamp {ms(v[0])}",
    "onboard/stamp_monitor:StampMonitor.period_s": lambda v, q: f"{1e3 * v:.1f} ms", "onboard/stamp_monitor:StampMonitor.jitter_std": lambda v, q: f"{1e3 * v:.2f} ms", "onboard/stamp_monitor:StampMonitor.wander_std": lambda v, q: f"{1e3 * v:.1f} ms",
    "onboard/stamp_monitor:StampMonitor.open_step_prob": lambda v, q: f"{v:.0%}", "onboard/stamp_monitor:StampMonitor.flush": lambda v, q: f"{len(v)} reports", "onboard/stamp_monitor:StampMonitor.run": lambda v, q: f"{len(v)} reports",
    "onboard/wheel_slip:SlipModel.correct": lambda v, q: f"{len(v)} speeds without slip", "onboard/wheel_slip:box_mean": lambda v, q: f"{len(v)} means",
    "onboard/wheel_slip:ReferenceSpeed.run": lambda v, q: f"{len(v[0])} reference speeds", "onboard/wheel_slip:ReferenceSpeed.delay_s": lambda v, q: f"{v:.2f} s behind",
    **{f"onboard/wheel_slip:{n}": lambda v, q: f"{len(v)} ready" + (f", {v[-1][1]:.2f} m/s" if v else "") for n in ("ReferenceSpeed.push_accel", "ReferenceSpeed.push_wheel", "ReferenceSpeed._drain", "SlipCorrector.push_accel", "SlipCorrector.push_wheel", "SlipCorrector._drain")},
    # other vehicles
    "remote/arrival_monitor:ArrivalMonitor.push": lambda v, q: f"{len(v)} report, best stamp - arrival {ms(q['self']._best)}", "remote/arrival_monitor:ArrivalMonitor._settle": lambda v, q: f"{len(q['self']._known)} delays known",
    "remote/arrival_monitor:ArrivalMonitor._fit": lambda v, q: f"spread {1e3 * q['spread']:.0f} ms learned", "remote/arrival_monitor:_density": lambda v, q: f"table with {len(v)} steps of 2 ms", "remote/arrival_monitor:_posterior": lambda v, q: f"something changed: {v.sum():.0%}",
    "remote/arrival_monitor:ArrivalMonitor._weigh": lambda v, q: f"open change: {q['self']._change.sum():.0%}", "remote/arrival_monitor:ArrivalMonitor._is_clock": lambda v, q: f"a fall is the clock: {v[0]:.0%}",
    "remote/arrival_monitor:ArrivalMonitor._release": lambda v, q: "steps " + (", ".join(f"{ms(x)} (p = {p:.2f})" for p, x in v.steps[:1]) or "none"), "remote/arrival_monitor:ArrivalMonitor._slow": lambda v, q: f"{1e3 * v:.0f} ms",
    "remote/arrival_monitor:ArrivalMonitor.newest": lambda v, q: f"{when(v[0])}, doubt {1e3 * v[1]:.1f} ms", "remote/arrival_monitor:ArrivalMonitor.open_step_prob": lambda v, q: f"{v:.0%}",
    "remote/arrival_monitor:ArrivalMonitor.delay": lambda v, q: f"{ms(v[0])} {sd(v[1])}",
    "remote/remote_clock:causal_offset": lambda v, q: f"{ms(v[0])} {sd(v[1])}, bound {ms(q['stamp'] - q['arrival'])}", "remote/remote_clock:_log_normal": lambda v, q: f"{v:.2f}",
    "remote/remote_clock:RemoteClock.push_reference": lambda v, q: "handed to the motion filter", "remote/remote_clock:RemoteClock.push_remote": lambda v, q: f"fastest message: stamp - arrival {ms(q['self']._best)}", "remote/remote_clock:RemoteClock.fallen": lambda v, q: f"{1e3 * v:.0f} ms slower than usual",
    "remote/remote_clock:RemoteClock.now": lambda v, q: "nothing yet" if v is None else estimate(v) + " (" + ", ".join(f"{k} {p:.0%}" for k, p in q["self"].weights.items()) + ")",
    "remote/remote_clock:RemoteClock.now.seen": lambda v, q: f"motion agrees: {v:.2f}" if q.get("m") is not None else "no motion to compare", "remote/remote_clock:RemoteClock.now.joined": lambda v, q: f"{ms(v[0])} {sd(math.sqrt(v[1]))}",
    "remote/network_path:NetworkPath.observe": lambda v, q: f"{1e3 * (q['best'] - q['d']):.0f} ms slower than its fastest", "remote/network_path:NetworkPath.clock_step_probability": lambda v, q: f"it was the clock: {v:.0%}",
    "remote/network_path:NetworkPath.__init__": lambda v, q: "new network path", "remote/network_path:NetworkPath.forget": lambda v, q: "sender removed",
    "remote/late_messages:StampInterpretation.update": lambda v, q: f"stamp {q['age']:.2f} s old, clock behind: evidence {q['self'].evidence:+.1f}", "remote/late_messages:StampInterpretation._fit": lambda v, q: "nothing to compare" if v is None else f"log likelihood {v:.1f}",
    "remote/late_messages:StampInterpretation.behind": lambda v, q: f"{v:.2%}", "remote/late_messages:StampInterpretation.extra_variance": lambda v, q: f"adds {1e3 * math.sqrt(v):.1f} ms",
    "remote/late_messages:LateMessageClock.push": lambda v, q: f"{estimate(v)}, smallest delay {v.least_delay:.2f} s", "remote/late_messages:LateMessageClock._update_from_arrival": lambda v, q: "arrival time counts" if q["self"].sure else "ignored: clock not known yet", "remote/late_messages:LateMessageClock._new_delay": lambda v, q: f"after a change: {q['mean']:.2f} ± {q['std']:.2f} s",
    "remote/shared_objects:EgoObjectTracks.push": lambda v, q: f"{len(q['self']._t)} own detections held", "remote/shared_objects:EgoObjectTracks.at": lambda v, q: f"{len(v[0])} own objects at {when(q['t'])}",
    "remote/shared_objects:SharedObjectClock.push": lambda v, q: f"{estimate(v)}, position error {metres(v.pose)}", "remote/shared_objects:SharedObjectClock.now": lambda v, q: f"{estimate(v)}, position error {metres(v.pose)}, {v.shared} shared objects",
    "remote/shared_objects:SharedObjectClock._branch": lambda v, q: f"{len(q['self'].x)} explanations", "remote/shared_objects:SharedObjectClock._update_from_arrival": lambda v, q: f"{len(q['self'].x)} explanations weighed with the arrival time", "remote/shared_objects:SharedObjectClock._update_from_objects": lambda v, q: f"{q['self'].shared} shared objects found",
    "remote/shared_objects:SharedObjectClock._columns": lambda v, q: f"{len(q['self'].column)} own tracks remembered", "remote/shared_objects:SharedObjectClock._prune": lambda v, q: f"{len(q['self'].x)} explanations kept", "remote/shared_objects:SharedObjectClock._known": lambda v, q: f"{len(v[0])} explanations, delay >= 0",
    "remote/shared_objects:SharedObjectClock._answer": lambda v, q: f"best explanation {v[0].max():.0%}", "remote/shared_objects:SharedObjectClock.weights": lambda v, q: f"best explanation {v.max():.0%}", "remote/shared_objects:SharedObjectClock.change_probabilities": lambda v, q: percent(v),
    "remote/shared_objects:SharedObjectClock.correct_positions": lambda v, q: f"{len(v[0])} objects moved, first to {metres(v[0][0])}", "remote/shared_objects:SharedObjectClock.correct_position": lambda v, q: f"moved to {metres(v[0])}",
    "remote/_kernels:fit_tracks": lambda v, q: f"{len(v[0])} own objects at that moment", "remote/_kernels:match_objects": lambda v, q: f"{len(v[0])} pairs", "remote/_kernels:update_from_objects": lambda v, q: f"{len(q['x'])} explanations updated with {len(q['y'])} objects",
    "remote/_kernels:update_from_arrival": lambda v, q: f"stamp - arrival {ms(q['d'])} weighed", "remote/_kernels:enforce_causality": lambda v, q: "smallest delay kept above 0", "remote/_kernels:_solve": lambda v, q: f"log determinant {v:.2f}", "remote/_kernels:_log_cdf": lambda v, q: f"{v:.3f}",
    # fusion
    "object_fusion:ObjectFuser.add": lambda v, q: f"used: {v}", "object_fusion:ObjectFuser._slot_for": lambda v, q: f"slot {v}", "object_fusion:DelayedFuser.add": lambda v, q: f"inserted at {when(q['t'])}" if v else "too old",
    **{f"fusion:{n}.predict": lambda v, q: f"at {metres(v[0])}, speed ({v[0][2]:.1f}, {v[0][3]:.1f}) m/s, ± {math.sqrt(v[1][0, 0] + v[1][1, 1]):.2f} m" for n in ("ObjectFuser", "DelayedFuser")},
    "object_fusion:DelayedFuser._replay": lambda v, q: f"{len(q['self']._events) - q['i']} events replayed", "object_fusion:DelayedFuser._trim": lambda v, q: f"{len(q['self']._events)} events kept",
    "object_fusion:DelayedFuser._apply": lambda v, q: f"object at {metres(v[1])}", "object_fusion:DelayedFuser._propagate": lambda v, q: f"moved to {when(v[0])}",
}


class Watch:
    """Notes who calls whom inside ``tuahub``, and what comes back. ``focus``: one message is followed step by step."""

    def __init__(self):
        self.count, self.callers, self.result, self.where, self.part = Counter(), defaultdict(Counter), {}, {}, "drive"
        self.parts: dict[str, dict[str, int]] = defaultdict(Counter)  # which part of the example a function ran in
        self.steps: dict[str, list] = {}
        self._name, self._local = {}, threading.local()

    def name(self, code):
        if code not in self._name:
            f = Path(code.co_filename)
            ours = f.is_relative_to(HOME) and "<" not in code.co_name
            self._name[code] = f"{f.relative_to(HOME).with_suffix('').as_posix()}:{code.co_qualname.replace('.<locals>', '')}" if ours else None
            if ours:
                self.where[self._name[code]] = f"{f.relative_to(HOME.parent).as_posix()}:{code.co_firstlineno}"
        return self._name[code]

    def __call__(self, frame, event, value):
        if event not in ("call", "return"):
            return
        name = self.name(frame.f_code)
        if name is None:
            return
        s = self._local
        if not hasattr(s, "stack"):
            s.stack, s.focus = [], None
        if event == "call":
            self.count[name] += 1
            self.parts[name][self.part] += 1
            self.callers[name][s.stack[-1][0] if s.stack else "(you)"] += 1
            step = None
            if name == "service:Service._one":
                s.focus = self.wanted(frame.f_locals["x"])
                if s.focus is not None:
                    self.steps[s.focus] = []
            if s.focus is not None and len(self.steps[s.focus]) < 4000:
                step = [len(s.stack), name, None]
                self.steps[s.focus].append(step)
            s.stack.append((name, step))
        elif s.stack and s.stack[-1][0] == name:
            _, step = s.stack.pop()
            n = self.count[name]
            if step is not None or n < 3 or n % 97 == 0:
                try:
                    said = (EFFECT[name] if name in EFFECT and not isinstance(value, Aligned) else SAY[name](value, frame.f_locals) if name in SAY
                            else f"new {name.split(':')[1].split('.')[0]}" if name.endswith(".__init__") else "done" if value is None else short(value))
                except Exception as e:  # for example while an error is on its way
                    said = f"{short(value)} ({type(e).__name__})"
                if step is not None:
                    step[2] = said
                if step is not None or name not in self.result or not self.result[name][0]:
                    self.result[name] = step is not None, said
            if name == "service:Service._one":
                s.focus = None

    def wanted(self, x):
        """The message of each kind that is followed: the first one after the given time of the drive."""
        if self.part != "drive":
            return None
        for name, (stream, topic, at) in FOCUS.items():
            if x.stream == stream and x.topic == topic and name not in self.steps and x.arrival - T0 >= at and (stream != "v2x/stamps" or b'"id": 12' in x.raw):
                return name
        return None


FOCUS = {"gyro": ("", "gyro", 14.0), "gyro, completes a camera block": ("", "gyro", 14.03), "pose": ("", "pose", 14.0), "lidar": ("", "lidar", 14.0), "radar": ("", "radar", 14.0), "camera": ("", "camera", 14.0), "camera, first message after its clock jumped": ("", "camera", EVENT + 0.04), "camera/objects": ("", "camera/objects", 14.0),
         "station": ("v2x/cpm", "v2x/cpm", 14.0), "station after its clock jumped": ("v2x/cpm", "v2x/cpm", 22.0), "car": ("v2x/stamps", "v2x/stamps", 14.0),
         "car after its clock jumped": ("v2x/stamps", "v2x/stamps", 23.0),
         "truck": ("v2x/speed", "v2x/speed", 14.0), "bus": ("mobile/objects", "mobile/objects", 14.0)}


def sockets():
    """The same hub behind real sockets on this computer. The small servers come from the tests."""
    sys.path.insert(0, str(HOME.parent / "tests"))
    from brokers import KafkaBroker, MqttBroker
    from kafka import KafkaProducer
    from websockets.asyncio.server import serve

    def until(done, seconds=10.0):
        end = time.monotonic() + seconds
        while not done() and time.monotonic() < end:
            time.sleep(0.01)
        assert done(), "a local server did not answer"

    seen, report = {}, {}
    out = lambda a: seen.setdefault(a.message.source, a)
    now = lambda: time.time()
    with MqttBroker() as broker, Service(Hub(), [Mqtt("127.0.0.1", {"vanetza/out/cam": cam_json(LocalFrame(*PLACE), std=0.5)}, port=broker.port)], out,
                                      record=Recorder(Path(tempfile.mkdtemp()) / "live.tua")) as s:
        until(lambda: broker.filters)
        delta = int((now() - tuahub.SCALES["etsi"](0)) * 1e3) % 65536
        broker.call(broker.send, "vanetza/out/cam", json.dumps({"stationID": 21, "generationDeltaTime": delta, "referencePosition": {"latitude": 487665500, "longitude": 114259000},
            "basicVehicleContainerHighFrequency": {"speed": {"speedValue": 1250}, "heading": {"headingValue": 900}}}).encode())
        s.push(Message("wheel", s.clock(), s.clock()))
        until(lambda: "station 21" in seen and "wheel" in seen)
    report["mqtt"] = short(seen["station 21"])

    import asyncio
    loop, ready = asyncio.new_event_loop(), threading.Event()

    async def talk(socket):
        await socket.send(json.dumps({"id": 8, "t": now()}))
        await socket.wait_closed()

    async def serve_one():
        async with serve(talk, "127.0.0.1", 0) as server:
            report["port"] = server.sockets[0].getsockname()[1]
            ready.set()
            await end.wait()

    end = asyncio.Event()
    thread = threading.Thread(target=lambda: loop.run_until_complete(serve_one()), daemon=True)
    thread.start()
    ready.wait(10)
    with Service(Hub(), [WebSocket({f"ws://127.0.0.1:{report.pop('port')}/objects": Fields("t", source="cloud {id}")})], out):
        until(lambda: "cloud 8" in seen)
    loop.call_soon_threadsafe(end.set)
    thread.join(10)
    report["websocket"] = short(seen["cloud 8"])

    with KafkaBroker() as broker:
        address = f"127.0.0.1:{broker.port}"
        producer = KafkaProducer(bootstrap_servers=address)
        with Service(Hub(), [Kafka(address, {"objects": Fields("t", source="wheel {id}")})], out):
            for _ in range(80):  # the consumer reads what comes from now on, and starts somewhere in between
                producer.send("objects", json.dumps(dict(id=2, t=time.time())).encode(), partition=0).get(5)
                if "wheel 2" in seen:
                    break
                time.sleep(0.05)
        producer.close()
    report["kafka"] = short(seen["wheel 2"])
    return report


def by_hand():
    """What the hub does not call by itself: the reference made of wheels and accelerometer, and setting up a pair of sensors."""
    rng, t = np.random.default_rng(2), np.arange(0.0, 60.0, 0.02)
    v = 20 + 6 * np.sin(0.25 * t) + 2 * np.sin(0.9 * t)
    f = np.gradient(v, t)
    wheel, gnss = v * (1 + 0.0022 * f), v + rng.normal(0, 0.02, len(t))
    slip, lead = fit_slip([(t, wheel, t, f, t + 0.05, gnss)])  # the receiver is 50 ms late: that is found beside the slip
    anchor, speeds = ReferenceSpeed(slip), []
    for a, b, c in zip(t, wheel, f):
        speeds += anchor.push_accel(a, c) + anchor.push_wheel(a, b)
    q, s = np.array(speeds).T
    log = [(t[::2], turn(t[::2]), t[::4] + 0.1, turn(t[::4]) + rng.normal(0, 0.003, len(t[::4])))]
    model, _ = fit_pair(log, PairModel(noise=0.003, bias_walk=0.003, support_s=0.08), max_iter=15)
    model = calibrate_std(log, model)
    return dict(kappa=slip.kappa, kappa_true=0.0022, late=lead, late_true=0.05, wheel_error=float(np.abs(wheel - v).max()),
                anchor_error=float(np.abs(s - np.interp(q, t, v)).max()), noise=model.noise, noise_true=0.003), (t, wheel, f, log, model, anchor)


def recordings(t, wheel, f, log, model, anchor):
    """What only whole recordings, studies and tests use."""
    anchor.run(t, wheel, t, f)
    _ = anchor.delay_s
    AlignmentTracker(model, stamps=StampMonitor()).run(*log[0], arrivals=log[0][2] - 0.05)
    x = OffsetFilter(model)
    for a, b in zip(log[0][0][:400], log[0][1][:400]):
        x.push_reference(a, b)
    _ = x.noise_scale
    m = ArrivalMonitor()
    for a in np.arange(0, 5, 0.1):
        m.push(a, a + 0.05)
    m.delay()


def main():
    answers, watch, truth, causes, placed = [], Watch(), [], {}, []
    path = Path(tempfile.mkdtemp()) / "drive.tua"
    frames = drive()

    def out(a):
        name, t = a.message.source, a.message.arrival - T0
        answers.append((t, name, a.offset, a.std, a.witness))
        if name == "station 7":
            fuser.add(a, 4)  # the object that only the station sees
            x, P = fuser.predict(a.message.arrival)
            assert fuser.ready and fuser.fuser.ready
            p, raw = objects(t)[0][4], a.message.xy[4]
            placed.append((t, math.sqrt(P[:2, :2].trace()), float(np.hypot(*(x[:2] - p))), float(np.hypot(*(raw - p)))))
        if name in ("station 7", "car 12", "truck 5") and EVENT + 2 < t < EVENT + 3:
            causes[name] = hub.cause(name)

    threading.setprofile(watch)
    sys.setprofile(watch)
    try:
        watch.part = "start"
        warm_up()
        watch.part = "drive"
        hub, fuser, recorder = Hub(sources()), ObjectFuser(), Recorder(path)
        for f in frames:
            recorder.write(f)
        recorder.close()
        service = Service(hub, [Replay(path, {"": unpack, **decoders()})], out)
        service.start().join()
        hub.clocks["car 13"].heard -= 1000  # as if it had been silent for a long time
        hub._remove_inactive(T0 + LENGTH)
        w = hub.clocks["station 7"].filter
        watch.part = "sockets"
        wire = sockets()
        watch.part = "you"
        hand, rest = by_hand()
        watch.part = "recordings"
        w.correct_position([60.0, 10.0], [5.0, 0.0])
        recordings(*rest)
    finally:
        sys.setprofile(None)
        threading.setprofile(None)
    jump = lambda t: t >= EVENT
    true = {"camera": lambda t: CAMERA + CAMERA_JUMP * jump(t), "camera/objects": lambda t: CAMERA + CAMERA_JUMP * jump(t), "station 7": lambda t: STATION - JUMP_BACK * jump(t),
            "car 12": lambda t: 0.03 - JUMP_BACK * jump(t), "car 13": lambda t: -0.05, "car 14": lambda t: 0.07, "truck 5": lambda t: TRUCK, "bus 3": lambda t: BUS}
    for name, f in true.items():
        x = np.array([(t, o, s, f(t - (2.5 if name == "bus 3" else 0.06))) for t, n, o, s, _ in answers if n == name])
        for part, k in (("5 to 20 s", (x[:, 0] > 5) & (x[:, 0] < EVENT)), ("25 to 30 s", x[:, 0] > EVENT + 5)):
            truth.append(dict(source=name, when=part, truth_ms=1e3 * x[k, 3].mean(), answer_ms=1e3 * x[k, 1].mean(), error_ms=1e3 * np.abs(x[k, 1] - x[k, 3]).mean(),
                              std_ms=1e3 * x[k, 2].mean(), within_2_std=float(np.mean(np.abs(x[k, 1] - x[k, 3]) < 2 * x[k, 2])), witness=Counter(w for t, n, *_, w in answers if n == name and (5 < t < EVENT if part[0] == "5" else t > EVENT + 5)).most_common(1)[0][0]))
    placed = np.array(placed)
    k = placed[:, 0] > 5
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(dict(
        messages=dict(Counter(f.topic for f in frames)), answers=len(answers), lost=service.lost, broken=dict(service.broken), truth=truth, causes=causes,
        hidden_object=dict(aligned_m=float(placed[k, 2].mean()), as_sent_m=float(placed[k, 3].mean()), std_m=float(placed[k, 1].mean())), by_hand=hand, sockets=wire,
        functions={n: dict(where=watch.where[n], calls=watch.count[n], part=next(p for p in ("drive", "start", "sockets", "you", "recordings") if p in watch.parts[n]), callers=dict(watch.callers[n].most_common(6)), result=watch.result.get(n, (0, "?"))[1]) for n in sorted(watch.count)},
        steps=watch.steps), indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"{len(frames)} messages, {len(answers)} answers, {len(watch.count)} functions ran")
    for r in truth:
        print(f"{r['source']:16} {r['when']:11} truth {r['truth_ms']:+7.1f}  answer {r['answer_ms']:+7.1f} ± {r['std_ms']:.1f} ms  error {r['error_ms']:.1f}  within 2 std {r['within_2_std']:.0%}")
    print("causes", causes, "\nhidden object: aligned", placed[k, 2].mean().round(2), "m, as sent", placed[k, 3].mean().round(2), "m\nby hand", hand, "\nsockets", wire)


if __name__ == "__main__":
    main()
