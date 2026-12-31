"""Does the result of ``run_hub`` depend on the clock error before the event?

    python -m evaluation.run_hub_start link|town [every]

**Added on 2026-12-25, after the held-out data had been scored.** In ``run_hub`` every sender with an event starts 30 ms ahead, so a clock
that goes back by 100 ms ends 70 ms behind. A method that mixes "went back" with "clock is right" can gain from that by luck. Here the same
frozen code runs from other starting errors. No rule was written for this, and nothing was changed after seeing it.
"""
from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from evaluation import run_hub as H
from evaluation import run_remote as R
from evaluation import run_witness as W
from evaluation.data import RESULTS, comma_times

USED = 0.03  # s, the starting error in run_hub
STARTS = (-0.10, -0.03, 0.0, 0.03, 0.10)
EVENTS = ("its clock goes 100 ms back", "network 100 ms slower for all", "network 100 ms slower for this sender alone")
SETUPS = ("own clock right, believed", "own 60 ms ahead, believed", "own 60 ms ahead, checked")
SCENARIO, CASES = R.scenario, dict(W.CASES)


def link(x):
    start, *x = x
    R.scenario = lambda v, o, case, seed, pool: SCENARIO(v, o, (*case[:2], start if case[2] == USED else case[2], case[3]), seed, pool)
    return dict(H.link(x), start=start)


def town(x):
    start, r = x
    W.CASES = {k: (start if v[0] == USED else v[0], *v[1:]) for k, v in CASES.items()}
    H.SETUPS = {k: v for k, v in H.SETUPS.items() if k in SETUPS}
    return start, H.town(r)


def main(what="link", every=1):
    began, file = time.time(), RESULTS / "hub_start.json"
    with ProcessPoolExecutor(H.WORKERS) as ex:
        if what == "link":  # as in run_hub.main, with two other senders
            recs, n = R.pairs(H.second_car()), 2
            pool = [np.clip(x - np.percentile(x, 1), 0, None) for d in comma_times()[::4] for x in [d["ublox_t"] - d["ublox_utc"]]]
            todo = []
            for i in range(0, len(recs), int(every)):
                rng = np.random.default_rng([i, 22])
                others = rng.choice([k for k in range(len(recs)) if k != i], max(H.OTHERS), replace=False).tolist()
                todo += [(s, e, n, i, [(*recs[k][:2], k) for k in (i, *others[:n])], pool) for s in STARTS for e in EVENTS]
            done, out = list(ex.map(link, todo, chunksize=4)), {}
            for e in EVENTS:
                for s in STARTS:
                    q = [d for d in done if d["event"] == e and d["start"] == s]
                    g, get = np.array([d["group"] for d in q]), lambda k: np.array([d["after"][k] for d in q])
                    out.setdefault(e, {})[f"{1e3 * s:+.0f}"] = dict(after={k: float(get(k).mean()) for k in q[0]["after"]}, covered=float(np.mean([d["covered"] for d in q])), pieces=len(q),
                                                                    **{f"vs {k}": H.against(get("hub"), get(k), g) for k in ("RemoteClock", "arrival times (Olson)")})
                    v = out[e][f"{1e3 * s:+.0f}"]
                    print(f"{e:44s} start {1e3 * s:+4.0f} ms  " + "  ".join(f"{k.split(' (')[0]} {x:5.1f}" for k, x in v["after"].items()) + f"  | vs RemoteClock {v['vs RemoteClock'][0]:+.1f} [{v['vs RemoteClock'][1]:+.1f}, {v['vs RemoteClock'][2]:+.1f}]")
        else:
            some, out = H.scenes("test")[:: int(every)], {}
            done = list(ex.map(town, [(s, r) for s in (-USED, USED) for r in some], chunksize=2))
            for s in (-USED, USED):
                q = [d for start, d in done if start == s]
                g = np.array([k for k, _ in q])
                rows = out[f"{1e3 * s:+.0f}"] = {}
                for setup in q[0][1]:
                    get = lambda c, k, setup=setup: np.array([o[setup][c].get(k, np.nan) for _, o in q])
                    rows[setup] = {c: {k: float(get(c, k).mean()) for k in ("ms", "ms_after", "covered")} for c in H.REMOTE}
                    print(f"start {1e3 * s:+3.0f} ms  {setup:32s}" + "".join(f"{rows[setup][c]['ms']:8.1f}" for c in H.REMOTE) + "   within 2 std" + "".join(f"{rows[setup][c]['covered']:6.2f}" for c in H.REMOTE))
                for c in H.REMOTE:
                    rows[SETUPS[2]][c]["ms vs believed"] = H.against(*(np.array([o[k][c]["ms"] for _, o in q]) for k in (SETUPS[2], SETUPS[1])), g)
    print(f"{time.time() - began:.0f} s")
    known = json.loads(file.read_text()) if file.exists() else {}
    file.write_text(json.dumps({**known, what: out, "code": H.fingerprint()}, indent=1))


if __name__ == "__main__":
    main(*sys.argv[1:])
