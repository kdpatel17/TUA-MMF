"""Run TUA on one drive and compare the answers with the truth."""
from __future__ import annotations

import math
import time
from collections import Counter
from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import linear_sum_assignment

from tuahub import Aligned, Hub, warm_up

from .drives import Drive, demo
from .object_map import ObjectMap

SETTLE = 5.0  # s at the start that are not scored
LAST = 3.0  # s at the end that give the final clock error


@dataclass
class Result:
    """All answers of TUA for one drive."""

    drive: Drive
    answers: dict[str, np.ndarray]  # source -> rows (time from start, offset, std, own error, truth, stamp minus arrival)
    witness: dict[str, Counter]  # source -> how frequently each type of evidence was used
    causes: dict[str, list]  # source -> (time, {"clock": p, "network": p, "position": p})
    map: list[dict] = field(default_factory=list)  # the fused map at some times
    fused: dict[str, dict] = field(default_factory=dict)  # position errors with TUA and with the stamps as sent
    seconds: float = 0.0  # time that the computer used


def as_sent(m) -> Aligned:
    """Give a message without a correction, to compare the results."""
    return Aligned(m, 0.0, 0.0, 0.0, "as sent", np.asarray(m.xy, float), m.velocity)


class _Score:
    """Compare the tracks with the true vehicles, 5 times each second."""

    def __init__(self, drive: Drive):
        self.drive, self.errors, self.found, self.wrong, self.true = drive, [], 0, 0, 0

    def tick(self, t: float, tracks: list[dict]) -> None:
        """Pair the tracks and the vehicles at the time ``t`` and note the distances."""
        _, truth = self.drive.objects(t)
        self.true += len(truth)
        if not len(truth) or not tracks:
            self.wrong += len(tracks)
            return
        d = np.hypot(*(np.array([k["xy"] for k in tracks])[:, None] - truth[None]).transpose(2, 0, 1))
        rows, cols = linear_sum_assignment(np.minimum(d, 4.0))
        good = d[rows, cols] < 4.0
        self.errors += d[rows, cols][good].tolist()
        self.found += int(good.sum())
        self.wrong += len(tracks) - int(good.sum())

    def result(self) -> dict:
        """Give the mean values."""
        e = np.array(self.errors)
        return dict(mean_error_m=float(e.mean()) if len(e) else math.nan, p95_error_m=float(np.quantile(e, 0.95)) if len(e) else math.nan,
                    found=self.found / self.true if self.true else math.nan, wrong_tracks=self.wrong / max(self.found + self.wrong, 1), pairs=len(e))


def run(drive: Drive, fuse: bool = True, compare: bool = True, map_every: float = 0.5) -> Result:
    """Send all messages of a drive through the hub, fuse the objects, and score the answers.

    ``compare`` also fuses the objects with the stamps as sent. ``map_every`` is the time between two pictures of the map, in seconds.
    """
    began, hub, zero = time.perf_counter(), Hub(drive.sources), drive.start
    fuse = fuse and any(m.xy is not None for m in drive.rows)
    maps = {"with TUA": ObjectMap(), **({"stamps as sent": ObjectMap()} if compare else {})} if fuse else {}
    scores = {k: _Score(drive) for k in maps} if drive.objects is not None else {}
    rows, witness, causes, pictures, tick, picture = {}, {}, {}, [], zero + SETTLE, zero
    poses = []
    for m, truth in zip(drive.rows, drive.truth):
        while fuse and m.arrival > tick:
            for k, s in scores.items():
                s.tick(tick, maps[k].now(tick))
            tick += 0.2
        if fuse and m.arrival > picture:
            pictures.append(dict(t=picture - zero, car=poses[-1] if poses else None, tracks={k: x.now(picture) for k, x in maps.items()},
                                 truth=drive.objects(picture)[1] if drive.objects is not None else None))
            picture += map_every
        a = hub.push(m)
        spec = hub.spec(m.source)
        if spec.kind == "pose":
            poses.append((float(m.origin[0]), float(m.origin[1]), float(m.value)))
        if a is None:
            continue
        if spec.kind != "reference":
            rows.setdefault(m.source, []).append((m.arrival - zero, a.offset, a.std, a.jitter_std, truth, m.stamp - m.arrival))
            witness.setdefault(m.source, Counter())[a.witness] += 1
            seen = causes.setdefault(m.source, [])
            if not seen or m.arrival - zero > seen[-1][0] + 0.5:
                seen.append((m.arrival - zero, hub.cause(m.source)))
        if maps and a.xy is not None and len(a.xy):
            maps["with TUA"].add(a)
            if compare:
                if m.in_car:  # the wrong stamp also selects a wrong pose of the car
                    world = hub.poses.world(m.xy, m.velocity, m.stamp)
                    raw = None if world is None else Aligned(m, 0.0, 0.0, 0.0, "as sent", world[0], world[1], None, world[2])
                else:
                    raw = as_sent(m)
                maps["stamps as sent"].add(raw)
    return Result(drive, {k: np.array(v) for k, v in rows.items()}, witness, causes, pictures, {k: s.result() for k, s in scores.items()}, time.perf_counter() - began)


def clocks(result: Result) -> dict[str, dict]:
    """Give one line for each source: the found clock error, the true one, and how frequently the reported range was correct."""
    out = {}
    for name, x in result.answers.items():
        k = x[:, 0] > SETTLE
        if not k.any():
            continue
        x = x[k]
        e = x[:, 1] - x[:, 4]
        known, last = np.isfinite(e), x[x[:, 0] > x[-1, 0] - LAST]
        out[name] = dict(messages=int(len(result.answers[name])), offset_ms=1e3 * float(np.median(x[:, 1])), std_ms=1e3 * float(np.median(x[:, 2])),
                         truth_ms=1e3 * float(np.median(x[known, 4])) if known.any() else math.nan,
                         error_ms=1e3 * float(np.abs(e[known]).mean()) if known.any() else math.nan,
                         error_as_sent_ms=1e3 * float(np.abs(x[known, 4]).mean()) if known.any() else math.nan,
                         inside_2_std=float(np.mean(np.abs(e[known]) < 2 * np.hypot(x[known, 2], x[known, 3]))) if known.any() else math.nan,
                         end_ms=1e3 * float(np.median(last[:, 1])), end_std_ms=1e3 * float(np.median(last[:, 2])), end_truth_ms=1e3 * float(np.median(last[:, 4])),
                         witness=result.witness[name].most_common(1)[0][0])
    return out


def load() -> None:
    """Load all compiled parts of TUA. If this occurs during a live run, the first messages wait."""
    warm_up()
    run(demo(3.0))
