"""The finished method on a second car: comma2k19 chunk 3, a Honda Civic.

    python -m evaluation.fetch_comma 3
    python -m evaluation.run_second_car

The scripts are the same as for the first car, only the folders differ. Two rounds:

own     settings learned on the development half of the new drives, held-out half scored once
first   all settings taken over from the first car, same held-out half

The seven ``rules`` were written before the data was fetched, ``added_rule`` after the second one had failed
(docs/04_second_car.md).
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys

from evaluation.data import CACHE, RESULTS

HOME, OUT = CACHE / "second_car", RESULTS / "second_car"
CLOCKS, OURS = ("fused pose speed", "raw GNSS speed"), "both, with arrival times"
STEP, STUCK, SLOWER, OLDER = "clock step +100 ms", "1 s of messages stuck, then a burst", "transport 100 ms slower", "data 100 ms older, stamps regular"
BORDERS = "probability of a clock step at the jumps, min/median/max", "the same at the other borders"


def rules(folder):
    """Every rule with its verdict and the numbers behind it."""
    slip, clock, live, lab = (json.loads((folder / f"{n}.json").read_text()) for n in ("slip", "clock", "uncertain_comma2k19", "labels"))
    k = [slip["kappa"][f"comma2k19 car, held-out, {r}"]["ci"] for r in ("fused pose", "raw GNSS")]
    wheel, imu = (slip["control_vs_raw_gnss"][s] for s in ("wheel", "imu"))
    window = [clock[f"comma2k19 | {c}"]["rows"]["test/ours"]["ci"] for c in CLOCKS]
    motion = [live[c][STEP][OURS]["ci"] for c in CLOCKS]
    arrival = [live[c][e][OURS]["ci_on_arrival"] for c in CLOCKS for e in (STUCK, SLOWER)]
    covered = [live[c][e][OURS]["coverage_2sd"] for c in CLOCKS for e in live[c] if e != OLDER]
    seen = lab["monitor"]["label and device clock"] if lab["wrong_labels"] else None
    return {
        "1 tyre slip makes the wheel speed look early": (all(x[0] > 0 for x in k), k),
        "2 it is slip, not a clock error": (wheel["ci"][0] > 0 and abs(imu["slope_ms_per_mps"]) < 0.5 * wheel["slope_ms_per_mps"],
                                            [wheel["slope_ms_per_mps"], wheel["ci"], imu["slope_ms_per_mps"], imu["ci"]]),
        "3 the tracker beats sliding windows": (all(x[1] < 0 for x in window), window),
        "4 arrival times help after a clock step": (all(x[1] < 0 for x in motion), motion),
        "5 better than stamping on arrival if messages are stuck or slower": (all(x[1] < 0 for x in arrival), arrival),
        "6 the reported uncertainty is roughly right": (all(0.80 <= x <= 0.99 for x in covered), [min(covered), max(covered)]),
        "7 wrong frame labels are noticed, no false alarm": (None if seen is None else seen[BORDERS[0]][0] > 0.5 and seen[BORDERS[1]][2] < 0.5,
                                                            [lab["wrong_labels"], lab["borders"]]),
    }


def added_rule(folder):
    """The road-slope test, developed on the first car after rule 2 had failed on the second."""
    q = json.loads((folder / "slope.json").read_text())
    passed, numbers = True, []
    for ref in ("fused pose", "raw GNSS"):
        wheel, clock = q[ref]["wheel, all drives"], q[ref]["imitated clock error"]
        slope, acceleration, limit = wheel["on road slope"]["ci"], wheel["on acceleration"]["ci"], max(0.0, clock["on road slope"]["ci"][1])
        passed &= slope[0] > limit and slope[0] < acceleration[1] and acceleration[0] < slope[1]
        numbers.append([slope, acceleration, limit])
    return {"8 it is slip: the wheels follow the road slope": (passed, numbers)}


def fingerprint():
    """Changes if any file of the method changes. Until 2026-12-26 it was taken over the package ``tempalign``, now ``tuahub/onboard``."""
    folder = CACHE.parent / "tuahub" / "own"
    return hashlib.sha256(b"".join(f.name.encode() + f.read_bytes() for f in sorted(folder.glob("*.py")))).hexdigest()[:16]


def study(name, *steps):
    env = dict(os.environ, TA_DATASETS=str(HOME), TA_CACHE=str(HOME / name), TA_RESULTS=str(OUT / name), OPENBLAS_NUM_THREADS="1", PYTHONUTF8="1")
    for d in (HOME / name, OUT / name):
        d.mkdir(parents=True, exist_ok=True)
    for s in steps:
        print(f"== {name}: {s}", flush=True)
        with open(OUT / name / f"{s.replace(' ', '_')}.txt", "w", encoding="utf-8") as log:
            subprocess.run([sys.executable, "-m", *f"evaluation.{s}".split()], env=env, stdout=log, stderr=subprocess.STDOUT, check=True, cwd=CACHE.parent)


def main():
    print("method", fingerprint())
    live = "run_uncertain comma2k19 dev", "run_uncertain comma2k19"
    study("own", "run_clock", "run_slip", "run_stamps", *live, "run_labels", "run_slope")
    (HOME / "first").mkdir(parents=True, exist_ok=True)
    shutil.copy(CACHE / "models.pkl", HOME / "first")
    for f in ("comma2k19.pkl", "comma_clock_times.pkl"):
        shutil.copy(HOME / "own" / f, HOME / "first")
    study("first", "run_clock keep", *live)
    verdicts()


def verdicts():
    out, added = ({k: {"passed": bool(v) if v is not None else None, "numbers": n} for k, (v, n) in f(OUT / "own").items()} for f in (rules, added_rule))
    (OUT / "rules.json").write_text(json.dumps({"method": fingerprint(), "rules": out, "added later": added}, indent=1))
    for k, r in {**out, **added}.items():
        print({True: "passed", False: "FAILED", None: "does not apply"}[r["passed"]], "|", k, "|", r["numbers"])


if __name__ == "__main__":
    main()
