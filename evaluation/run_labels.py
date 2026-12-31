"""A real stamp fault, nothing injected: the satellite time of the camera frames in comma2k19.

    python -m evaluation.run_labels

``global_pose/frame_gps_times`` says in satellite time when each frame was taken. Within a file it runs
exactly parallel to the device clock. Between two files of one drive it often jumps by whole frames,
although the device clock shows that no frame is missing. Seen through the label alone, "one frame lost"
and "the clock stepped by 50 ms" are the same thing.

1. Which clock jumped? GNSS messages carry satellite time as well, so they show whether the device clock did.
   The last and first 10 s are compared. With 20 s one border is unclear, because the GNSS delay itself changed before it.
   The offset of the pose values against the car's own motion sensors shows whether these moved with the label.
2. Every border is replayed live, as a stream stamped with the labels. Who notices the fault?

The true time of a frame is its device time. When it was received is not logged, so a fixed delay of one frame is
assumed. The pose has a constant latency against the motion sensors, taken from the dev split as in ``run_uncertain``.
All drives are used. Nothing was tuned on these borders.
"""
from __future__ import annotations

import json
import pickle
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from evaluation.data import CACHE, RESULTS, comma2k19, comma_times
from evaluation.run_clock import reference
from evaluation.run_uncertain import CONSTANTS, LIMIT, Replay
from tuahub import AlignmentTracker, ReferenceSpeed, SlipModel, StampMonitor

BEFORE, AFTER = 40.0, 10.0  # seconds replayed before the border, seconds scored after it
CRAWL = 3.0  # m/s; below this mean speed the motion says next to nothing about time
FRAME = 0.05
MONITORS = {"label alone": False, "label and device clock": True}
TRACKERS = {"motion only": (False, ""), "motion and label": (True, ""), "motion, label and device clock": (True, "arrival")}


def borders(times):
    """Consecutive files of one drive."""
    drives = {}
    for d in times:
        drives.setdefault(d["group"], []).append(d)
    for files in drives.values():
        files.sort(key=lambda d: d["ublox_t"][0])
        yield from ((a, b) for a, b in zip(files, files[1:]) if 0 <= b["ublox_t"][0] - a["ublox_t"][-1] < 5)


def pose_offset(x):
    """Offset of the pose values against the car's own motion sensors, if the recording shows it clearly."""
    r, slip, model = x
    run = AlignmentTracker(model).run(*reference(r, "speed", slip)[1], r["pose_t"], r["pose_v"])
    return run[-1, 1] if len(run) >= 30 and run[-1, 2] < 0.012 else np.nan


def job(x):
    a, b, ra, rb, slip, model, constant = x
    jump = a["to_device"] - b["to_device"]  # label minus device clock, new minus old
    fastest = lambda d, k: np.percentile((d["ublox_t"] - d["ublox_utc"])[k], 10)  # leaves out late messages
    out = dict(jump=jump, clock=fastest(b, slice(100)) - fastest(a, slice(-100, None)),
               device_interval=b["frame_t"][0] - a["frame_t"][-1])
    t = np.r_[a["frame_t"], b["frame_t"]]
    first = b["frame_t"][0]
    k = (t > first - BEFORE) & (t < first + AFTER + 2)
    t = t[k]
    after = t >= first
    s, n = t + jump * after, int(np.argmax(after))
    for name, both in MONITORS.items():
        r = StampMonitor().run(s, t + FRAME if both else None)
        step = lambda q: sum(p for p, size in q.steps if abs(size) > 0.01)
        near = [q for q in r if abs(q.index - n) <= 2]
        out[name] = max(map(step, near)), min(1.0, max(q.missing for q in near)), sum(step(q) > 0.5 for q in r if abs(q.index - n) > 2)
    if ra is None or rb is None or np.std(np.r_[ra["pose_v"], rb["pose_v"]]) <= 0.5:
        return out
    sensors = {}
    for q, v in (("wheel_t", "wheel_v"), ("acc_t", "acc_x")):
        x = np.r_[ra[q], rb[q]]
        x, i = np.unique(x, return_index=True)
        w = (x > first - BEFORE) & (x < first + AFTER + 4)
        sensors[q], sensors[v] = x[w], np.r_[ra[v], rb[v]][i][w]
    _, anchor = reference(sensors, "speed", slip)
    out["speed"] = float(np.mean(sensors["wheel_v"]))
    y = np.interp(t, np.r_[ra["pose_t"], rb["pose_t"]], np.r_[ra["pose_v"], rb["pose_v"]])
    for name, (check, extra) in TRACKERS.items():
        run = Replay(AlignmentTracker(model, stamps=StampMonitor() if check else None), anchor, ReferenceSpeed(SlipModel(0.0)).delay_s, extra)
        est = run.feed(s, 0 * s, y, t + FRAME, 0 * s)[after & (t < first + AFTER)]
        e = np.abs(jump - est[:, 0] - constant)
        if np.isfinite(e).all():
            out[name] = float(e.mean()), float(np.mean(e > LIMIT)), float(np.mean(e < 2 * np.hypot(est[:, 1], est[:, 2])))
    return out


def main():
    slip, models = pickle.loads(CACHE.joinpath("models.pkl").read_bytes())
    recs = {r["name"]: r for r in comma2k19()}
    constant = json.loads(CONSTANTS.read_text())["comma2k19 | fused pose speed"]["tracker"]
    jobs = [(a, b, recs.get(a["name"]), recs.get(b["name"]), slip["comma2k19"], models["comma2k19", "fused pose speed"], constant)
            for a, b in borders(comma_times())]
    with ProcessPoolExecutor(7) as ex:
        rows = list(ex.map(job, jobs, chunksize=4))
        shown = [r for r in recs.values() if np.std(r["pose_v"]) > 0.5]
        offset = dict(zip((r["name"] for r in shown), ex.map(pose_offset, [(r, slip["comma2k19"], models["comma2k19", "fused pose speed"]) for r in shown], chunksize=4)))
    get = lambda key, i=None: np.array([r[key] if i is None else r[key][i] for r in rows])
    jump = get("jump")
    wrong = np.abs(jump) > 0.01
    frames = np.round(jump / FRAME).astype(int)
    clock = get("clock")  # if the label were right, the device clock would have changed by -jump
    mid = lambda x: round(1e3 * float(np.median(np.abs(x))), 2) if len(x) else None
    pose = np.array([offset.get(x[1]["name"], np.nan) - offset.get(x[0]["name"], np.nan) for x in jobs])
    clear = np.isfinite(pose)
    follows = np.sum(pose * jump, where=wrong & clear) / max(np.sum(jump**2, where=wrong & clear), 1e-12)
    out = dict(borders=len(rows), wrong_labels=int(wrong.sum()), by_whole_frames=int((np.abs(jump - FRAME * frames)[wrong] < 0.004).sum()),
               jumps_in_frames={str(k): int((frames[wrong] == k).sum()) for k in np.unique(frames[wrong])},
               device_interval_ms=[round(1e3 * float(q), 1) for q in (get("device_interval").min(), get("device_interval").max())],
               device_clock_change_ms={"at the jumps": mid(clock[wrong]), "at the other borders": mid(clock[~wrong]),
                                       "jumps where GNSS contradicts the label": int((np.abs(clock) < np.abs(clock + jump))[wrong].sum())},
               pose_offset_change_ms={"at the jumps": mid(pose[wrong & clear]), "at the other borders": mid(pose[~wrong & clear]), "jumps with clear motion": int((wrong & clear).sum()),
                                      "share of the jump that the pose follows": round(float(follows), 3)},
               monitor={}, tracker={})
    for m in MONITORS:
        p, lost, other = (get(m, i) for i in range(3))
        q = lambda x: [round(float(v), 3) for v in (x.min(), np.median(x), x.max())] if len(x) else None
        out["monitor"][m] = {"probability of a clock step at the jumps, min/median/max": q(p[wrong]), "the same at the other borders": q(p[~wrong]),
                             "jumps taken for lost frames": int((lost[wrong] > 0.5).sum()), "false steps inside the files": int(other.sum())}
    known = np.array([all(m in r for m in TRACKERS) for r in rows])
    moving = np.array([r.get("speed", 0.0) >= CRAWL for r in rows])
    for label, k in (("at the jumps", wrong & known), ("at the jumps, car moving", wrong & known & moving), ("at the other borders", ~wrong & known),
                     ("at the other borders, car moving", ~wrong & known & moving)):
        if not k.any():
            continue
        o = out["tracker"][label] = {"borders": int(k.sum()), "label trusted": {"mean_ms": 1e3 * float(np.abs(jump[k]).mean()), "wrong": float((np.abs(jump[k]) > LIMIT).mean())}}
        for m in TRACKERS:
            x = np.array([r[m] for r, q in zip(rows, k) if q])
            o[m] = {"mean_ms": 1e3 * float(x[:, 0].mean()), "median_ms": 1e3 * float(np.median(x[:, 0])), "wrong": float(x[:, 1].mean()), "coverage_2sd": float(x[:, 2].mean())}
    print(json.dumps(out, indent=1))
    (RESULTS / "labels.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
