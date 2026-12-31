"""Turn results/*.json into readable pages, one for all datasets and one for the second car.   python -m evaluation.report"""
from __future__ import annotations

import json

import numpy as np

from evaluation.data import RESULTS

NAMES = {"window": "sliding window (baseline)", "window+anchor": "window + ReferenceSpeed", "filter, plain wheel": "filter without the anchor",
         "ours, no blending": "AlignmentTracker, no blending", "ours": "**AlignmentTracker**"}


def num(x, d=1):
    return "never" if x is None or not np.isfinite(x) else f"{x:.{d}f}"


def table(head, rows):
    return "\n".join(["| " + " | ".join(head) + " |", "|" + "---|" * len(head), *("| " + " | ".join(r) + " |" for r in rows)]) + "\n"


def ci(q, d=3):
    return f"{q['mean']:+.{d}f} [{q['ci'][0]:+.{d}f}, {q['ci'][1]:+.{d}f}]"


def live_cell(o):
    c = o["coverage_2sd"]  # a method without an uncertainty has none
    return f"{o['mean_ms']:.1f} ({'–' if c is None or not np.isfinite(c) else f'{c:.2f}'})"


def factor_part(factors):
    """How much every timing error costs, and what limits the estimate (docs/03)."""
    q, out = factors["tracking"], ["## Which timing factor matters most\n"]
    out.append(f"One timing error at a time on the camera stamps, {q['tracks']} vehicle tracks in {q['scenes']} nuScenes scenes, median relative speed "
               f"{q['median_relative_speed']:.1f} m/s. Position RMSE without any timing error: {1e3 * q['clean_rmse']:.0f} mm; with LiDAR alone: "
               f"{1e3 * q['lidar_only_rmse']:.0f} mm. The table shows the *rise* in RMSE in mm. \"Repaired\" uses the full chain; without any "
               f"fault it costs {1e3 * q['chain_without_any_fault']:.1f} mm.\n")
    mm = lambda x: f"{1e3 * x:.1f}"
    size = lambda f, x: f"{100 * x:g} %" if f == "messages lost" else f"{1e3 * x:g} ms"
    out.append(table(["factor", "size in practice", "ignored", "repaired", "ignored, faster than 5 m/s", "repaired, faster than 5 m/s", "same size (50 ms r.m.s.): ignored", "repaired"],
                     [[f, size(f, o["practical_size"]), *(mm(o[k]) for k in ("practical_ignored", "practical_corrected", "practical_ignored_fast", "practical_corrected_fast",
                                                                       "equal_ignored", "equal_corrected"))]
                      for f, o in sorted(q["factors"].items(), key=lambda x: -x[1]["practical_ignored"])]))
    out.append("Lost messages are given as a share (1 % in practice, 5 % in the last two columns). Where the practical sizes come from:\n")
    out.append("\n".join(f"- {f}: {o['source']}" for f, o in q["factors"].items()) + "\n")
    out.append("## What limits the offset estimate\n")
    out.append("Mean absolute error of the estimated offset in ms, second half of each recording, one disturbance at a time. Calm and lively: the third "
               "of the recordings with the least and the most change of motion.\n")
    for k, v in factors["offset"].items():
        out.append(f"### {k.replace(' | ', ': ')} ({v['recordings']} recordings)\n")
        out.append(table(["disturbance", "error mean", "median", "calm third", "lively third"],
                         [[d, *(num(o[x]) for x in ("mean_ms", "median_ms", "calm_third_ms", "lively_third_ms"))] for d, o in v.items() if isinstance(o, dict)]))
    return out


def live_part(live):
    """Every event against every method (docs/03)."""
    out = ["## Motion and message sequence together, live\n"]
    out.append("Timing error of each message in the 10 s after an event, mean per recording in ms; in brackets how often the truth lies within two reported "
               "standard deviations (ideal 0.95). Arrival times are simulated: real sequences of varying delay on top of a smallest delay of 20 to 80 ms, drawn "
               "anew for each recording. The raw GNSS is the exception, its stamps are real arrival times. The rival that stamps on arrival therefore never "
               "sees the faults injected into this pair.\n")
    for k, v in live.items():
        methods = list(next(iter(v.values())))[1:]
        out.append(f"### {k} ({next(iter(v.values()))['n']} recordings)\n")
        out.append(table(["event", *methods], [[e, *(live_cell(o[m]) for m in methods)] for e, o in v.items()]))
    return out


def stream_part(stamps):
    """What the monitor sees in untouched message streams."""
    out = ["## Real clocks, nothing injected\n"]
    out.append(table(["stream", "recordings", "hours", "median interval (ms)", "jitter std (ms)", "messages after a skipped or lost period", "clock steps claimed (all false)"],
                     [[k, str(s["recordings"]), num(s["hours"], 2), num(s["period_ms"], 2), num(s["jitter_ms"], 2), f"{s['skipped_ticks_percent']:.2f} %", str(s["false_steps"])]
                      for k, s in stamps["streams"].items()]))
    s = stamps["transport"]["test"]
    out.append(f"Transport jitter of GNSS messages against satellite time, held-out half ({s['recordings']} recordings):\n")
    out.append(table(["", "std (ms)", "robust std (ms)", "95th percentile (ms)"], [["time of arrival", num(s["std_raw"], 2), num(s["robust_raw"], 2), num(s["p95_raw"], 1)],
                                                                             ["after `StampMonitor`", num(s["std"], 2), num(s["robust"], 2), num(s["p95"], 1)]]))
    out.append(f"The monitor claims {s['claimed_std']:.2f} ms; {s['coverage_2sd']:.0%} of the messages lie within two of its standard deviations. It improves "
               f"{s['improved']:.1%} of the recordings.\n")
    out.append("Latency of the GNSS speed. *Satellite time*: arrival minus the time in the message, linked to the device clock by the dataset's frame labels. *Motion*: found by "
               "`AlignmentTracker`. It includes any delay inside the receiver.\n")
    out.append(table(["receivers", "recordings", "satellite time (ms)", "motion (ms)"],
                     [[k, str(o["n"]), num(o["true_ms"]), num(o["tracker_ms"])] for k in ("10 Hz", "5 Hz") for o in [stamps["latency"][k]] if o["n"] > 1]))
    return out


def label_part(q):
    """The wrong satellite times of the camera frames."""
    c, inside = q["device_clock_change_ms"], q["device_interval_ms"]
    out = ["## A real stamp fault: the satellite time of the camera frames in comma2k19\n"]
    if not q["wrong_labels"]:
        return out + [f"`global_pose/frame_gps_times` does not jump at any of the {q['borders']} borders between consecutive files.\n"]
    whole = q.get("by_whole_frames", q["wrong_labels"])
    how = "by whole frames" if whole == q["wrong_labels"] else f"(by whole frames in {whole} cases)"
    out.append(f"`global_pose/frame_gps_times` jumps {how} at {q['wrong_labels']} of {q['borders']} borders between consecutive files, although the device clock "
               f"shows exactly one frame interval at every border ({inside[0]:.1f} to {inside[1]:.1f} ms). GNSS messages confirm the device clock: its change against satellite time is "
               f"{c['at the jumps']:.1f} ms (median) at these borders and {c['at the other borders']:.1f} ms at the others. They contradict the label at "
               f"{c['jumps where GNSS contradicts the label']} of the {q['wrong_labels']} borders. Size of the jumps in frames of 50 ms: "
               + ", ".join(f"{int(k):+d} ({n} times)" for k, n in q["jumps_in_frames"].items()) + ".\n")
    c = q["pose_offset_change_ms"]
    out.append(f"The pose values do not move with the label either: their offset against the car's own motion sensors changes by {c['at the jumps']:.1f} ms (median) at the "
               f"{c['jumps with clear motion']} jumps with clear motion and by {c['at the other borders']:.1f} ms at the other borders. So only the label is wrong.\n")
    keys = [k for k in next(iter(q["monitor"].values())) if k.startswith("prob")]
    counts = ["jumps taken for lost frames", "false steps inside the files"]
    keys.append("the same at the other borders")
    out.append(table(["what `StampMonitor` sees", *(k.replace(", min/median/max", "") for k in keys), *counts],
                     [[m, *(" / ".join(f"{x:.2f}" for x in v[k]) if v[k] else "–" for k in keys), *(str(v[k]) for k in counts)] for m, v in q["monitor"].items()]))
    out.append("Probabilities are given as minimum / median / maximum over the borders. Live replay of the same borders, 10 s after each, borders with some change of speed. *Car moving*: mean speed of at least 3 m/s.\n")
    out.append(table(["used to find the time", *(f"{w}, {o['borders']}: mean / median error (ms), wrong by > 20 ms, within 2 std" for w, o in q["tracker"].items())],
                     [[m, *(f"{o[m]['mean_ms']:.1f} / {o[m]['median_ms']:.1f}, {o[m]['wrong']:.0%}, {o[m]['coverage_2sd']:.2f}" if "median_ms" in o[m] else
                            f"{o[m]['mean_ms']:.1f}, {o[m]['wrong']:.0%}" for o in q["tracker"].values())] for m in list(next(iter(q["tracker"].values())))[1:]]))
    return out


def clock_part(clock):
    """The offset from the motion alone, with faults injected (docs/02)."""
    out = ["## Clock offset from the motion alone\n",
           "Injected fault: 120 ms + 300 ppm drift + 5 ms jitter. *Error* is the RMSE per recording in ms; *Δ* is the difference "
           "in mean error from the baseline with a 95% interval; *coverage* is how often the true offset lies in the reported 95% interval; "
           "*recovery* is the median time from the step until the live error is back within 20 ms for good; \"never\" means not within the recording "
           "for at least half of the recordings.\n"]
    for blk, title in (("rows", "held-out half"), ("mini", "10-scene nuScenes mini set alone")):
        for k, v in clock.items():
            if k == "slip_kappa" or blk not in v:
                continue
            rows = [r for m, r in v[blk].items() if m.startswith("test/") and not m.endswith("detector")]
            names = [m[5:] for m in v[blk] if m.startswith("test/") and not m.endswith("detector")]
            out.append(f"### {k.replace(' | ', ': ')} ({title}, {rows[0]['n']} recordings)\n")
            out.append(table(["method", "error mean", "median", "Δ vs baseline [95% CI]", "coverage", "first std < 20 ms (s)",
                              "recovery 50 / 100 / 200 ms (s)"],
                             [[NAMES[m], num(r["mean"]), num(r["median"]),
                               f"{r['delta']:+.1f} [{r['ci'][0]:.1f}, {r['ci'][1]:.1f}]" if "ci" in r else "", f"{r['cov95']:.2f}",
                               num(r["usable_after_s"]), " / ".join(num(r[f"recovery_s_{q}"]) for q in (50, 100, 200))]
                              for m, r in zip(names, rows)]))
    out.append("## Step alarms (held-out half)\n")
    out.append(table(["pair", "hours", "false alarms", "detected 50 / 100 / 200 ms", "median delay (s)", "mean L", "mean tempered L"],
                     [[k.replace(" | ", ": "), num(d["hours"], 2), str(d["alarms_total"]),
                       " / ".join(f"{d[f'detected_{q}']:.0%}" for q in (50, 100, 200)),
                       " / ".join(num(d[f"delay_{q}"]).replace("never", "–") for q in (50, 100, 200)), num(d["mean_L"], 2), num(d["mean_L_tempered"], 2)]
                      for k, v in clock.items() if k != "slip_kappa" for d in [v["rows"]["test/detector"]]]))
    return out


def slip_part(slip):
    """Tyre slip (docs/01)."""
    out = ["## Tyre slip as a phantom clock offset (comma2k19)\n"]
    out.append(table(["slip constant fitted on", "n", "κ (s²/m) [95% CI]", "latency of the reference (ms)"],
                     [[k, str(r["n"]), f"{r['kappa']:.4f} [{r['ci'][0]:.4f}, {r['ci'][1]:.4f}]", num(r["reference_latency_ms"])]
                      for k, r in slip["kappa"].items()]))
    out.append(table(["recordings", "signal", "median lead (ms)", "robust sd", "slope in ms per m/s [95% CI]", "by speed 0–10 / 10–20 / 20–27 / 27–31 / 31–40 m/s"],
                     [[f"{p} ({q['n']})", s, num(q[s]["median_ms"]), num(q[s]["robust_sd"]),
                       f"{q[s]['slope_ms_per_mps']:+.2f} [{q[s]['ci'][0]:+.2f}, {q[s]['ci'][1]:+.2f}]", " / ".join(f"{x:.0f}" for x in q[s]["by_speed"])]
                      for p, q in slip["native_lag"].items() for s in ("wheel", "slip corrected")]))
    out.append("Control against the raw GNSS Doppler speed:\n")
    out.append(table(["signal", "n", "median lead (ms)", "slope in ms per m/s [95% CI]", "by speed quartile"],
                     [[s, str(q["n"]), num(q["median_ms"]), f"{q['slope_ms_per_mps']:+.2f} [{q['ci'][0]:+.2f}, {q['ci'][1]:+.2f}]",
                       " / ".join(f"{x:.0f}" for x in q["by_speed_quartile"])] for s, q in slip["control_vs_raw_gnss"].items()]))
    return out


def slope_part(q):
    """Slip or clock error (docs/04)."""
    cell = lambda o, k: f"{1e3 * o[k]['kappa']:.2f} [{1e3 * o[k]['ci'][0]:.2f}, {1e3 * o[k]['ci'][1]:.2f}]"
    lo, _, hi = q["road_slope_percent_5_50_95"]
    out = ["## Slip or clock error? The slope of the road\n", f"How the speed difference between wheels and satellites follows the acceleration and the road slope, in 0.001 s²/m with a 95% interval. Slip "
           f"needs the same constant for both, a clock error needs 0 on the slope. The road slope ranges from {lo:.1f} to {hi:.1f} % (5th to 95th percentile). The imitations use κ = 0.002.\n",
           table(["speed compared with", "signal", "recordings", "on acceleration", "on road slope"],
                 [[r, s, str(o["recordings"]), cell(o, "on acceleration"), cell(o, "on road slope")] for r in ("fused pose", "raw GNSS") for s, o in q[r].items()])]
    out += ["The control against raw GNSS (see tyre slip above) on the same signals: growth of the wheel's lead with speed, and recordings in which the wheel looks more than 100 ms late against the pose:\n",
            table(["signal", "recordings", "growth in ms per m/s [95% CI]", "wheel late"],
                  [[s, str(o["recordings"]), f"{o['slope_ms_per_mps']:+.2f} [{o['ci'][0]:+.2f}, {o['ci'][1]:+.2f}]", str(o["wheel_late_by_100_ms"])] for s, o in q["control of run_slip"].items()])]
    if "front minus rear" in q:
        keys = ("on acceleration", "on road slope", "when pushing", "when braking")
        out += ["Front minus rear wheels, in the same unit. Both are in one message, so no clock is involved:\n",
                table(["drives", "recordings", *keys], [[s, str(o["recordings"]), *(cell(o, k) for k in keys)] for s, o in q["front minus rear"].items()])]
    if "clock error by wheels used" in q:
        use = q["clock error by wheels used"]
        pairs, methods, seen = [k for k in next(iter(use.values())) if k != "kappa"], ("window", "window+anchor", "ours"), "offset seen by the window"
        out += ["What happens if only one axle serves as the reference. *Offset seen*: constant offset that the sliding window finds for one and the same clock (median, development half). "
                "The other columns are the mean error in ms on the held-out half. Each choice has its own κ from the development half:\n",
                table(["wheels", "κ (0.001 s²/m)", *(f"{p}: {x}" for p in pairs for x in ("offset seen", *(NAMES[m].strip("*") for m in methods)))],
                      [[w, f"{1e3 * o['kappa']:.2f}", *(num(o[p][m]) for p in pairs for m in (seen, *methods))] for w, o in use.items()])]
    return out


def second_car(folder, first):
    """Everything about the second car (docs/04). ``first`` loads the results of the first car, for comparison."""
    own, taken = (lambda n, r=r: json.loads((folder / r / f"{n}.json").read_text()) for r in ("own", "first"))
    q = json.loads((folder / "rules.json").read_text())
    verdict = {True: "passed", False: "**failed**", None: "does not apply"}
    show = lambda x: f"{x:.4g}" if isinstance(x, float) else str(x) if not isinstance(x, list) else "[" + ", ".join(map(show, x)) + "]"
    out = ["# Measured results on the second car\n", "Generated by `python -m evaluation.report`. Honda Civic, chunk 3 of comma2k19. The plan and what the "
           f"results mean: [document 04](../../docs/04_second_car.md). Fingerprint of the method: `{q['method']}`.\n", "## The rules fixed before the download\n",
           table(["rule", "result", "numbers behind it"], [[k, verdict[r["passed"]], show(r["numbers"])] for k, r in q["rules"].items()]),
           "Added after rule 2 had failed, developed on the first car, then run once here:\n",
           table(["rule", "result", "numbers behind it: slope, acceleration, limit from the imitated clock error"],
                 [[k, verdict[r["passed"]], show(r["numbers"])] for k, r in q["added later"].items()]),
           "## Both cars side by side\n"]
    a, b = first("slip")["kappa"], own("slip")["kappa"]
    kappa = lambda r: f"{r['kappa']:.4f} [{r['ci'][0]:.4f}, {r['ci'][1]:.4f}] ({r['n']})"
    out.append(table(["slip constant κ (s²/m) [95% CI] (recordings)", "first car", "second car"], [[k.replace("comma2k19 car, ", ""), kappa(a[k]), kappa(b[k])] for k in b]))
    rows = []
    for k, v in own("clock").items():
        if k != "slip_kappa":
            old, new = first("clock")[k]["rows"], taken("clock")[k]["rows"]
            rows += [[k.split(" | ")[1], NAMES[m[5:]], *(f"{num(x[m]['mean'])} / {num(x[m]['median'])}" for x in (old, v["rows"], new))]
                     for m in v["rows"] if m.startswith("test/") and not m.endswith("detector")]
    out.append("Offset from the motion alone, error mean / median in ms, held-out half:\n")
    out.append(table(["clock", "method", "first car", "second car, own settings", "second car, settings of the first car"], rows))
    out.append("*Own settings*: slip constant and noise settings from the development half of the second car. *Settings of the first car*: both taken over. In both columns the constant "
               "latency of each clock and the usual transport delay come from the development half of the second car.\n")
    old, mine, new = first("uncertain_comma2k19"), own("uncertain_comma2k19"), taken("uncertain_comma2k19")
    out.append("Timing error of each message in the 10 s after an event, this work (motion, stamps and arrival times), mean per recording in ms; in brackets how often the "
               "truth lies within two reported standard deviations:\n")
    out.append(table(["clock", "event", "first car", "second car, own settings", "second car, settings of the first car"],
                     [[c, e, *(live_cell(x[c][e]["both, with arrival times"]) for x in (old, mine, new))] for c in mine for e in mine[c]]))
    out.append("# All results with the car's own settings\n")
    out += [*slip_part(own("slip")), *slope_part(own("slope")), *clock_part(own("clock")), *live_part(mine), *stream_part(own("stamps")), *label_part(own("labels"))]
    out.append("# With all settings of the first car\n")
    return out + clock_part(taken("clock")) + live_part(new)


def remote_page(q):
    """Messages of another vehicle: one page, because every table has twelve situations."""
    from evaluation.run_remote import rules  # only here: it needs the original TUA package
    first = next(iter(q.values()))
    out = ["# Messages from another vehicle\n", f"Generated by `python -m evaluation.report` from `remote.json`: {first['drives']} held-out drives on {first['routes']} routes. "
           "What the situations and methods are: [docs/05](../docs/05_remote_sources.md).\n",
           table(["no.", "situation", "messages/s", "out of order", "true clock step found", "false clock steps per drive"],
                 [[str(i), n, num(s["rate_hz"]), f"{s['reordered']:.0%}", f"{s['found']:.0%}" if "ahead" in n and "jump" in n else "–", num(s["false"], 2)]
                  for i, (n, s) in enumerate(q.items(), 1)])]
    for key, title, d in (("rmse", "Position RMSE (m)", 2), ("after", "Position RMSE in the 20 s after the event (m)", 2), ("ms", "Mean clock error (ms)", 0),
                          ("ms_after", "Mean clock error in the 20 s after the event (ms)", 0), ("inside", "Share inside the 95 % region", 2)):
        out += [f"## {title}\n", table(["method", *map(str, range(1, len(q) + 1))], [[m, *(num(s["rows"][m][key], d) for s in q.values())] for m in first["rows"]])]
    out += ["## Rules written before the held-out drives were scored\n", table(["rule", "result"], [[k, "passed" if ok else "**failed**"] for k, (ok, _) in rules(q).items()])]
    return out


def witness_page(saved):
    """The second witness: ten situations, ten methods."""
    q, rules = saved["cases"], saved["rules"]
    first, full = next(iter(q.values())), "**witness: objects and arrival times**"
    out = ["# The second witness: shared objects\n", f"Generated by `python -m evaluation.report` from `witness.json`: {first['scenes']} held-out scenes of {first['drives']} drives, {first['rate_hz']:.1f} messages/s. "
           "What the situations and methods are: [docs/06](../docs/06_second_witness.md).\n",
           table(["no.", "situation", "shared objects per message", "blames clock", "network", "position", "nobody", "90 % sure", "right among the sure"],
                 [[str(i), n, num(s["shared"], 1), *(f"{s['rows'][full]['said'][c]:.0%}" for c in ("clock", "network", "position", "None")), f"{s['rows'][full]['sure']:.0%}",
                   f"{s['rows'][full]['sure and right'] / s['rows'][full]['sure']:.0%}" if s["rows"][full]["sure"] else "–"] for i, (n, s) in enumerate(q.items(), 1)])]
    for key, title, d in (("rmse", "Position RMSE of the hidden object (m)", 2), ("after", "Position RMSE in the 5 s after the event (m)", 2), ("ms", "Mean clock error (ms)", 0),
                          ("ms_after", "Mean clock error in the 5 s after the event (ms)", 0), ("inside", "Share inside the 95 % region", 2)):
        out += [f"## {title}\n", table(["method", *map(str, range(1, len(q) + 1))], [[m, *(num(s["rows"][m][key], d) for s in q.values())] for m in first["rows"]])]
    out += ["## Difference to other methods, RMSE in m, mean of the scenes [95 % interval]\n",
            table(["situation", "against arrival times, then position", "against trusted stamps + position"],
                  [[n, *("{:+.3f} [{:+.3f}, {:+.3f}]".format(*s["rows"][full][f"vs {ref}"]) for ref in ("arrival times, then position", "stamps trusted + position (CoMET idea)"))] for n, s in q.items()]),
            "## Rules written before the held-out scenes were scored\n", table(["rule", "result"], [[k, "passed" if ok else "**failed**"] for k, (ok, _) in rules.items()])]
    return out


def hub_page(q, live, start=None):
    """One hub for own sensors and other vehicles: four studies, what the live run cost, and a check added after the scoring."""
    town, smart, receipt, link = (q[k] for k in ("town", "smart", "receipt", "link"))
    cases = list(next(iter(town["rows"].values())))[:4]
    diff = lambda v, d=1: f"{v[0]:+.{d}f} [{v[1]:+.{d}f}, {v[2]:+.{d}f}]"
    out = ["# One hub for own sensors and other vehicles\n", "Generated by `python -m evaluation.report` from `hub.json`. What the studies are: [docs/07](../docs/07_hub.md). "
           f"The town scenes ({town['scenes']} held-out scenes of {town['drives']} drives) were scored once before, for the witness alone; the drives of the second car in the last study are fresh.\n",
           "## The own clock is wrong: what happens to the clocks and objects of others\n"]
    for key, title, d in (("ms", "Mean clock error of the other vehicle (ms)", 1), ("ms_after", "The same in the 5 s after the event (ms)", 1), ("covered", "Share of the clock errors within 2 standard deviations", 2),
                          ("right", "Share of the scenes in which the right cause is named", 2), ("rmse", "Position RMSE of the hidden object (m)", 2), ("rmse_after", "The same in the 5 s after the event (m)", 2),
                          ("inside", "Share of the hidden positions inside the 95 % region", 2)):
        out += [f"### {title}\n", table(["own clock, and how the hub sees it", *cases], [[n, *(num(r[c][key], d) for c in cases)] for n, r in town["rows"].items() if key in r[cases[0]]])]
    out += ["### Own camera\n", table(["setup", "clock error (ms)", "after the middle (ms)", "within 2 std"], [[n, num(r["own camera"]["ms"]), num(r["own camera"]["ms_after"]), num(r["own camera"]["covered"], 2)]
                                                                                                          for n, r in town["rows"].items() if "own camera" in r]),
            "### Checked against believed, mean of the scenes [95 % interval over the drives]\n",
            table(["setup", "case", "clock error (ms)", "hidden object (m)", "clock error against a right own clock (ms)"],
                  [[n, c, diff(r[c]["ms vs believed"]), diff(r[c]["rmse vs believed"], 3), diff(r[c]["ms vs own clock right"])] for n, r in town["rows"].items() for c in cases if "ms vs believed" in r[c]]),
            f"## An own camera that only sends objects ({smart['scenes']} scenes, {next(iter(smart['rows'].values()))['objects']:.1f} objects per message)\n"]
    for case, rows in smart["rows"].items():
        out += [f"### {case[0].upper() + case[1:]}\n", table(["method", "clock error (ms)", "in the 5 s after the middle (ms)", "within 2 std", "camera seen from the car against it (ms)"],
                [[n, num(r["ms"]), num(r["ms_after"]), num(r["covered"], 2), diff(rows["camera, seen from the car"][f"vs {n}"]) if f"vs {n}" in rows["camera, seen from the car"] else "–"] for n, r in rows.items() if n != "objects"])]
    out += [f"## Where the time of receipt is noted ({receipt['scenes']} scenes)\n"]
    for case, rows in receipt["rows"].items():
        out += [f"### {case[0].upper() + case[1:]}: clock error in ms (within 2 std)\n", table(["noted", "shared objects and arrival times", "arrival times only (RemoteClock)", "arrival times only (Olson)"],
                [[n, *(f"{r[k]['ms']:.1f} ({r[k]['covered']:.2f})" for k in ("objects", "stamps", "olson"))] for n, r in rows.items()])]
    names = {"arrival times (Olson)": "Olson", "RemoteClock": "RemoteClock, alone", "hub": "**hub**", "vote of the others": "vote of the others", "told the cause": "told the cause"}
    out += [f"## Senders without objects: clock or network? ({link['pieces']} pieces of 180 s from {link['drives']} drives of the second car)\n", "Mean clock error in ms in the 20 s after the event.\n",
            table(["event", "other senders", *names.values(), "hub within 2 std", "probability of the clock, 8–20 s after", "hub against RemoteClock (ms)"],
                  [[e, n, *(num(r["after"][k]) for k in names), num(r["covered"], 2), "–" if r["clock"] is None else f"{r['clock']:.2f} (noticed in {r['noticed']:.0%})", diff(r["vs RemoteClock"])] for e, rows in link["rows"].items() for n, r in rows.items()]),
            "## Real sockets on one computer (development scene, broker and vehicles in another process)\n",
            table(["vehicles", "messages/s", "noted after sending (ms): median / 99 %", "answered after that (ms): median / 99 %", "hub busy", "lost", "broken"],
                  [[n, num(r["per_second"], 0), f"{r['noted_ms']['median']:.2f} / {r['noted_ms']['p99']:.2f}", f"{r['answered_ms']['median']:.2f} / {r['answered_ms']['p99']:.2f}", f"{r['busy']:.0%}", str(r["lost"]), str(r["broken"])] for n, r in live.items()]),
            table(["cost per message (ms), median / 99 %", *(f"{n} vehicles" for n in live)], [[k, *(f"{r['cost_ms'][k]['median']:.2f} / {r['cost_ms'][k]['p99']:.2f}" for r in live.values())] for k in next(iter(live.values()))["cost_ms"]]),
            "## Rules written before the held-out data was scored\n", table(["rule", "result"], [[k, "passed" if ok else "**failed**"] for k, (ok, _) in q["rules"].items()])]
    if start:
        names.pop("vote of the others")
        out += ["## Added after the scoring: other clock errors at the start\n",
                "In the studies above every sender with an event starts 30 ms ahead. For a clock that goes back this is the best case of the five below, for a network that gets slower the worst. The same code, unchanged, from other starts (`python -m evaluation.run_hub_start`):\n",
                "### Senders without objects, two other senders: mean clock error in ms in the 20 s after the event\n",
                table(["event", "error at the start (ms)", *names.values(), "hub within 2 std", "hub against RemoteClock (ms)"],
                      [[e, n, *(num(r["after"][k]) for k in names), num(r["covered"], 2), diff(r["vs RemoteClock"])] for e, rows in start["link"].items() for n, r in rows.items()]),
                "### Senders with objects: mean clock error in ms (within 2 std)\n",
                table(["error at the start (ms)", "method", *cases], [[n, k, *(f"{r[c]['ms']:.1f} ({r[c]['covered']:.2f})" for c in cases)] for n, rows in start["town"].items() for k, r in rows.items()])]
    return out


def long_delay_page(q):
    """Messages that come seconds late: a stress test of the hub on development data."""
    town, road, own = q["town"], q["road"], q["own"]
    versions = [k.split("|") for k in town["rows"]]
    label = lambda way, d: way if float(d) == 0 else f"{way}, {float(d):g} s"
    slow = [(w, d) for w, d in versions if w in ("as usual", "always slow")]
    cell = lambda r: f"{r['ms']:.0f} ({r['wrong']:.0%})" if "ms" in r else "–"
    hubs = {"arrival times (Olson)": "Olson", "hub, as it is": "**hub, as it is**", "hub, other settings": "other settings", "hub, late=15": "option `late=15`"}
    out = ["# When messages come seconds late\n", "Generated by `python -m evaluation.report` from `long_delay.json`. What the study is: [docs/08](../docs/08_long_delays.md).\n",
           f"**Development data, not held-out.** With objects: {town['scenes']} town scenes of {town['drives']} drives, scored in the second half of each scene. Without objects: {road['scenes']} pieces of {road['drives']} "
           f"motorway drives, scored for 40 s from the event on. Own camera: {own['scenes']} scenes. All delays come on top of the usual one of about 160 ms.\n",
           "\"As it is\" is the hub without the option, `late=15` the same hub with `Source(late=15)`. \"Other settings\" only changes four numbers and is not part of `tuahub`. Both were chosen on six other drives. "
           "A prototype of the option was scored on the same scenes before, so its numbers are no first look.\n",
           "## Senders with objects: clock error\n", "Mean error in ms. In brackets: share of the scenes in which most messages are wrong by more than 100 ms.\n",
           table(["what happens", *hubs.values()], [[label(w, d), *(cell(town["rows"][f"{w}|{d}"].get(n, {})) for n in hubs)] for w, d in versions])]
    methods = list(dict.fromkeys(n for w, d in slow for n in town["rows"][f"{w}|{d}"] if "rmse" in town["rows"][f"{w}|{d}"][n]))
    for key, title, d_ in (("rmse", "Position error of an object that only the sender sees (RMSE in m), always slow", 2), ("inside", "Share of these positions inside the 95 % region", 2),
                           ("fused", "Position error if the own car sees the object too (RMSE in m), always slow", 2)):
        names = [n for n in (*methods, "own car alone") if key in town["rows"]["as usual|0.0"].get(n, {})]
        out += [f"### {title}\n", table(["method", *("as usual" if float(d) == 0 else f"{float(d):g} s later" for _, d in slow)], [[n, *(num(town["rows"][f"{w}|{d}"][n][key], d_) for w, d in slow)] for n in names])]
    out += ["### Share of the clock errors within 2 standard deviations\n", table(["what happens", *hubs.values()], [[label(w, d), *(num(town["rows"][f"{w}|{d}"][n]["covered"], 2) for n in hubs)] for w, d in versions])]
    names = {"stamps trusted": "stamps trusted", "arrival times (Olson)": "Olson", "RemoteClock": "RemoteClock", "hub, as it is": "**hub, two other senders**", "hub, other settings": "other settings", "hub, late=15": "option `late=15`", "hub, told the usual delay": "hub, told the usual delay"}
    minute, parts = q["minute"], q["settings"]
    cases = list(dict.fromkeys(k.rsplit("|", 1)[0] for k in minute["rows"]))
    part = lambda c, w, n: minute["rows"][f"{c}|{w}"][n]
    out += ["## What comes later: a simulated minute\n",
            f"The town scenes end after 20 s. Here {minute['scenes']} simulated scenes go on for a minute, with about five objects in view. Added after the other parts, without an expectation written before.\n",
            table(["what happens", *(f"{hubs[n]}, {w}" for n in hubs for w in ("first 10 s", "25 to 35 s"))],
                  [[label(*c.split("|")), *(cell(part(c, w, n)) + (f", no answer {part(c, w, n)['silent']:.0%}" if part(c, w, n)["silent"] > 0.005 else "") for n in hubs for w in ("first 10 s", "25 to 35 s"))] for c in cases]),
            "The seconds count from the first late message. If old messages wait when the hub starts, the last wrong or missing answer comes "
            + ", ".join(f"{part(c, 'first 10 s', 'hub, as it is')['until']:.1f} s" for c in cases if c.startswith("old messages")) + f" after the start on average (queue of {', '.join(f'{float(c.split(chr(124))[1]):g}' for c in cases if c.startswith('old messages'))} s).\n",
            "## Which setting does what?\n", f"The {parts['scenes']} scenes of the {parts['drives']} drives on which the settings were chosen, so these numbers are a little too good.\n",
            table(["what happens", *(n for n in parts["rows"]["as usual|0.0"] if n.startswith(("hub", "only", "belief")))],
                  [[label(*k.split("|")), *(cell(r[n]) for n in r if n.startswith(("hub", "only", "belief")))] for k, r in parts["rows"].items()])]
    beliefs = [n for n in q["belief"]["rows"]["as usual|0.0"] if "±" in n]
    out += ["## Only the belief about the smallest delay\n", "The same 42 scenes. The hub as it is, with one setting changed: `Source(delay=...)`. This study uses 0.05 ± 0.02 s, the example in document 07 uses 0.05 ± 0.05 s.\n",
            table(["what happens", *beliefs], [[label(*k.split("|")), *(cell(r[n]) for n in beliefs)] for k, r in q["belief"]["rows"].items()])]
    out += ["## What failed scenes have in common\n", "All messages 1 or 2 s late, hub as it is. Moving objects per message, in the first 15 messages of a scene.\n",
            table(["messages come", "scenes with a wrong time", "moving objects there", "other scenes", "moving objects there"],
                  [[f"{d} later", str(x["wrong"]["scenes"]), num(x["wrong"]["moving"], 2), str(x["right"]["scenes"]), num(x["right"]["moving"], 2)] for d, x in q["why"].items()])]
    out += ["## Senders without objects: mean clock error in ms\n", table(["what happens", *names.values()], [[label(*k.split("|")), *(f"{r[n]['ms']:.0f}" if n in r else "–" for n in names)] for k, r in road["rows"].items()]),
            "## Own camera, 60 ms ahead: mean clock error in ms\n", table(["messages come", "the hub is not told", "the hub is told the new usual delay"],
                                                                         [["as usual" if float(k.split("|")[1]) == 0 else f"{float(k.split('|')[1]):g} s later", num(r["not told"]["ms"]), num(r["told"]["ms"])] for k, r in own["rows"].items()]),
            "## What was expected before the scoring\n", "Number 6 was written for the prototype, 12 to 15 for the option.\n", table(["expectation", "result"], [[k, "as expected" if ok else "**not as expected**"] for k, (ok, _) in q["rules"].items()])]
    return out


def main():
    load = lambda n: json.loads((RESULTS / f"{n}.json").read_text())
    clock, fusion, freeze, latency = map(load, ("clock", "fusion", "freeze", "latency"))
    live = {f"{d}: {k}": v for d in ("comma2k19", "nuscenes") for k, v in load(f"uncertain_{d}").items()}
    out = ["# Measured results\n", "Generated by `python -m evaluation.report` from the JSON files in this folder. "
           "Settings were chosen on the dev half; the numbers below are the held-out half unless stated. How to read them: "
           "[method documentation](../docs/02_methods.md) and [uncertain timing](../docs/03_timing_uncertainty.md).\n", *factor_part(load("factors")), *live_part(live),
           *stream_part(load("stamps")), *label_part(load("labels")), *clock_part(clock)]
    out.append("## Frozen stream (held-out half)\n")
    out.append(table(["pair", "noticed", "median delay (s)", "flag on clean recordings", "left out: too little motion"],
                     [[k.replace(" | ", ": "), f"{r['detected']:.0%} of {r['n']}", num(r["median_delay_s"]),
                       f"{r['flagged_without_freeze']:.0%} of {r['clean_n']}", str(r["too_little_motion"])] for k, r in freeze.items()]))
    out += slip_part(load("slip")) + slope_part(load("slope"))
    out.append("## Object tracking with a wrongly stamped camera (nuScenes, held-out half)\n")
    for name, r in fusion.items():
        out.append(f"### {name} ({r['tracks']} tracks, {r['scenes']} scenes)\n")
        out.append(table(["camera clock", "position RMSE mean / median (m)", "vs LiDAR only [95% CI]", "vs motion alone [95% CI]", "NEES mean (ideal 2)", "95% coverage"],
                         [[m, f"{q['rmse_mean']:.3f} / {q['rmse_median']:.3f}", ci(q["vs lidar only"]), ci(q["vs motion"]), f"{q['nees']:.2f}", f"{q['cov95']:.2f}"]
                          for m, q in r.items() if isinstance(q, dict)]))
    out.append("## Processing time per call (microseconds, one thread)\n")
    out.append(table(["call", "mean", "median", "p95", "p99", "max"],
                     [[k, *(str(r[q]) for q in ("mean", "p50", "p95", "p99", "max"))] for k, r in latency.items() if isinstance(r, dict)]))
    if (RESULTS / "remote.json").exists():
        out.insert(2, "Messages from another vehicle, late, early and at a changing rate: [results](remote.md).\n")
        (RESULTS / "remote.md").write_text("\n".join(remote_page(load("remote"))), encoding="utf-8")
    if (RESULTS / "witness.json").exists():
        out.insert(3, "Was it the clock, the network or the position? [results of the second witness](witness.md).\n")
        (RESULTS / "witness.md").write_text("\n".join(witness_page(load("witness"))), encoding="utf-8")
    if (RESULTS / "hub.json").exists():
        out.insert(4, "Own sensors and other vehicles in one hub: [results of the hub](hub.md).\n")
        (RESULTS / "hub.md").write_text("\n".join(hub_page(load("hub"), load("hub_dev")["live"], load("hub_start") if (RESULTS / "hub_start.json").exists() else None)), encoding="utf-8")
    if (RESULTS / "long_delay.json").exists():
        out.insert(5, "Messages that come seconds late: [stress test](long_delay.md).\n")
        (RESULTS / "long_delay.md").write_text("\n".join(long_delay_page(load("long_delay"))), encoding="utf-8")
    folder = RESULTS / "second_car"
    if (folder / "rules.json").exists():
        out.insert(2, "The same method on another car: [results of the second car](second_car/README.md).\n")
        (folder / "README.md").write_text("\n".join(second_car(folder, load)), encoding="utf-8")
    (RESULTS / "README.md").write_text("\n".join(out), encoding="utf-8")


if __name__ == "__main__":
    main()
