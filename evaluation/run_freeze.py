"""Is a frozen remote stream noticed? The remote value is held constant from the midpoint on.

    python -m evaluation.run_freeze

Reports how often ``coherent`` turns False after the freeze, how fast, and how often it does so
on the untouched recording. Recordings whose reference barely moves after the freeze are listed
separately: there a frozen sensor and a correct one look the same.
"""
from __future__ import annotations

import json
import pickle

import numpy as np

from evaluation.data import CACHE, RESULTS, comma2k19, nuscenes, split
from evaluation.run_clock import PAIRS, fault, reference, remote, waiting_time
from tuahub import AlignmentTracker


def main():
    slip, models = pickle.loads(CACHE.joinpath("models.pkl").read_bytes())
    mini = nuscenes("nuscenes")
    seen = {r["name"] for r in mini}
    test = dict(comma2k19=split([r for r in comma2k19() if np.std(r["pose_v"]) > 0.5])[1],
                nuscenes=split([r for r in nuscenes("nuscenes_trainval01") if r["name"] not in seen])[1] + mini)
    out = {}
    for ds, pairs in PAIRS.items():
        for name, (key, kind, *_) in pairs.items():
            hit, delay, false, skipped = [], [], [], 0
            wait = waiting_time(kind, models[ds, name])[1]
            for r in test[ds]:
                t, y = remote(r, key)
                if len(t) < 60:
                    continue
                anchor = reference(r, kind, slip[ds])[1]
                s, mid = fault(t, 0.0), 0.5 * (t[0] + t[-1])
                run = AlignmentTracker(models[ds, name]).run(*anchor, s, y)
                false.append(bool((run[:, 5] > 0.5).any()))
                after = anchor[1][anchor[0] > mid]
                if len(after) < 10 or np.std(after) < (0.5 if kind == "speed" else 0.02):
                    skipped += 1
                    continue
                run = AlignmentTracker(models[ds, name]).run(*anchor, s, np.where(t >= mid, y[np.searchsorted(t, mid)], y))
                k = np.flatnonzero((run[:, 5] > 0.5) & (run[:, 0] > mid))
                hit.append(len(k) > 0)
                if len(k):
                    delay.append(run[k[0], 0] + wait - mid)
            out[f"{ds} | {name}"] = dict(n=len(hit), detected=float(np.mean(hit)), median_delay_s=float(np.median(delay)) if delay else None,
                                         flagged_without_freeze=float(np.mean(false)), clean_n=len(false), too_little_motion=skipped)
            print(f"{ds} | {name}", out[f"{ds} | {name}"], flush=True)
    (RESULTS / "freeze.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
