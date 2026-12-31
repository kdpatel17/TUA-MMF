"""Run a part of TUA on selected input data: one method, one class, one module or one function.

``compare`` runs methods that find a clock error, each one alone, on the same source.
``observe`` starts a second Python process. This process runs TUA on the data and notes each call of the selected part, with its inputs and its output.
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import threading
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path

import numpy as np

from . import drives
from .catalogue import catalogue
from .drives import HOME, Drive
from .report import ahead, line, plain

SHIFT = 1.7e9  # s. The observer adds this to small times, to know a time from other numbers
CALLS, POINTS, LIMIT = 24, 600, 45.0  # shown calls, points of a chart, seconds of work


def data(spec: dict) -> Drive:
    """Read the input data that the user selected."""
    seconds = float(spec.get("seconds") or 0)
    if spec.get("text") is not None:  # an empty text is an error, and does not start the simulated drive
        d = drives.from_text(spec["text"])
    else:
        name = spec.get("name") or "demo"
        options = {k: float(spec[k]) / 1e3 for k in ("clock_error", "step") if spec.get(k) not in (None, "")} if name != "demo" and "/" in name and not name.endswith(".tua") else {}
        d = drives.load(name, **options)
    if not d.rows:
        raise ValueError("The input data have no messages.")
    return d.cut(seconds) if seconds > 0 else d


# ---- methods that find a clock error ---------------------------------------------------------------------------------
def _alone(d: Drive, source: str, begin, use):
    """Send the messages of one source and the reference messages to a method."""
    spec, rows, zero = _spec(d, source), [], d.start
    method, reference = begin(spec), _reference(d, spec, source)
    for m, truth in zip(d.rows, d.truth):
        if m.source == reference and not math.isnan(m.value) and hasattr(method, "push_reference"):
            method.push_reference(m.stamp, m.value)
        elif m.source == source:
            x = use(method, m, spec)
            if x is not None:
                rows.append((m.arrival - zero, x[0], x[1], 0.0, truth, m.stamp - m.arrival))
    return np.array(rows).reshape(-1, 6)


def _spec(d: Drive, source: str):
    """Find the settings of a source."""
    from tuahub import Hub

    return Hub(d.sources).spec(source)


def _reference(d: Drive, spec, source: str) -> str | None:
    """Find the reference sensor of a source."""
    if spec.model is None:
        return None
    if spec.reference is not None:
        return spec.reference.replace("{}", source)
    return next((n for n, s in d.sources.items() if s.kind == "reference"), None)


def _hub(d: Drive, source: str) -> np.ndarray:
    """Run the full hub and take the answers for one source."""
    from .run import run

    return run(d, fuse=False).answers.get(source, np.zeros((0, 6)))


def _tracker(d: Drive, source: str) -> np.ndarray:
    """Run the class AlignmentTracker alone."""
    from tuahub import AlignmentTracker, StampMonitor

    def use(f, m, spec):
        f.push_remote(m.stamp, m.value, m.arrival, m.count, m.behind)
        x = f.now()
        return None if x is None else (x.offset - spec.lag, x.std)

    return _alone(d, source, lambda spec: AlignmentTracker(spec.model, stamps=StampMonitor(), delay=spec.delay), use)


def _filter(d: Drive, source: str) -> np.ndarray:
    """Run the class OffsetFilter alone."""
    from tuahub import OffsetFilter

    def use(f, m, spec):
        f.push_remote(m.stamp, m.value)
        x = f.estimate()
        return x.offset - spec.lag, x.std

    return _alone(d, source, lambda spec: OffsetFilter(spec.model), use)


def _arrivals(d: Drive, source: str) -> np.ndarray:
    """Run the class RemoteClock alone, with arrival times and without motion."""
    from tuahub import RemoteClock

    def use(f, m, spec):
        f.push_remote(m.stamp, math.nan, m.arrival)
        x = f.now()
        return None if x is None else (x.offset, x.std)

    return _alone(d, source, lambda spec: RemoteClock(None, spec.delay or (0.05, 0.05)), use)


def _objects(d: Drive, source: str) -> np.ndarray:
    """Run the class SharedObjectClock on shared objects only. A hub without this source prepares the objects of the own sensors."""
    from tuahub import Hub, SharedObjectClock

    spec, hub, rows, zero = _spec(d, source), Hub(d.sources), [], d.start
    inside = spec.kind == "own" and any(m.in_car for m in d.rows if m.source == source)
    f = SharedObjectClock(hub.near if inside else hub.tracks, spec.delay or (0.05, 0.05), use_arrivals=False, **(dict(pose_std=(0.3, 0.005), pose_walk=(0.01, 1e-4)) if inside else {}))
    for m, truth in zip(d.rows, d.truth):
        if m.source != source:
            hub.push(m)
        elif m.xy is not None:
            origin = (0.0, 0.0) if inside else m.origin if m.origin is not None or not len(m.xy) else np.mean(m.xy, 0)
            x = f.push(m.stamp, m.arrival, m.xy, origin, None if inside else m.velocity, m.std)
            rows.append((m.arrival - zero, x.offset, x.std, 0.0, truth, m.stamp - m.arrival))
    return np.array(rows).reshape(-1, 6)


def _quickest(d: Drive, source: str) -> np.ndarray:
    """Use the message with the smallest delay. This is a simple method for a comparison, and it is not a part of TUA."""
    spec = _spec(d, source)
    delay, std = spec.delay or (0.05, 0.05)
    best = [-math.inf]

    def use(_, m, spec):
        best[0] = max(best[0], m.stamp - m.arrival)
        return best[0] + delay, std

    return _alone(d, source, lambda spec: None, use)


def _none(d: Drive, source: str) -> np.ndarray:
    """Accept the time stamps as they are."""
    return _alone(d, source, lambda spec: None, lambda _, m, spec: (0.0, 0.0))


METHODS = {
    "hub": dict(name="TUA (full hub)", part="hub:Hub", run=_hub, needs="any", text="The full hub uses all evidence that the messages of this source contain."),
    "tracker": dict(name="AlignmentTracker", part="onboard/alignment_tracker:AlignmentTracker", run=_tracker, needs="motion", text="This class uses the motion, the rhythm of the time stamps and the arrival times."),
    "filter": dict(name="OffsetFilter", part="onboard/offset_filter:OffsetFilter", run=_filter, needs="motion", text="This class uses only the motion. It does not find sudden clock changes quickly."),
    "arrivals": dict(name="RemoteClock", part="remote/remote_clock:RemoteClock", run=_arrivals, needs="any", text="Here this class uses only the arrival times. It needs a good value for the usual delay."),
    "objects": dict(name="SharedObjectClock", part="remote/shared_objects:SharedObjectClock", run=_objects, needs="objects", text="Here this class uses only the vehicles that this source and the own sensors see together."),
    "quickest": dict(name="Quickest message", part=None, run=_quickest, needs="any", text="This simple method is not a part of TUA. It uses the message with the smallest delay."),
    "none": dict(name="Time stamps as sent", part=None, run=_none, needs="any", text="This is the result without a correction. The clock error is set to zero."),
}


def sources(d: Drive) -> list[dict]:
    """List the sources of a drive, and the methods that can examine each source."""
    out = []
    for name in dict.fromkeys(m.source for m in d.rows):
        spec = _spec(d, name)
        rows = [m for m in d.rows if m.source == name]
        has = {"any": True, "motion": spec.model is not None and any(not math.isnan(m.value) for m in rows) and _reference(d, spec, name) is not None,
               "objects": any(m.xy is not None and len(m.xy) for m in rows) and any(m.ids is not None for m in d.rows if m.source != name)}
        out.append(dict(name=name, kind=spec.kind, messages=len(rows), motion=has["motion"], objects=has["objects"],
                        methods=[] if spec.kind in ("reference", "pose") else [k for k, v in METHODS.items() if has[v["needs"]]]))
    return out


def compare(d: Drive, source: str, methods: list[str]) -> dict:
    """Run some methods on the same source and compare their clock errors."""
    from .run import LAST, SETTLE

    can = next((s["methods"] for s in sources(d) if s["name"] == source), [])
    out = []
    for k in methods:
        if k not in can:
            raise ValueError(f"The method \"{METHODS[k]['name'] if k in METHODS else k}\" cannot use the source \"{source}\".")
        began = time.perf_counter()
        x = METHODS[k]["run"](d, source)
        seconds = time.perf_counter() - began
        late = x[x[:, 0] > SETTLE]
        last = late[late[:, 0] > late[-1, 0] - LAST] if len(late) else late
        e = late[:, 1] - late[:, 4]
        e = e[np.isfinite(e)]
        c = dict(offset_ms=1e3 * float(np.median(last[:, 1])), std_ms=1e3 * float(np.median(last[:, 2])), truth_ms=1e3 * float(np.median(last[:, 4])),
                 error_ms=1e3 * float(np.abs(e).mean()) if len(e) else math.nan) if len(late) else None
        text = [METHODS[k]["text"]]
        if c is None:
            text.append(f"The data are too short for a summary. TUA does not count the first {SETTLE:.0f} seconds.")
        else:
            text.append(f"At the end of the drive, the clock of \"{source}\" is {ahead(c['offset_ms'])}." + (f" The mean error is {c['error_ms']:.1f} ms." if len(e) else " The true value is not known."))
        out.append(dict(id=k, name=METHODS[k]["name"], part=METHODS[k]["part"], line=line(x) if len(x) else None, clock=c, text=text, seconds=seconds))
    known = [m for m in out if m["clock"] and math.isfinite(m["clock"]["error_ms"])]
    text = [f"All methods used the same {sum(m.source == source for m in d.rows)} messages of \"{source}\"."]
    if len(known) > 1:
        best = min(known, key=lambda m: m["clock"]["error_ms"])
        text.append(f"On these data, \"{best['name']}\" has the smallest mean error. One drive is not enough to select the best method.")
    return plain(dict(source=source, methods=out, text=text, notes=d.notes, name=d.name))


# ---- the observer ----------------------------------------------------------------------------------------------------
def find(target: str) -> dict:
    """Find a module, a class or a function in the catalogue."""
    for m in catalogue()["modules"]:
        if m["key"] == target:
            return dict(kind="module", id=m["key"], module=m, functions=[f["id"] for f in m["functions"]] + [f["id"] for k in m["classes"] for f in k["methods"]], item=m)
        for k in m["classes"]:
            if k["id"] == target:
                return dict(kind="class", id=k["id"], module=m, functions=[f["id"] for f in k["methods"]], item=k)
            for f in k["methods"]:
                if f["id"] == target:
                    return dict(kind="function", id=f["id"], module=m, functions=[f["id"]], item=f)
        for f in m["functions"]:
            if f["id"] == target:
                return dict(kind="function", id=f["id"], module=m, functions=[f["id"]], item=f)
    raise KeyError(f"TUA has no part with the name \"{target}\".")


def observe(target: str, spec: dict, timeout: float = 150.0) -> dict:
    """Run TUA in a second process and note all calls of the selected part."""
    x = find(target)
    compiled = [f for f in _functions(x) if any("njit" in d for d in f["decorators"])]
    env = dict(os.environ, NUMBA_DISABLE_JIT="1") if compiled else {k: v for k, v in os.environ.items() if k != "NUMBA_DISABLE_JIT"}
    env.update(PYTHONIOENCODING="utf-8", MKL_NUM_THREADS="1")
    try:
        p = subprocess.run([sys.executable, "-m", "tuarun.part_runner"], input=json.dumps(dict(target=x["id"], spec=spec, compiled=bool(compiled))), capture_output=True, text=True, encoding="utf-8",
                           cwd=HOME, env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError("The run was too long and TUA stopped it. Select a shorter part of the drive.") from None
    if p.returncode or not p.stdout.strip():
        raise RuntimeError((p.stderr.strip().splitlines() or ["The second process stopped without a result."])[-1])
    return json.loads(p.stdout.strip().splitlines()[-1])


def _functions(x: dict) -> list[dict]:
    """List the catalogue entries of all functions in a part."""
    if x["kind"] == "function":
        return [x["item"]]
    return x["item"].get("methods") or [*x["module"]["functions"], *(f for k in x["module"]["classes"] for f in k["methods"])] if x["kind"] == "module" else x["item"]["methods"]


class Observer:
    """Note the calls of the selected functions. Python starts this object at each call and at each return."""

    def __init__(self, functions: list[str], explain, compiled: bool = False):
        """Take the names of the functions and the module with the short texts."""
        self.wanted, self.explain, self.compiled = set(functions), explain, compiled
        self.count, self.callers, self.calls, self.points, self.step = Counter(), {}, {f: [] for f in functions}, {f: [] for f in functions}, dict.fromkeys(functions, 1)
        self.objects, self.made, self.now, self.used = {}, [], None, None
        self._names, self._lock = {}, threading.Lock()

    def name(self, code) -> str | None:
        """Give the name of a function in the catalogue. Other functions have no name here."""
        if code not in self._names:
            f, name = Path(code.co_filename), None
            if f.is_relative_to(HOME) and "<" not in code.co_name:
                place = f.relative_to(HOME).with_suffix("").as_posix()
                name = f"{place.removeprefix('tuahub/')}:{code.co_qualname.replace('.<locals>', '')}"
            self._names[code] = name
        return self._names[code]

    def __call__(self, frame, event, value):
        """Note one event."""
        if event not in ("call", "return"):
            return
        name = self.name(frame.f_code)
        if name not in self.wanted:
            return
        if event == "call":
            with self._lock:
                self.count[name] += 1
                n = self.count[name]
                up = frame.f_back
                while up is not None and self.name(up.f_code) is None:
                    up = up.f_back
                self.callers.setdefault(name, Counter())[self.name(up.f_code) if up is not None else "your program"] += 1
                if n % self.step[name] == 0 or n <= 3:
                    code = frame.f_code
                    names = code.co_varnames[:code.co_argcount + code.co_kwonlyargcount + bool(code.co_flags & 4) + bool(code.co_flags & 8)]
                    self.calls[name].append(dict(n=n, t=self.now, frame=id(frame), inputs=[[k, self.short(frame.f_locals.get(k))] for k in names if k not in ("self", "cls")], result=None, numbers={}))
                    if len(self.calls[name]) > POINTS:  # keep each second call
                        self.calls[name] = self.calls[name][:3] + self.calls[name][3::2]
                        self.step[name] *= 2
            return
        call = next((c for c in reversed(self.calls[name][-8:]) if c.get("frame") == id(frame)), None)
        if "self" in frame.f_locals:
            self.objects[name.rsplit(".", 1)[0]] = frame.f_locals["self"]
        if call is not None:
            call.pop("frame")
            call["result"], call["said"], call["numbers"] = self.short(value), self.say(name, value, frame.f_locals), numbers(value)

    def short(self, x) -> str:
        """Write a value in some words."""
        try:
            return self.explain.short(x)
        except Exception:
            return type(x).__name__

    def say(self, name: str, value, local) -> str | None:
        """Describe the effect of a call, if the module ``evaluation.explain`` has a text for it."""
        try:
            if name in self.explain.EFFECT:
                return self.explain.EFFECT[name]
            return self.explain.SAY[name](value, local) if name in self.explain.SAY else None
        except Exception:
            return None

    def keep(self, cls) -> None:
        """Note all new objects of a class that contains only data."""
        first = cls.__init__

        def __init__(this, *a, **k):
            first(this, *a, **k)
            self.count[cls.__name__] += 1
            if len(self.made) < 400 or self.count[cls.__name__] % 50 == 0:
                self.made.append((self.now, this))
                if len(self.made) > POINTS:
                    self.made = self.made[::2]

        cls.__init__ = __init__


def numbers(x, name: str = "result") -> dict[str, float]:
    """Take the numbers out of a result, for a chart."""
    if isinstance(x, (bool, np.bool_)):
        return {name: float(x)}
    if isinstance(x, (int, float, np.number)):
        v = float(x)
        return {name: v - SHIFT if 1e9 < v < 3e9 else v} if math.isfinite(v) and abs(v) < 1e12 else {}
    if hasattr(x, "__dataclass_fields__"):
        out = {}
        for k in x.__dataclass_fields__:
            v = getattr(x, k, None)
            if isinstance(v, (float, np.floating)) and math.isfinite(v):
                out |= {f"{k} (ms)": 1e3 * float(v)} if k in ("offset", "std", "jitter_std") else numbers(v, k)
        return out
    if isinstance(x, tuple) and 0 < len(x) <= 8:
        return {a: b for i, v in enumerate(x) if not isinstance(v, (tuple, list, dict)) and not (isinstance(v, np.ndarray) and v.size > 4) for a, b in numbers(v, f"value {i + 1}").items()}
    if isinstance(x, np.ndarray):
        return {f"{name}, item {i + 1}": float(v) for i, v in enumerate(np.ravel(x)[:4]) if np.issubdtype(x.dtype, np.number) and math.isfinite(v)} if x.size <= 4 else {"number of items": float(len(x))}
    if isinstance(x, (list, dict)):
        return {"number of items": float(len(x)), **(numbers(x[-1], "last item") if isinstance(x, list) and x else {})}
    return {}


def _shifted(d: Drive) -> Drive:
    """Move all times of a drive to the present, so that a time is different from all other numbers."""
    if d.start > 1e9:
        return d
    s = float(math.floor(SHIFT - d.start))
    d.rows = [replace(m, arrival=m.arrival + s, stamp=m.stamp + s) for m in d.rows]
    if d.objects is not None:
        old = d.objects
        d.objects = lambda t: old(t - s)
    return d


class _Recipes:
    """Different ways to use TUA. The observer selects the first one that uses the selected part."""

    def __init__(self, watch: Observer, explain, spec: dict):
        """Take the observer and the input data."""
        self.watch, self.explain, self.spec, self.end, self.cut = watch, explain, spec, time.monotonic() + LIMIT, None

    def selected(self) -> str:
        """Run the hub, the fusion and the comparison on the selected data."""
        return self._drive(self.spec)

    def demo(self) -> str:
        """Run the same on the simulated drive."""
        return self._drive({"name": "demo", "seconds": min(float(self.spec.get("seconds") or 20), 20)})

    def _drive(self, spec: dict) -> str:
        """Send all messages of a drive through the hub, and note the time of each message."""
        from tuahub import Hub, ObjectFuser

        from .object_map import ObjectMap

        with self.on():
            d = _shifted(data(spec))
            self.explain.T0 = d.start
            hub, fuser, tracks, last = Hub(d.sources), ObjectFuser(), ObjectMap(), None
            for m in d.rows:
                self.watch.now = m.arrival - d.start
                a = hub.push(m)
                if a is not None and a.xy is not None and len(a.xy):
                    fuser.add(a, 0)
                    tracks.add(a)
                    if last is None or m.arrival > last + 0.5:
                        tracks.now(m.arrival)
                        fuser.predict(m.arrival)
                        hub.cause(m.source)
                        last = m.arrival
                if time.monotonic() > self.end:
                    self.cut = m.arrival - d.start
                    break
            self.watch.now = None
        return f"TUA ran on the drive \"{d.name}\" and used {len(d.rows)} messages."

    def replay(self) -> str:
        """Write the drive into a recording, read it again, and run the service on it."""
        import tempfile

        from tuahub import Frame, Hub, Recorder, Replay, Service, unpack, pack

        with self.on():
            d = _shifted(data(self.spec))
            self.explain.T0 = d.start
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "drive.tua"
                w = Recorder(path)
                for m in d.rows:
                    w.write(Frame(m.arrival, "", m.source, pack(m)))
                w.close()
                Service(Hub(d.sources), [Replay(path, {"": unpack})], lambda a: None).start().join()
        return f"TUA wrote the drive \"{d.name}\" into a recording and read it again. The service ran on the recording."

    def example(self) -> str:
        """Run the service on the fixed example, with messages in V2X format and clock changes."""
        import tempfile

        from tuahub import Hub, Recorder, Replay, Service, unpack

        x = self.explain
        with self.on():
            x.T0 = 1766664000.0
            frames = [f for f in x.drive() if f.arrival - x.T0 < (24 if self.watch.compiled else 30)]
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "drive.tua"
                w = Recorder(path)
                for f in frames:
                    w.write(f)
                w.close()
                hub = Hub(x.sources())
                Service(hub, [Replay(path, {"": unpack, **x.decoders()})], lambda a: None).start().join()
                if "car 13" in hub.clocks:
                    hub.clocks["car 13"].heard -= 1000
                    hub._remove_inactive(x.T0 + x.LENGTH)
        return "These data do not start the selected part. Thus TUA used a fixed example with V2X messages and sudden clock changes."

    def sockets(self) -> str:
        """Run the service with small local servers for MQTT, WebSocket and Kafka."""
        with self.on():
            self.explain.sockets()
        return "This part is for network connections. Thus TUA used small local servers for MQTT, WebSocket and Kafka."

    def tools(self) -> str:
        """Run the functions for calibration and for wheel slip on a fixed example."""
        with self.on():
            self.explain.T0 = 0.0
            _, rest = self.explain.by_hand()
            self.explain.recordings(*rest)
        return "This part is a tool for calibration or for recordings. Thus TUA used a fixed example with wheel speed and yaw rate."

    def full_signal(self) -> str:
        """Run the filters on a full recorded signal in one step."""
        from tuahub import AlignmentTracker, OffsetFilter, StampMonitor

        with self.on():
            d = _shifted(data(self.spec))
            self.explain.T0 = d.start
            name = next((s["name"] for s in sources(d) if "tracker" in s["methods"]), None)
            if name is None:
                return ""
            spec = _spec(d, name)
            rows = [m for m in d.rows if m.source == name and not math.isnan(m.value)]
            known = [m for m in d.rows if m.source == _reference(d, spec, name) and not math.isnan(m.value)]
            log = [m.stamp for m in known], [m.value for m in known], [m.stamp for m in rows], [m.value for m in rows]
            OffsetFilter(spec.model).run(*log)
            AlignmentTracker(spec.model, stamps=StampMonitor()).run(*log, arrivals=[m.arrival for m in rows])
        return f"This function examines a full recorded signal in one step. TUA used the signal of \"{name}\" in the drive \"{d.name}\"."

    def small(self) -> str:
        """Start some functions directly that no example uses."""
        from tuahub import DelayedFuser, Mqtt, ObjectFuser, OffsetFilter, SCALES, StampMonitor, SharedObjectClock

        with self.on():
            self.explain.T0 = 0.0
            SCALES["iso"]("2026-12-26T12:00:00.250Z")
            a, b = (OffsetFilter(drives.Demo.TURN) for _ in range(2))
            for k in range(300):
                a.push_reference(0.02 * k, math.sin(0.02 * k))
                if k % 5 == 0:
                    a.push_remote(0.02 * k, math.sin(0.02 * k))
            b.copy_state(a)
            a.update(5.3, math.sin(5.3), moves=((0.5, 0.1),))  # with a probable clock change of 0.1 s
            _ = DelayedFuser(1).ready, ObjectFuser().ready
            w = SharedObjectClock()
            w.push(1.0, 1.05, np.array([[10.0, 0.0]]), (0.0, 0.0), np.array([[5.0, 0.0]]), np.array([0.3]))
            w.correct_position([10.0, 0.0], [5.0, 0.0])
            m = StampMonitor()
            for t in np.cumsum(np.random.default_rng(0).exponential(0.1, 60)).tolist():  # messages without a rhythm
                m.push(t, t + 0.05)
            Mqtt("127.0.0.1", {}).join()
        return "No drive starts this function. Thus TUA started it directly with some simple values."

    def start(self) -> str:
        """Load the compiled parts."""
        from tuahub import warm_up

        with self.on():
            warm_up()
        return "TUA loaded its compiled parts with a small internal example."

    def live(self) -> str:
        """Send the simulated drive through a local WebSocket server for some seconds."""
        from .live import collect_live

        with self.on():
            with collect_live() as r:
                for _ in r.updates(0.5, seconds=4):
                    r.latest(), r.tracks()
        return "This part is for live data. Thus TUA received the simulated drive for 4 seconds through a local WebSocket server."

    def full(self) -> str:
        """Run a full drive with all scores and prepare the page."""
        from . import report
        from .run import run

        with self.on():
            d = data(self.spec)
            self.explain.T0 = d.start if d.start > 1e9 else -1e9
            report.as_json(run(d))
            drives.from_text("\n".join(drives.to_json(m) for m in d.rows[:200]))
        return f"TUA ran on the drive \"{d.name}\", compared the answers with the truth and prepared the result."

    def on(self):
        """Switch the observer on for a part of the program."""
        return _On(self.watch)


class _On:
    """Switch the observer on and off."""

    def __init__(self, watch):
        """Take the observer."""
        self.watch = watch

    def __enter__(self):
        """Switch it on in this thread and in all new threads."""
        threading.setprofile(self.watch)
        sys.setprofile(self.watch)

    def __exit__(self, *_):
        """Switch it off."""
        sys.setprofile(None)
        threading.setprofile(None)


def _order(module: str, part: str | None, compiled: bool = False) -> list[str]:
    """Select the order in which the observer tries the recipes. Without the compiler, the calibration tools are too slow."""
    if compiled:
        return ["selected", "full_signal", "demo", "small"]
    if module.startswith("tuarun"):
        return ["live"] if module == "tuarun/live" else ["full", "selected", "live"]
    if module == "service":
        return ["replay", "sockets", "example"]
    if module in ("collectors", "decoders"):
        return ["replay", "sockets", "example", "small"] if part in ("sockets", None) else ["replay", "example", "sockets", "small"]
    first = ["start"] if part == "start" else ["tools"] if part in ("you", "recordings") else []
    return ["selected", *first, *(["small"] if part is None else []), "demo", "example", *([] if first == ["tools"] else ["tools"]), "small"]


def _work(job: dict) -> dict:
    """Run the recipes until one of them starts the selected part. This runs in the second process."""
    import numba  # noqa: F401  before evaluation.explain, which sets a variable for the compiler

    from evaluation import explain

    if not job["compiled"]:
        os.environ.pop("NUMBA_DISABLE_JIT", None)  # numba reads it again when it compiles a function
    x = find(job["target"])
    watch = Observer(x["functions"], explain, job["compiled"])
    import importlib

    base = f"{x['module']['package']}.{x['module']['id'].replace('/', '.')}"
    cls = getattr(importlib.import_module(base), x["item"]["name"]) if x["kind"] == "class" else None
    is_data = cls is not None and hasattr(cls, "__dataclass_fields__")
    if is_data:
        watch.keep(cls)
    if not job["compiled"]:  # load the compiled parts first, because the observer makes this step slow
        from .run import load

        load()
    recipes, text, used = _Recipes(watch, explain, job["spec"]), [], None
    part = next((f["part"] for f in _functions(x) if f.get("part")), None)
    for name in _order(x["module"]["key"], part, job["compiled"]):
        said = getattr(recipes, name)()
        if sum(watch.count.values()):
            used, text = name, [said]
            break
        if time.monotonic() > recipes.end + 60:
            break
    if used == "demo":
        text = ["The selected data do not start this part. Thus TUA used the simulated drive.", *text]
    if recipes.cut:
        text.append(f"The observer is slow. Thus it stopped after the first {recipes.cut:.1f} seconds of the drive.")
    return _answer(x, watch, used, text, cls if is_data else None, explain)


def _answer(x: dict, watch: Observer, used: str | None, text: list[str], cls, explain) -> dict:
    """Write the notes of the observer in a form for the GUI."""
    parts = []
    for f in _functions(x):
        n, calls = watch.count[f["id"]], [c for c in watch.calls[f["id"]] if c["result"] is not None]
        for c in calls:
            c.pop("frame", None)
        names = dict.fromkeys(k for c in calls for k in c["numbers"])
        chart = {k: [[c["t"] if c["t"] is not None else c["n"], c["numbers"][k]] for c in calls if k in c["numbers"]] for k in list(names)[:8]} if len(calls) > 2 else {}
        shown = calls if len(calls) <= CALLS else [calls[i] for i in np.unique(np.linspace(0, len(calls) - 1, CALLS).round().astype(int))]
        parts.append(dict(id=f["id"], name=f["name"], text=f["text"], calls=n, callers=watch.callers.get(f["id"], Counter()).most_common(5), by_time=any(c["t"] is not None for c in calls),
                          chart=chart, shown=[{k: c.get(k) for k in ("n", "t", "inputs", "result", "said")} for c in shown]))
    ran = [p for p in parts if p["calls"]]
    objects = []
    if cls is not None and watch.made:
        some = watch.made if len(watch.made) <= CALLS else [watch.made[i] for i in np.unique(np.linspace(0, len(watch.made) - 1, CALLS).round().astype(int))]
        objects = [dict(t=t, fields=[[k, watch.short(getattr(o, k, None))] for k in cls.__dataclass_fields__]) for t, o in some]
        text.append(f"TUA made {watch.count[cls.__name__]} objects of the class \"{cls.__name__}\".")
    state = []
    if x["kind"] == "class" and cls is None:
        o = next((o for k, o in watch.objects.items() if k == x["id"]), None) or next(iter(watch.objects.values()), None)
        if o is not None:
            attributes = getattr(o, "__dict__", None) or {k: getattr(o, k, None) for k in getattr(type(o), "__slots__", ())}
            state = [[k, watch.short(v)] for k, v in list(attributes.items())[:40]]
    if x["kind"] == "function" and ran:
        p = ran[0]
        times = "1 time" if p["calls"] == 1 else f"{p['calls']} times"
        text.append(f"The function \"{p['name']}\" ran {times}. " + (f"The program \"{p['callers'][0][0]}\" started it most frequently." if p["callers"] else ""))
        if p["shown"] and p["shown"][-1].get("said"):
            text.append(f"Last result: {p['shown'][-1]['said']}.")
        elif p["shown"]:
            text.append("It gave no value back." if p["shown"][-1]["result"] == "None" else f"Last result: {p['shown'][-1]['result']}.")
    elif ran:
        text.append(f"{len(ran)} of {len(parts)} functions of this {x['kind']} ran.")
    if used is None:
        text = ["TUA did not start this part with any of the examples.", "Read the description and the source code to know when TUA uses it."]
    return plain(dict(target=x["id"], kind=x["kind"], used=used, text=text, parts=parts, objects=objects, state=state))


if __name__ == "__main__":
    out, sys.stdout = sys.stdout, sys.stderr  # only the result goes to the output
    answer = _work(json.loads(sys.stdin.read()))
    print(json.dumps(answer), file=out)
