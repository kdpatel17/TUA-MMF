"""How do real sensor clocks behave, and does the package see it correctly? Nothing is injected here.

    python -m evaluation.run_stamps

1. Every message stream of the three datasets goes through ``StampMonitor``. The recordings contain
   no known clock step, so every claimed one counts as false.
2. comma2k19 logs satellite time next to the device clock, which gives an independent truth: how much
   transport jitter does the monitor remove, and is the error it still claims the real one?
3. The same truth checks the offset that ``AlignmentTracker`` finds from the motion alone.
"""
from __future__ import annotations

import json
import pickle
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from evaluation.baseline import lag_search
from evaluation.data import CACHE, RESULTS, ROOT, comma2k19, comma_times, nuscenes_stamps, split
from evaluation.run_clock import reference
from tuahub import AlignmentTracker, StampMonitor

ms = lambda x: round(1e3 * float(x), 2)
robust = lambda x: 1.4826 * np.median(np.abs(x - np.median(x)))


def stream(a):
    name, t, arrival_stamped = a
    m = StampMonitor(arrival_stamped=arrival_stamped)
    r = m.run(t)
    p = np.array([sum(q for q, _ in x.steps) for x in r])
    gap = np.r_[0, np.diff(t)]
    return dict(name=name, n=len(t), hours=(t[-1] - t[0]) / 3600, period=np.median(np.diff(t)), jitter=m.jitter_std,
                passive=not m.regular, lost=sum(x.missing > 0.5 for x in r), steps=int((p > 0.5).sum()),
                largest=float(gap[p > 0.5].max(initial=0)))


def transport(d):
    """Arrival time of GNSS messages against the satellite time inside them."""
    m = StampMonitor(arrival_stamped=True)
    r = m.run(d["ublox_t"])
    k = slice(20, None)
    err = lambda x: (x - d["ublox_utc"] - np.median(x - d["ublox_utc"]))[k]
    raw, clean = err(d["ublox_t"]), err(np.array([x.time for x in r]))
    claimed = np.hypot([x.jitter_std for x in r], m.wander_std)[k]
    return (np.std(raw), np.std(clean), robust(raw), robust(clean), np.percentile(abs(raw), 95), np.percentile(abs(clean), 95),
            np.median(claimed), np.mean(abs(clean) < 2 * claimed), robust(clean) / m.jitter_std)


def latency(a):
    """GNSS latency found from the motion, and by lag search over the whole recording."""
    r, slip, model = a
    plain, anchor = reference(r, "speed", slip)
    t, v = r["ublox_t"], r["ublox_v"]
    if len(t) < 100:
        return None
    run = AlignmentTracker(model).run(*anchor, t, v)
    if len(run) < 12:
        return None
    return r["name"], run[-1, 1], lag_search(*plain, t[8:-8], v[8:-8])[0], lag_search(*anchor, t[25:-25], v[25:-25])[0], np.mean(r["wheel_v"])


def main():
    times, out = comma_times(), {"streams": {}, "transport": {}, "latency": {}}
    jobs = []
    for d in times[::2]:
        jobs += [("comma2k19 camera", d["frame_t"], False), ("comma2k19 GNSS, arrival time", d["ublox_t"], True),
                 ("comma2k19 GNSS, satellite time", d["ublox_utc"], False)]
    for folder, label in (("nuscenes_trainval01", "nuScenes part 1"), ("nuscenes", "nuScenes mini")):
        for channel, runs in nuscenes_stamps(folder).items() if (ROOT / folder).exists() else ():
            jobs += [(f"{label} {channel}", t, False) for t in runs]
    slip, models = pickle.loads(CACHE.joinpath("models.pkl").read_bytes())
    recs = [r for r in comma2k19() if np.std(r["pose_v"]) > 0.5]
    with ProcessPoolExecutor(7) as ex:
        rows = list(ex.map(stream, jobs, chunksize=8))
        parts = {k: np.array(list(ex.map(transport, v, chunksize=8))) for k, v in zip(("dev", "test"), split(times))}
        found = [x for x in ex.map(latency, [(r, slip["comma2k19"], models["comma2k19", "raw GNSS speed"]) for r in recs], chunksize=4) if x]
    print("what every claimed step is: false (nothing injected)")
    for n in dict.fromkeys(r["name"] for r in rows):
        q = [r for r in rows if r["name"] == n]
        total = sum(r["n"] for r in q)
        o = out["streams"][n] = dict(
            recordings=len(q), hours=round(sum(r["hours"] for r in q), 2), period_ms=ms(np.median([r["period"] for r in q])),
            jitter_ms=ms(np.median([r["jitter"] for r in q])), skipped_ticks_percent=round(100 * sum(r["lost"] for r in q) / total, 2),
            without_rhythm=sum(r["passive"] for r in q), false_steps=sum(r["steps"] for r in q), largest_gap_with_step_ms=ms(max(r["largest"] for r in q)))
        print(f"  {n:32s}", o)
    names = ("std_raw", "std", "robust_raw", "robust", "p95_raw", "p95", "claimed_std")
    for part, u in parts.items():
        o = out["transport"][part] = {**{k: ms(np.median(u[:, i])) for i, k in enumerate(names)}, "recordings": len(u),
                                      "coverage_2sd": round(float(np.mean(u[:, 7])), 3), "coverage_2sd_median": round(float(np.median(u[:, 7])), 3),
                                      "improved": round(float(np.mean(u[:, 1] < u[:, 0])), 3), "left_over_jitter": round(float(np.median(u[:, 8])), 2)}
        print("transport jitter against satellite time,", part, o)
    truth = {d["name"]: (np.median(d["ublox_t"] - d["ublox_utc"]) - d["to_device"], np.median(np.diff(d["ublox_utc"]))) for d in times}
    found = [x for x in found if x[0] in truth]
    tr = np.array([truth[x[0]] for x in found])
    e = np.array([x[1:4] for x in found]) - tr[:, :1]
    v = np.array([x[4] for x in found])
    for i, m in enumerate(("tracker", "lag search, wheel", "lag search, anchor")):
        k = np.abs(e[:, i] - np.median(e[:, i])) < 0.4
        found_ms = e[:, i] + tr[:, 0]
        fast = tr[:, 1] < 0.15
        own = np.r_[(found_ms - np.median(found_ms[fast]))[fast & k], (found_ms - np.median(found_ms[~fast]))[~fast & k]]
        # the dataset's device-to-satellite constant jumps between segments, so the scatter of the error is mostly the truth's
        o = out["latency"][m] = dict(n=int(k.sum()), error_median_ms=ms(np.median(e[k, i])), error_robust_ms=ms(robust(e[k, i])),
                                     scatter_around_receiver_constant_ms=ms(robust(own)), error_per_speed_ms=ms(np.polyfit(v[k], e[k, i], 1)[0]))
        print("GNSS latency against satellite time,", m, o)
    for hz, k in (("10 Hz", tr[:, 1] < 0.15), ("5 Hz", tr[:, 1] > 0.15)):
        o = out["latency"][hz] = dict(n=int(k.sum()), true_ms=ms(np.median(tr[k, 0])), tracker_ms=ms(np.median((e[:, 0] + tr[:, 0])[k])))
        print("receivers at", hz, o)
    (RESULTS / "stamps.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
