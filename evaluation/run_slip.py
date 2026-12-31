"""Evidence that tyre slip imitates a clock offset, and that the anchor removes it.

    python -m evaluation.run_slip

A  Regression of (wheel speed - GNSS speed) on slip terms; kappa on dev and on held-out routes.
B  Apparent whole-recording wheel lead, before and after correction, by speed.
C  Control: the same lag search on accelerations, wheel and accelerometer against the raw
   u-blox Doppler speed, which shares no processing with either. A real clock offset would
   show in both. Slip shows only in the wheel, and grows with speed.
"""
from __future__ import annotations

import json
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from evaluation.baseline import lag_search
from evaluation.calibration import fit_slip, normal_equations
from evaluation.data import RESULTS, comma2k19, nuscenes, split
from tuahub.onboard.wheel_slip import box_mean

BINS = (0, 10, 20, 27, 31, 40)


def logs(records, ref):
    return [(r["wheel_t"], r["wheel_v"], r["acc_t"], r["acc_x"], r[ref + "_t"], r[ref + "_v"]) for r in records]


def kappa(records, ref, n=1000):
    """Slip constant with a 95% interval from resampling whole routes or scenes."""
    records = [r for r in records if len(r[ref + "_t"]) >= 60]
    model, lead = fit_slip(logs(records, ref))
    N, c = normal_equations(logs(records, ref), lead, model.force_window_s)
    u, inv = np.unique([r["group"] for r in records], return_inverse=True)
    w = np.zeros((n, len(records)))
    i = np.random.default_rng(0).integers(0, len(u), (n, len(u)))
    for j in range(n):
        w[j] = np.bincount(i[j], minlength=len(u))[inv]
    k = np.linalg.solve(np.einsum("bn,nij->bij", w, N), np.einsum("bn,ni->bi", w, c)[..., None])[:, 0, 0]
    return dict(kappa=model.kappa, ci=np.percentile(k, [2.5, 97.5]).tolist(), reference_latency_ms=1e3 * lead, n=len(records))


def native(a):
    r, slip = a
    t, y = r["pose_t"][10:-10], r["pose_v"][10:-10]
    raw = lag_search(r["wheel_t"], r["wheel_v"], t, y)[0]
    fixed = lag_search(r["wheel_t"], slip.correct(r["wheel_t"], r["wheel_v"], r["acc_t"], r["acc_x"]), t, y)[0]
    return r["group"], float(np.mean(y)), 1e3 * raw, 1e3 * fixed


def control(r):
    """Lags between band-passed accelerations (0.8 s differences, 6 s mean removed)."""
    ut, uv = r["ublox_t"], r["ublox_v"]
    if len(ut) < 100:
        return None
    lo, hi = max(ut[0], r["wheel_t"][0]) + 0.6, min(ut[-1], r["wheel_t"][-1]) - 0.6
    g = np.arange(lo, hi, 0.05)
    flat = lambda x: x - box_mean(g, x, g, 6.0)
    diff = lambda t, x: flat((np.interp(g + 0.4, t, x) - np.interp(g - 0.4, t, x)) / 0.8)
    target = diff(ut, uv)[14:-14]
    series = dict(wheel=diff(r["wheel_t"], r["wheel_v"]), imu=flat(box_mean(r["acc_t"], r["acc_x"], g, 0.8)),
                  pose=diff(r["pose_t"], r["pose_v"]))
    out = dict(group=r["group"], speed=float(np.mean(uv)))
    for k, x in series.items():
        L, best = np.arange(-0.5, 0.5001, 0.01), None
        X = np.interp((g[14:-14][None] - L[:, None]).ravel(), g, x).reshape(len(L), -1)
        X = X - X.mean(1, keepdims=True)
        y = target - target.mean()
        c = X @ y / np.sqrt((X * X).sum(1) * (y @ y) + 1e-12)
        i = int(np.argmax(c))
        best = L[i]
        if 0 < i < len(L) - 1 and c[i - 1] - 2 * c[i] + c[i + 1] < 0:
            best += 0.005 * (c[i - 1] - c[i + 1]) / (c[i - 1] - 2 * c[i] + c[i + 1])
        out[k] = (1e3 * best, float(c[i]))
    return out


def slope(v, y, group, n=1000):
    """Least-squares slope with a 95% interval from resampling whole routes."""
    u, inv = np.unique(group, return_inverse=True)
    parts = [np.bincount(inv, q) for q in (np.ones_like(v), v, y, v * v, v * y)]
    i = np.random.default_rng(0).integers(0, len(u), (n, len(u)))
    f = lambda k: (lambda N, a, b, c, d: (N * d - a * b) / (N * c - a * a))(*[p[k].sum(-1) for p in parts])
    return float(f(np.arange(len(u)))), np.percentile(f(i), [2.5, 97.5]).tolist()


def main():
    recs = [r for r in comma2k19() if np.std(r["pose_v"]) > 0.5]
    dev, test = split(recs)
    mini = nuscenes("nuscenes")
    seen = {r["name"] for r in mini}
    zoe = [r for r in nuscenes("nuscenes_trainval01") if r["name"] not in seen] + mini
    zoe = [r for r in zoe if np.std(r["wheel_v"]) > 0.5]
    slip, _ = fit_slip(logs(dev, "pose"))
    out = dict(kappa={"comma2k19 car, dev, fused pose": kappa(dev, "pose"), "comma2k19 car, held-out, fused pose": kappa(test, "pose"),
                      "comma2k19 car, dev, raw GNSS": kappa(dev, "ublox"), "comma2k19 car, held-out, raw GNSS": kappa(test, "ublox")})
    if zoe:
        out["kappa"].update({"nuScenes car, radar": kappa(zoe, "radar"), "nuScenes car, localisation speed": kappa(zoe, "pose")})
    with ProcessPoolExecutor(6) as ex:
        rows = {p: list(ex.map(native, [(r, slip) for r in rs], chunksize=4)) for p, rs in (("dev", dev), ("test", test))}
        ctrl = [c for c in ex.map(control, recs, chunksize=4) if c]
    out["native_lag"] = {}
    for p, q in rows.items():
        g, v, raw, fixed = (np.array(x) for x in zip(*q))
        rec = dict(n=len(q))
        for k, x in (("wheel", raw), ("slip corrected", fixed)):
            b, ci = slope(v, x, g)
            rec[k] = dict(median_ms=float(np.median(x)), robust_sd=float(1.4826 * np.median(np.abs(x - np.median(x)))),
                          corr_speed=float(np.corrcoef(v, x)[0, 1]), slope_ms_per_mps=b, ci=ci,
                          by_speed=[float(np.median(x[(v >= a) & (v < c)])) for a, c in zip(BINS, BINS[1:])])
        out["native_lag"][p] = rec
    out["control_vs_raw_gnss"] = {}
    for k in ("wheel", "imu", "pose"):
        L, C = np.array([c[k] for c in ctrl]).T
        v, g = np.array([c["speed"] for c in ctrl]), np.array([c["group"] for c in ctrl])
        ok = (C > 0.6) & (np.abs(L) < 490)
        b, ci = slope(v[ok], L[ok], g[ok])
        q = np.quantile(v[ok], [0, 0.25, 0.5, 0.75, 1])
        out["control_vs_raw_gnss"][k] = dict(
            n=int(ok.sum()), median_ms=float(np.median(L[ok])), slope_ms_per_mps=b, ci=ci,
            by_speed_quartile=[float(np.median(L[ok][(v[ok] >= a) & (v[ok] <= c)])) for a, c in zip(q, q[1:])])
    RESULTS.mkdir(exist_ok=True, parents=True)
    (RESULTS / "slip.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
