"""Run TUA on a full dataset and write the results into ``results/runs/``.

    python -m tuarun dataset nuscenes
    python -m tuarun dataset comma2k19 --errors 0,100
"""
from __future__ import annotations

import csv
import gzip
import json
import math
import os
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import numpy as np

from . import drives
from .drives import HOME

RUNS = Path(os.environ.get("TA_RESULTS", HOME / "results")) / "runs"
NAMES = {"nuscenes": drives.nuscenes_names, "comma2k19": drives.comma2k19_names, "second_car": drives.second_car_names}
ERRORS = {"nuscenes": (0.0, 0.1), "comma2k19": (0.0, 0.1), "second_car": (0.0, 0.1)}  # s, added to the stamps


def one(job: tuple) -> dict:
    """Run one drive with one clock error. This function runs in a worker process."""
    from .run import clocks, run

    dataset, name, error, keep = job
    out = dict(drive=name, error_ms=1e3 * error)
    try:
        d = drives.load(f"{dataset}/{name}", clock_error=error)
        r = run(d, map_every=1e9)
    except Exception as e:  # one bad file must not stop the run
        return dict(out, failed=f"{type(e).__name__}: {e}")
    out.update(clocks=clocks(r), fusion=r.fused, messages=len(d.rows), length_s=d.length, seconds=r.seconds, notes=d.notes)
    if keep:
        out["answers"] = {k: v.tolist() for k, v in r.answers.items()}
    return out


def _mean(x) -> float:
    """Give the mean of all known values."""
    x = np.array([v for v in x if v is not None and math.isfinite(v)], float)
    return float(x.mean()) if len(x) else math.nan


def summarise(rows: list[dict]) -> dict:
    """Give the mean values of all drives, for each clock error and each source."""
    out = {}
    for error in sorted({r["error_ms"] for r in rows}):
        good = [r for r in rows if r["error_ms"] == error and "failed" not in r]
        sources = sorted({s for r in good for s in r["clocks"]})
        clock = {}
        for s in sources:
            x = [r["clocks"][s] for r in good if s in r["clocks"]]
            known = [q["error_ms"] for q in x if math.isfinite(q["error_ms"])]
            clock[s] = dict(drives=len(x), messages=sum(q["messages"] for q in x), offset_ms=float(np.median([q["offset_ms"] for q in x])),
                            truth_ms=float(np.median([q["truth_ms"] for q in x if math.isfinite(q["truth_ms"])])) if known else math.nan,
                            error_ms=_mean(known), median_error_ms=float(np.median(known)) if known else math.nan, error_as_sent_ms=_mean([q["error_as_sent_ms"] for q in x]),
                            below_20_ms=float(np.mean(np.array(known) < 20)) if known else math.nan, inside_2_std=_mean([q["inside_2_std"] for q in x]))
        fusion = {}
        for k in ("with TUA", "stamps as sent"):
            x = [r["fusion"][k] for r in good if r["fusion"].get(k, {}).get("pairs")]
            if x:
                n = np.array([q["pairs"] for q in x], float)
                fusion[k] = dict(drives=len(x), positions=int(n.sum()), **{m: float(np.average([q[m] for q in x], weights=n)) for m in ("mean_error_m", "p95_error_m", "found", "wrong_tracks")})
        both = [(r["fusion"]["with TUA"]["mean_error_m"], r["fusion"]["stamps as sent"]["mean_error_m"]) for r in good if r["fusion"].get("with TUA", {}).get("pairs") and r["fusion"].get("stamps as sent", {}).get("pairs")]
        if both:
            fusion["better in"] = float(np.mean([a < b for a, b in both]))
        out[f"{error:g}"] = dict(drives=len(good), messages=sum(r["messages"] for r in good), hours=sum(r["length_s"] for r in good) / 3600, clocks=clock, fusion=fusion)
    return out


def _table(head: list[str], rows: list[list]) -> list[str]:
    """Write a table for a text page."""
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head), *("| " + " | ".join(str(c) for c in r) + " |" for r in rows), ""]


def page(meta: dict) -> str:
    """Write the result page of a run."""
    f = lambda x, n=1, unit="": "not known" if x is None or not math.isfinite(x) else f"{x:.{n}f}{unit}"
    out = [f"# TUA on {'the full dataset' if meta['whole'] else 'a part of the dataset'} {meta['dataset']}", "",
           f"*Made on {meta['date']} with `python -m tuarun dataset {meta['dataset']}`. The run used {meta['minutes']:.0f} minutes.*", "",
           "This page shows what TUA found. It is not an experiment on new data: the settings of TUA came from a part of the same dataset.", ""]
    for error, s in meta["summary"].items():
        out += [f"## {'No clock error added' if float(error) == 0 else f'Clock error of {error} ms added'}", "",
                f"{s['drives']} drives, {s['messages']:,} messages, {60 * s['hours']:.0f} minutes of driving.", "", "### Clock error of each source", ""]
        out += _table(["Source", "Drives", "Found (median)", "True (median)", "Mean error with TUA", "Mean error of the stamps as sent", "Drives with less than 20 ms error", "Truth is in the reported range (2 std)"],
                      [[k, c["drives"], f(c["offset_ms"], 1, " ms"), f(c["truth_ms"], 1, " ms"), f(c["error_ms"], 1, " ms"), f(c["error_as_sent_ms"], 1, " ms"), f(100 * c["below_20_ms"], 0, " %"), f(100 * c["inside_2_std"], 0, " %")] for k, c in s["clocks"].items()])
        if s["fusion"]:
            out += ["### Position error of the fused vehicles", ""]
            out += _table(["Method", "Drives", "Positions", "Mean error", "95 % are below", "Vehicles found", "Tracks without a marked vehicle"],
                          [[k, c["drives"], f"{c['positions']:,}", f(c["mean_error_m"], 2, " m"), f(c["p95_error_m"], 2, " m"), f(100 * c["found"], 0, " %"), f(100 * c["wrong_tracks"], 0, " %")] for k, c in s["fusion"].items() if k != "better in"])
            out += [f"TUA gave the smaller mean error in {100 * s['fusion']['better in']:.0f} % of the drives.", ""]
            if float(error) == 0:
                out += ["The clocks are correct here. Thus the gain does not come from the time. It comes from the correction of the station position.", ""]
    out += ["## Which data are real", "", *(f"- {n}" for n in meta["notes"]), ""]
    if meta["dataset"] != "nuscenes":
        out += ["The true age of the GNSS data comes from satellite time. Some files have satellite time labels that are wrong by steps of 50 ms. Thus the error of the source `gnss` is an upper limit.", ""]
    if meta["failed"]:
        out += ["## Drives that did not run", "", *(f"- {k}: {v}" for k, v in meta["failed"].items()), ""]
    return "\n".join(out + ["Files: `clocks.csv` has one line for each drive, clock error and source. `fusion.csv` has one line for each drive, clock error and method. `summary.json` has the values of this page.", ""])


def run_dataset(dataset: str, errors: tuple[float, ...] | None = None, names: list[str] | None = None, limit: int | None = None, workers: int = 6,
                keep_answers: bool = False, tell=print, stop=lambda: False) -> Path:
    """Run TUA on all drives of a dataset. The result is the folder with the result files.

    ``errors``: clock errors in seconds that are added to the stamps. ``limit``: use only this number of drives, equally spread.
    ``keep_answers``: also write each answer of TUA. ``tell`` gets a line of text or a dictionary with the progress.
    """
    began, date = time.time(), datetime.now()
    names = names or NAMES[dataset]()
    if not names:
        raise FileNotFoundError(f"no drives of {dataset} found. Set the folder of the datasets in TA_DATASETS")
    whole = limit is None or limit >= len(names)
    if not whole:
        names = [names[i] for i in np.unique(np.linspace(0, len(names) - 1, limit).round().astype(int))]
    errors = ERRORS[dataset] if errors is None else errors
    folder = RUNS / f"{date:%Y-%m-%d_%H%M%S}_{dataset}{'' if whole else f'_{len(names)}_drives'}"
    jobs = [(dataset, n, e, keep_answers) for n in names for e in errors]
    drives.load(f"{dataset}/{names[0]}")  # makes the shared files in cache/ once, before the workers need them
    folder.mkdir(parents=True)
    rows, stopped = [], False
    os.environ.setdefault("MKL_NUM_THREADS", "1"), os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")  # one thread for each worker is faster
    with ProcessPoolExecutor(workers) as pool:
        todo = [pool.submit(one, j) for j in jobs]
        for f in as_completed(todo):
            r = f.result()
            if "answers" in r:
                (folder / "answers").mkdir(exist_ok=True)
                with gzip.open(folder / "answers" / f"{r['drive'].replace('/', '_')}_{r['error_ms']:g}ms.csv.gz", "wt", newline="") as g:
                    w = csv.writer(g)
                    w.writerow(["source", "time_s", "offset_s", "std_s", "own_error_s", "truth_s", "stamp_minus_arrival_s"])
                    w.writerows([k, *(f"{v:.6f}" for v in x)] for k, table in r.pop("answers").items() for x in table)
            rows.append(r)
            tell(dict(done=len(rows), all=len(jobs), drive=r["drive"], seconds=time.time() - began, failed=r.get("failed")))
            if stop():
                stopped = True
                pool.shutdown(cancel_futures=True)
                break
    rows.sort(key=lambda r: (r["drive"], r["error_ms"]))
    with open(folder / "clocks.csv", "w", newline="", encoding="utf-8") as g:
        lines = [dict(drive=r["drive"], added_error_ms=r["error_ms"], source=s, **c) for r in rows for s, c in r.get("clocks", {}).items()]
        w = csv.DictWriter(g, list(lines[0]) if lines else ["drive"])
        w.writeheader(), w.writerows(lines)
    lines = [dict(drive=r["drive"], added_error_ms=r["error_ms"], method=m, **c) for r in rows for m, c in r.get("fusion", {}).items()]
    if lines:
        with open(folder / "fusion.csv", "w", newline="", encoding="utf-8") as g:
            w = csv.DictWriter(g, list(lines[0]))
            w.writeheader(), w.writerows(lines)
    notes, empty = list(dict.fromkeys(n for r in rows for n in r.get("notes", ()) if not n.startswith("This scene"))), {r["drive"] for r in rows for n in r.get("notes", ()) if n.startswith("This scene")}
    if empty:
        notes.append(f"{len(empty)} of the drives have no marked vehicles. TUA used only the signals of these drives.")
    meta = dict(dataset=dataset, date=f"{date:%Y-%m-%d %H:%M}", minutes=(time.time() - began) / 60, drives=len(names), whole=whole and not stopped, stopped=stopped, errors_ms=[1e3 * e for e in errors],
                notes=notes, failed={r["drive"]: r["failed"] for r in rows if "failed" in r}, summary=summarise(rows))
    (folder / "summary.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    (folder / "summary.md").write_text(page(meta), encoding="utf-8")
    return folder


def runs() -> list[dict]:
    """List all finished runs, the newest one first."""
    out = []
    for f in sorted(RUNS.glob("*/summary.json"), reverse=True):
        m = json.loads(f.read_text(encoding="utf-8"))
        out.append(dict(name=f.parent.name, **{k: m[k] for k in ("dataset", "date", "minutes", "drives", "whole", "errors_ms")}))
    return out
