"""Prepare the results of TUA for the GUI: numbers for the charts and sentences in Simplified Technical English."""
from __future__ import annotations

import math

import numpy as np

from .run import SETTLE, Result, clocks

POINTS = 500  # in one line of a chart
WITNESS = {
    "motion": "TUA compared the motion that this sensor measures with the motion of the reference sensor.",
    "objects": "TUA compared the vehicles of this source with the vehicles that the own sensors see.",
    "arrival": "TUA used the arrival times. A message cannot arrive before its measurement.",
    "delay": "TUA used the usual delay of the source, because other evidence was not available.",
    "stamp": "TUA accepted the time stamp of the source, because other evidence was not available.",
    "reference": "The clock of this source is the reference.",
}
NOT_FINITE = {"nan": None, "inf": None, "-inf": None}


def plain(x):
    """Change a value into a form that JSON accepts. Numbers that are not finite become empty."""
    if isinstance(x, dict):
        return {str(k): plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set)):
        return [plain(v) for v in x]
    if isinstance(x, np.ndarray):
        return plain(x.tolist())
    if isinstance(x, (bool, np.bool_)):
        return bool(x)
    if isinstance(x, (int, np.integer)):
        return int(x)
    if isinstance(x, (float, np.floating)):
        return float(f"{float(x):.7g}") if math.isfinite(x) else None
    return x if x is None or isinstance(x, str) else str(x)


def thin(x: np.ndarray, points: int = POINTS) -> np.ndarray:
    """Keep a limited number of rows. The first row and the last row stay."""
    return x if len(x) <= points else x[np.unique(np.linspace(0, len(x) - 1, points).round().astype(int))]


def ahead(offset_ms: float) -> str:
    """Tell a clock error in words."""
    if abs(offset_ms) < 0.5:
        return "correct to less than 1 ms"
    return f"{abs(offset_ms):.0f} ms {'ahead' if offset_ms > 0 else 'behind'}"


def line(x: np.ndarray) -> dict:
    """Give the columns of the clock error chart in milliseconds."""
    x = thin(x)
    return dict(t=x[:, 0], offset=1e3 * x[:, 1], std=1e3 * np.hypot(x[:, 2], x[:, 3]), truth=1e3 * x[:, 4])


def about_clock(name: str, c: dict, motion: bool = False) -> list[str]:
    """Describe the result of one source in sentences. ``motion``: the source also measures a motion that TUA can compare."""
    out = [f"At the end of the drive, the clock of \"{name}\" is {ahead(c['end_ms'])}. The standard deviation of this result is {c['end_std_ms']:.1f} ms."]
    out.append("TUA used the arrival times and the motion that this source measures." if motion and c["witness"] == "arrival" else WITNESS.get(c["witness"], ""))
    if math.isfinite(c["truth_ms"]):
        without = f" Without TUA, it is {c['error_as_sent_ms']:.0f} ms." if c["error_as_sent_ms"] > 1 else ""
        out.append(f"The true clock error at the end is {c['end_truth_ms']:.0f} ms. In the full drive, the mean error of the result is {c['error_ms']:.1f} ms.{without}")
        if c["error_ms"] > 3 * max(c["std_ms"], 1) and c["error_ms"] > 10:
            out.append("CAUTION: This error is much larger than the reported standard deviation. Do not use this result alone.")
    else:
        out.append("The true value is not known.")
    return [x for x in out if x]


def about(result: Result, clock: dict) -> list[str]:
    """Describe the result of a full drive in sentences."""
    d, n = result.drive, sum(len(x) for x in result.answers.values())
    out = [f"TUA used {len(d.rows)} messages from {len({m.source for m in d.rows})} sources. The drive is {d.length:.0f} seconds long.",
           f"TUA gave {n} answers in {result.seconds:.1f} seconds."]
    known = {k: c for k, c in clock.items() if math.isfinite(c["error_ms"])}
    if known:
        better = [k for k, c in known.items() if c["error_ms"] < c["error_as_sent_ms"]]
        out.append(f"The true clock error is known for {len(known)} sources. For {len(better)} of them, TUA made the time error smaller.")
        worse = [k for k, c in known.items() if c["error_ms"] > c["error_as_sent_ms"] + 1]
        for k in worse[:4]:
            out.append(f"For \"{k}\", the time error is larger with TUA. It is {known[k]['error_ms']:.0f} ms, and without TUA it is {known[k]['error_as_sent_ms']:.0f} ms.")
    s = result.fused
    if s and all(math.isfinite(s[k]["mean_error_m"]) for k in s) and "stamps as sent" in s:
        a, b = s["with TUA"], s["stamps as sent"]
        out.append(f"TUA put the vehicles of all sources on one map. The mean position error is {a['mean_error_m']:.2f} m. Without TUA, it is {b['mean_error_m']:.2f} m.")
    if not clock:
        out.append(f"The data are too short. TUA does not show a summary for the first {SETTLE:.0f} seconds.")
    return out


def _has_motion(d, name: str) -> bool:
    """Tell if the settings of a source contain a model of its motion."""
    from tuahub import Hub

    return Hub(d.sources).spec(name).model is not None


def as_json(result: Result) -> dict:
    """Give the full result of a drive for the GUI."""
    clock = clocks(result)
    d = result.drive
    sources = []
    for name, x in result.answers.items():
        n = sum(result.witness[name].values())
        sources.append(dict(name=name, messages=len(x), line=line(x), raw=dict(t=thin(x)[:, 0], late=-1e3 * thin(x)[:, 5]), clock=clock.get(name),
                            witness={k: v / n for k, v in result.witness[name].most_common()}, causes=[dict(t=t, **c) for t, c in result.causes.get(name, []) if c],
                            text=about_clock(name, clock[name], _has_motion(d, name)) if name in clock else ["The data of this source are too short for a summary."]))
    pictures = [dict(t=p["t"], car=p["car"], truth=p["truth"], **{k: [dict(number=q["number"], xy=q["xy"], v=q["velocity"], std=q["std"], sources=q["sources"]) for q in v] for k, v in p["tracks"].items()})
                for p in result.map]
    return plain(dict(name=d.name, dataset=d.dataset, length=d.length, messages=len(d.rows), signal=d.signal, notes=d.notes, seconds=result.seconds, text=about(result, clock), sources=sources, map=pictures, fused=result.fused))
