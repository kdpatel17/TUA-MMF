"""Input data for TUA: one drive is a list of messages in the order of receipt.

A drive can come from nuScenes, from comma2k19, from a simulation, from a recording, or from your own file.
"""
from __future__ import annotations

import csv
import io
import json
import math
import pickle
from dataclasses import dataclass, field, fields
from functools import lru_cache
from pathlib import Path
from typing import Callable, Iterator

import numpy as np

from tuahub import Message, ReferenceSpeed, PairModel, Source

from .sensor_models import DELAY, LAG, MODELS, SLIP

HOME = Path(__file__).resolve().parent.parent


@dataclass
class Drive:
    """One drive: its messages, what is known about the sources, and the truth if there is one."""

    name: str
    dataset: str
    sources: dict[str, Source]
    rows: list[Message]
    truth: list[float]  # s, true clock error of each message. nan: not known
    notes: list[str] = field(default_factory=list)  # which part is real, which part is simulated
    objects: Callable[[float], tuple[np.ndarray, np.ndarray]] | None = None  # true numbers and positions at a time
    signal: str | None = None  # name of the reference signal: "speed" or "yaw rate"

    @property
    def start(self) -> float:
        """Give the time of the first message."""
        return self.rows[0].arrival if self.rows else 0.0

    @property
    def length(self) -> float:
        """Give the length of the drive in seconds."""
        return self.rows[-1].arrival - self.rows[0].arrival if self.rows else 0.0

    def cut(self, seconds: float) -> "Drive":
        """Give the first part of the drive."""
        n = sum(m.arrival - self.start <= seconds for m in self.rows)
        return Drive(self.name, self.dataset, self.sources, self.rows[:n], self.truth[:n], self.notes, self.objects, self.signal)


def _ordered(rows: list[tuple[float, int, Message, float]]) -> tuple[list[Message], list[float]]:
    """Put the messages in the order of receipt."""
    rows.sort(key=lambda r: r[:2])
    return [r[2] for r in rows], [r[3] for r in rows]


# ---- simulated drive -------------------------------------------------------------------------------------------------
class Demo:
    """A simulated drive that can continue without end. All errors are set here, so the truth is known.

    The car follows a road with the shape of an 8. Six vehicles use the same road, and one vehicle is parked.
    """

    CAMERA, STATION, TRUCK = 0.120, -0.080, 0.150  # s, clock errors
    CARS = {12: 0.03, 13: -0.05, 14: 0.07}
    WRONG = np.array([0.8, -0.4])  # m, position error of the station
    SPEED = PairModel(noise=0.05, bias_walk=0.01)
    TURN = PairModel(noise=0.001, bias_walk=0.003, support_s=0.08)

    def __init__(self, seed: int = 1):
        """Set the start value of the random numbers."""
        self.rng = np.random.default_rng(seed)

    @staticmethod
    def sources() -> dict[str, Source]:
        """Give the settings of all sources of this drive."""
        return {
            "gyro": Source("reference"), "radar": Source("reference"), "lidar": Source("reference"), "pose": Source("pose"),
            "camera": Source("own", model=Demo.TURN, reference="gyro", delay=(0.05, 0.01)), "camera/objects": Source("own", clock="camera"),
            "station *": Source("remote", delay=(0.05, 0.05)), "car *": Source("remote", delay=(0.05, 0.02), link="radio"),
            "truck *": Source("remote", model=Demo.SPEED, reference="radar", delay=(0.05, 0.02)), "bus *": Source("remote", late=15.0),
        }

    @staticmethod
    def error(source: str, t: float) -> float:
        """Give the true clock error of a source at a time. Two clocks jump and go back again."""
        kind, _, number = source.partition(" ")
        if kind.startswith("camera"):
            return Demo.CAMERA + 0.08 * (15 <= t % 60 < 45)
        if kind == "station":
            return Demo.STATION - 0.10 * (22 <= t % 60 < 52)
        if kind == "car":
            return Demo.CARS[int(number)] - 0.10 * (number == "12" and 22 <= t % 60 < 52)
        return Demo.TRUCK if kind == "truck" else 0.0

    @staticmethod
    def road(t: float, phase: float = 0.0, side: float = 0.0):
        """Give position, speed vector, yaw and yaw rate of a point that moves on the road."""
        q = t + phase
        x, y = 80 * math.sin(0.1 * q), 40 * math.sin(0.2 * q) + 0.6 * math.sin(0.9 * q)
        vx, vy = 8 * math.cos(0.1 * q), 8 * math.cos(0.2 * q) + 0.54 * math.cos(0.9 * q)
        ax, ay = -0.8 * math.sin(0.1 * q), -1.6 * math.sin(0.2 * q) - 0.486 * math.sin(0.9 * q)
        fast = math.hypot(vx, vy)
        return np.array([x - side * vy / fast, y + side * vx / fast]), np.array([vx, vy]), math.atan2(vy, vx), (vx * ay - vy * ax) / fast**2

    @staticmethod
    def objects(t: float) -> tuple[np.ndarray, np.ndarray]:
        """Give the true position and speed of all vehicles. The last one is parked."""
        moves = [Demo.road(t, p)[:2] for p in (3.0, 6.5, -4.0, 31.4, 36.0, 47.0)] + [(np.array([12.0, 14.0]), np.zeros(2))]
        return np.array([m[0] for m in moves]), np.array([m[1] for m in moves])

    def _seen(self, t: float, std: float, reach: float):
        """Give the vehicles near the car, as the car sees them."""
        p, _, yaw, _ = self.road(t)
        xy, _ = self.objects(t)
        near = np.flatnonzero(np.hypot(*(xy - p).T) < reach)
        R = np.array([[math.cos(yaw), -math.sin(yaw)], [math.sin(yaw), math.cos(yaw)]])
        return near.tolist(), (xy[near] - p) @ R + self.rng.normal(0, std, (len(near), 2))

    def second(self, k: int) -> list[tuple[float, int, Message, float]]:
        """Make all messages of second number ``k``."""
        rng, out = self.rng, []
        grid = lambda step, first=0.0: [k + first + step * i for i in range(int(round(1 / step)))]

        def add(source, delay, t, **what):
            e = self.error(source, t)
            out.append((t + delay, len(out), Message(source, t + delay, t + e, **what), e))

        for t in grid(0.02):
            p, _, yaw, turn = self.road(t)
            add("pose", 1e-4, t, value=yaw, origin=p)
            add("gyro", 2e-4, t, value=turn)
        for t in grid(0.05):
            add("radar", 3e-4, t, value=float(9 + 2 * math.sin(0.5 * t) + math.sin(1.3 * t) + rng.normal(0, 0.05)))
        for t in grid(0.1):
            ids, xy = self._seen(t, 0.1, 45.0)
            add("lidar", 0.05, t, xy=xy, ids=ids, in_car=True)
            add("truck 5", 0.05 + rng.exponential(0.015), t, value=float(9 + 2 * math.sin(0.5 * t) + math.sin(1.3 * t) + rng.normal(0, 0.05)))
        for i in range(math.ceil(k / 0.08 - 1e-9), math.ceil((k + 1) / 0.08 - 1e-9)):
            t = 0.08 * i
            late = 0.04 + rng.exponential(0.01)
            add("camera", late, t, value=float(self.road(t)[3] + rng.normal(0, 0.003)))
            if i % 3 == 0:
                ids, xy = self._seen(t, 0.3, 40.0)
                add("camera/objects", late + 0.001, t, xy=xy, ids=ids, in_car=True)
        for t in grid(0.2, 0.03):
            xy, v = self.objects(t)
            add("station 7", 0.05 + rng.exponential(0.015), t, xy=xy + self.WRONG + rng.normal(0, 0.2, xy.shape), velocity=v, std=np.full(len(xy), 0.3), origin=self.WRONG.copy())
        for number in self.CARS:
            for t in grid(0.2, 0.005 * number):
                add(f"car {number}", 0.05 + rng.exponential(0.015), t)
        for t in grid(0.5, 0.05):
            xy, v = self.objects(t)
            add("bus 3", 2.5 + rng.exponential(0.02), t, xy=xy[:4] + rng.normal(0, 0.2, (4, 2)), velocity=v[:4], std=np.full(4, 0.3), origin=xy[0])
        return out

    def stream(self) -> Iterator[tuple[Message, float]]:
        """Give messages without end, in the order of receipt. Times start at 0."""
        wait, k = [], 0
        while True:
            wait += self.second(k)
            k += 1
            wait.sort(key=lambda r: r[0])
            n = sum(r[0] < k for r in wait)  # later messages can still be overtaken
            yield from ((r[2], r[3]) for r in wait[:n])
            del wait[:n]


def demo(length: float = 40.0, seed: int = 1) -> Drive:
    """Make the simulated drive with a fixed length."""
    d, rows = Demo(seed), []
    for k in range(math.ceil(length)):
        rows += d.second(k)
    messages, truth = _ordered([r for r in rows if r[0] < length])
    return Drive("demo drive", "demo", d.sources(), messages, truth, ["All data in this drive are simulated.", "Thus the true clock error of each source is known."],
                 lambda t: (np.arange(7), Demo.objects(t)[0]), "yaw rate")


# ---- nuScenes --------------------------------------------------------------------------------------------------------
@lru_cache(1)
def _town() -> dict[str, list[np.ndarray]]:
    """Read the marked vehicles of all nuScenes scenes."""
    from evaluation import data, run_witness

    out = {s["name"]: s["tracks"] for s in run_witness.town()}
    for folder in ("nuscenes_trainval01", "nuscenes"):
        for name, d in data.vehicle_tracks(folder).items():
            out.setdefault(name, list(d["tracks"].values()))
    return out


@lru_cache(1)
def _cameras() -> dict[str, dict]:
    """Read the yaw rate that the front camera measured. Only some scenes have it."""
    from evaluation import data, run_uncertain

    out = {}
    for folder in ("nuscenes_trainval01", "nuscenes"):
        recs = [dict(np.load(f), name=f.stem.split("__")[1]) for f in sorted((data.CACHE / "nuscenes").glob(f"{folder}__*.npz"))]
        run_uncertain.add_frame_stamps(recs, folder)
        out.update({r["name"]: r for r in recs if len(r["cam_t"]) > 50})
    return out


def _can() -> Path:
    """Find the folder with the vehicle data of nuScenes."""
    from evaluation.data import ROOT

    return next((p for p in (ROOT / "nuscenes_trainval01" / "can_bus", ROOT / "nuscenes" / "can_bus") if p.is_dir()), ROOT / "nuscenes" / "can_bus")


def nuscenes_names() -> list[str]:
    """List all nuScenes scenes that have motion data."""
    return sorted(p.name[:-10] for p in _can().glob("scene-*_pose.json") if (_can() / p.name.replace("_pose", "_ms_imu")).exists())


def nuscenes(scene: str, clock_error: float = 0.1, step: float = 0.0) -> Drive:
    """Read one nuScenes scene. ``clock_error`` and ``step`` are in seconds and are added to the stamps of the examined sources."""
    from evaluation.run_uncertain import messages
    from evaluation.run_witness import smooth

    read = lambda kind: json.loads((_can() / f"{scene}_{kind}.json").read_text())
    imu, pose = read("ms_imu"), read("pose")
    rng, rows = np.random.default_rng(int(scene[-4:])), []
    t_imu, w_imu = np.array([r["utime"] for r in imu]) * 1e-6, np.array([r["rotation_rate"][2] for r in imu])
    t_pose, w_pose = np.array([r["utime"] for r in pose]) * 1e-6, np.array([r["rotation_rate"][2] for r in pose])
    xy, q = np.array([r["pos"][:2] for r in pose]), np.array([r["orientation"] for r in pose])
    yaw = np.unwrap(np.arctan2(2 * (q[:, 0] * q[:, 3] + q[:, 1] * q[:, 2]), 1 - 2 * (q[:, 2] ** 2 + q[:, 3] ** 2)))
    zero, end = max(t_imu[0], t_pose[0]), min(t_imu[-1], t_pose[-1])
    middle = 0.5 * (zero + end)
    wrong = lambda t: clock_error + step * (t >= middle)

    def add(source, arrival, t, e, **what):
        rows.append((float(arrival), len(rows), Message(source, float(arrival), float(t + e), **what), e))

    for t, w in zip(t_imu, w_imu):
        add("gyro", t, t, 0.0, value=float(w))
    for t, p, a in zip(t_pose, xy, yaw):
        add("pose", t, t, 0.0, value=float(a), origin=p)
    for t, w, late in zip(t_pose, w_pose, rng.exponential(0.005, len(t_pose))):
        add("localisation", t + 0.025 + late, t, wrong(t), value=float(w))
    sources = {"gyro": Source("reference"), "pose": Source("pose"), "localisation": Source("own", model=MODELS["localisation"], reference="gyro", delay=DELAY["localisation"], lag=LAG["localisation"])}
    notes = ["The yaw rate of the gyro, the yaw rate of the localisation and the position of the car are real.", "The transport delays are simulated."]
    camera = _cameras().get(scene)
    if camera is not None:
        for t, behind, w, late in zip(*messages(camera, "cam_w"), rng.exponential(0.01, len(camera["cam_t"]))):
            if zero < t < end:
                add("camera", t + 0.04 + late, t, wrong(t), value=float(w), behind=float(behind))
        sources["camera"] = Source("own", model=MODELS["camera"], reference="gyro", delay=DELAY["camera"], lag=LAG["camera"])
        notes.append("The yaw rate of the camera is real. It comes from the images.")
    tracks = [(tr, p) for tr in _town().get(scene, []) for p in [smooth(tr)] if p is not None]
    at = lambda t: [(i, np.array([np.interp(t, p[0], c) for c in p[1].T]), tr) for i, (tr, p) in enumerate(tracks) if p[0][0] <= t <= p[0][-1]]
    if tracks:
        place = lambda t: (np.array([np.interp(t, t_pose, c) for c in xy.T]), float(np.interp(t, t_pose, yaw)))
        station, off = place(middle)[0], rng.normal(0, 0.5, 2)
        for t in np.arange(zero, end - 0.1, 0.1):  # the own LiDAR
            p, a = place(t)
            R = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])
            seen = [(i, x) for i, x, tr in at(t) if np.hypot(*(x - p)) < 60 and (tr.shape[1] < 4 or tr[np.abs(tr[:, 0] - t).argmin(), 3] >= 5) and rng.random() < 0.9]
            z = np.array([x for _, x in seen]).reshape(-1, 2) + rng.normal(0, 0.2, (len(seen), 2))
            add("lidar", t + 0.05, t, 0.0, xy=(z - p) @ R, ids=[i for i, _ in seen], in_car=True)
        for t in np.arange(zero + 0.03, end - 0.2, 0.2):  # a station near the road
            now, then = at(t), dict((i, x) for i, x, _ in at(t + 0.05))
            seen = [(x, (then[i] - x) / 0.05) for i, x, _ in now if np.hypot(*(x - station)) < 60 and i in then]
            if seen:
                x, v = np.array([s[0] for s in seen]), np.array([s[1] for s in seen])
                add("station 1", t + 0.05 + rng.exponential(0.015), t, wrong(t), xy=x + off + rng.normal(0, 0.3, x.shape), velocity=v + rng.normal(0, 0.3, v.shape), std=np.full(len(x), 0.35), origin=station + off)
        sources |= {"lidar": Source("reference"), "station *": Source("remote", delay=(0.05, 0.03))}
        notes.append("The movement of all vehicles is real. The noise of the LiDAR objects and the station that sends objects are simulated.")
    else:
        notes.append("This scene has no marked vehicles. Thus it has no objects.")
    if clock_error or step:
        notes.append("The clock error is added to the stamps of the localisation, the camera and the station.")

    def objects(t):
        got = at(t)
        return np.array([i for i, _, _ in got], int), np.array([x for _, x, _ in got]).reshape(-1, 2)

    m, truth = _ordered(rows)
    return Drive(scene, "nuscenes", sources, m, truth, notes, objects if tracks else None, "yaw rate")


# ---- comma2k19 -------------------------------------------------------------------------------------------------------
SECOND_CAR = "99c94dc769b5d96e"  # number of the Honda Civic in the names of its drives


@lru_cache(2)
def _comma(second: bool = False) -> tuple[dict[str, dict], dict[str, float]]:
    """Read all comma2k19 parts of one car, and how old the GNSS data are at receipt, from the satellite time."""
    from evaluation import data

    if second:  # python -m evaluation.fetch_comma 3, then python -m evaluation.run_second_car
        folder = data.CACHE / "second_car" / "own"
        if not (folder / "comma2k19.pkl").exists():
            return {}, {}
        recs, times = (pickle.loads((folder / f).read_bytes()) for f in ("comma2k19.pkl", "comma_clock_times.pkl"))
    else:
        recs, times = data.comma2k19(), data.comma_times()
    old = {d["name"]: float(np.median(d["ublox_t"] - d["ublox_utc"]) - d["to_device"]) for d in times if len(d["ublox_t"])}
    return {r["name"]: r for r in recs}, old


def comma2k19_names(second: bool = False) -> list[str]:
    """List all comma2k19 parts of one car. Each part is one minute long."""
    return sorted(_comma(second)[0], key=lambda n: (n.rpartition("/")[0], int(n.rpartition("/")[2])))


def second_car_names() -> list[str]:
    """List the comma2k19 parts of the second car, a Honda Civic."""
    return comma2k19_names(True)


def comma2k19(name: str, clock_error: float = 0.0, step: float = 0.0) -> Drive:
    """Read one comma2k19 part. ``clock_error`` and ``step`` are in seconds and are added to the stamps of the examined sources."""
    recs, old = _comma(name.startswith(SECOND_CAR))
    r, rng, rows = recs[name], np.random.default_rng(0), []
    middle = 0.5 * (r["wheel_t"][0] + r["wheel_t"][-1])
    wrong = lambda t: clock_error + step * (t >= middle)
    anchor = ReferenceSpeed(SLIP["comma2k19"])
    signals = sorted([(t, 0, v) for t, v in zip(r["wheel_t"].tolist(), r["wheel_v"].tolist())] + [(t, 1, v) for t, v in zip(r["acc_t"].tolist(), r["acc_x"].tolist())])
    for now, kind, v in signals:
        for t, speed in (anchor.push_accel if kind else anchor.push_wheel)(now, v):
            rows.append((now, len(rows), Message("wheels", now, float(t), value=float(speed)), 0.0))
    age = old.get(name, math.nan)
    if not 0 < age < 0.5:  # the satellite time labels of some files are wrong
        age = math.nan
    for t, v in zip(r["ublox_t"].tolist(), r["ublox_v"].tolist()):
        rows.append((t, len(rows), Message("gnss", t, t + wrong(t), value=v), age + wrong(t)))
    for t, v, late in zip(r["pose_t"].tolist(), r["pose_v"].tolist(), rng.exponential(0.01, len(r["pose_t"])).tolist()):
        rows.append((t + 0.04 + late, len(rows), Message("fused pose", t + 0.04 + late, t + wrong(t), value=v), wrong(t)))
    sources = {"wheels": Source("reference"), "gnss": Source("own", model=MODELS["gnss"], reference="wheels"),
               "fused pose": Source("own", model=MODELS["fused pose"], reference="wheels", delay=DELAY["fused pose"], lag=LAG["fused pose"])}
    notes = ["The speeds of the wheels, of the GNSS receiver and of the fused pose are real.", "The receiver writes the time of receipt as its stamp. Thus its stamps are too new, also without an added error.",
             "Satellite time gives the true age of the GNSS data. The transport delay of the fused pose is simulated.", "This dataset has no objects."]
    if name.startswith(SECOND_CAR):
        notes.append("This is the second car. All settings come from the first car.")
    m, truth = _ordered(rows)
    return Drive(name, "comma2k19", sources, m, truth, notes, None, "speed")


# ---- your own data ---------------------------------------------------------------------------------------------------
KEYS = {f.name for f in fields(Message)}


def message(d: dict, arrival: float | None = None) -> Message:
    """Make a message from a dictionary. The names of the fields are the names in :class:`tuahub.Message`."""
    strange = set(d) - KEYS - {"truth"}
    if strange:
        raise ValueError(f"unknown field: {sorted(strange)[0]!r}. Known fields: {', '.join(sorted(KEYS))}")
    if "source" not in d or "stamp" not in d:
        raise ValueError("each message must have the fields 'source' and 'stamp'")
    if arrival is None and d.get("arrival") in (None, ""):
        raise ValueError("each message must have the field 'arrival'. This is the time when the car received the message")
    x = {k: v for k, v in d.items() if k in KEYS and v is not None and v != ""}
    for k in ("xy", "velocity", "std", "origin"):
        if k in x:
            x[k] = np.asarray(x[k], float)
    if "xy" in x:
        x["xy"] = x["xy"].reshape(-1, 2)
    for k in ("stamp", "value", "behind", "arrival"):
        if k in x:
            x[k] = float(x[k])
    x["source"], x["arrival"] = str(x["source"]), float(x["arrival"] if arrival is None else arrival)
    return Message(**x)


def source(d: dict) -> Source:
    """Make the settings of a source from a dictionary."""
    d = dict(d)
    if isinstance(d.get("model"), str):
        d["model"] = MODELS[d["model"]]
    elif isinstance(d.get("model"), dict):
        d["model"] = PairModel(**d["model"])
    if d.get("delay") is not None:
        d["delay"] = tuple(float(x) for x in d["delay"])
    return Source(**d)


def from_text(text: str, name: str = "your data", sources: dict | None = None) -> Drive:
    """Read your own messages. The text can be JSON, one JSON object for each line, or CSV with a title line.

    JSON can also be ``{"sources": {...}, "messages": [...]}``.
    """
    from tuahub.decoders import validate

    text = text.strip()
    if not text:
        raise ValueError("The input is empty. Write some messages, or open a file.")
    try:
        whole = json.loads(text) if text[0] in "[{" else None
    except json.JSONDecodeError:
        whole = None
    if isinstance(whole, dict) and "messages" in whole:
        rows, sources = whole["messages"], sources or whole.get("sources")
    elif whole is not None:
        rows = whole if isinstance(whole, list) else [whole]
    elif text[0] == "{":
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        rows = [{k.strip(): v for k, v in r.items() if k} for r in csv.DictReader(io.StringIO(text))]
    made = [(validate(message(r)), float(r.get("truth") or math.nan)) for r in rows]
    made.sort(key=lambda r: r[0].arrival)
    specs = {k: v if isinstance(v, Source) else source(v) for k, v in (sources or {}).items()}
    return Drive(name, "file", specs, [m for m, _ in made], [e for _, e in made], ["These data come from your file."])


def from_recording(path: str | Path, sources: dict[str, Source] | None = None, decoders: dict | None = None) -> Drive:
    """Read a recording that TUA wrote during a live run."""
    import msgpack

    from tuahub import unpack
    from tuahub.decoders import validate

    rows, decoders = [], {"": unpack, **(decoders or {})}
    with open(path, "rb") as f:
        for arrival, stream, topic, raw in msgpack.Unpacker(f, max_buffer_size=2**31 - 1):
            got = decoders.get(stream, message_json)(raw, arrival, topic)
            rows += [validate(m) for m in ([got] if isinstance(got, Message) else got)]
    side = Path(path).with_suffix(".json")
    if sources is None and side.exists():
        sources = {k: source(v) for k, v in json.loads(side.read_text(encoding="utf-8")).get("sources", {}).items()}
    return Drive(Path(path).stem, "recording", sources or {}, rows, [math.nan] * len(rows), ["These data come from a recording of a live run."])


def message_json(raw: bytes, arrival: float, topic: str = "") -> Message:
    """Decode one message that is a JSON object with the field names of :class:`tuahub.Message`."""
    return message({k: v for k, v in json.loads(raw).items() if k != "arrival"}, arrival)


def to_json(m: Message) -> str:
    """Write one message as a JSON object. :func:`message_json` can read it."""
    d = {f.name: getattr(m, f.name) for f in fields(Message)}
    return json.dumps({k: np.asarray(v).tolist() if isinstance(v, (np.ndarray, list, tuple)) else v for k, v in d.items()
                       if not (v is None or v is False or isinstance(v, float) and math.isnan(v))})


def load(name: str, **options) -> Drive:
    """Read a drive by its name: ``demo``, ``nuscenes/scene-0001``, ``comma2k19/<route>/<part>``, or the path of a file."""
    kind, _, rest = name.partition("/")
    if kind == "demo":
        return demo()
    if kind == "nuscenes":
        return nuscenes(rest, **options)
    if kind in ("comma2k19", "second_car"):
        return comma2k19(rest, **options)
    path = Path(name)
    return from_recording(path) if path.suffix == ".tua" else from_text(path.read_text(encoding="utf-8"), path.stem)
