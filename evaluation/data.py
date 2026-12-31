"""Load the three local datasets as plain time series.

Raw files are read once and cached in ``cache/``. Nothing is written to the dataset drive.
Other data can be studied with the same scripts by setting ``TA_DATASETS``, ``TA_CACHE`` and
``TA_RESULTS``, as ``run_second_car`` does. A dataset that is not there is left out.
"""
from __future__ import annotations

import glob
import json
import os
import pickle
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(os.environ.get("TA_DATASETS", "G:/dataset"))
CACHE = Path(os.environ.get("TA_CACHE", Path(__file__).resolve().parent.parent / "cache"))
RESULTS = Path(os.environ.get("TA_RESULTS", Path(__file__).resolve().parent.parent / "results"))
WHEEL_RADIUS_M = 0.305  # Renault Zoe; an error here is absorbed by the gain


def _segment(path: str):
    p = path.replace("\\", "/").rstrip("/") + "/"
    route, seg = p.rstrip("/").split("/")[-2:]
    log, pose = p + "processed_log/", p + "global_pose/"
    a = lambda f: np.load(f)
    d = dict(wheel_t=a(log + "CAN/speed/t"), wheel_v=a(log + "CAN/speed/value").ravel(),
             acc_t=a(log + "IMU/accelerometer/t"), acc_x=a(log + "IMU/accelerometer/value")[:, 0],
             pose_t=a(pose + "frame_times"), pose_v=np.linalg.norm(a(pose + "frame_velocities"), axis=1))
    try:
        u = log + "GNSS/live_gnss_ublox/"
        d["ublox_t"], d["ublox_v"] = a(u + "t"), a(u + "value")[:, 2]
    except FileNotFoundError:
        d["ublox_t"], d["ublox_v"] = np.zeros(0), np.zeros(0)
    for s in ("wheel", "acc", "pose", "ublox"):  # sort by time, drop repeats and non-finite values
        v = "acc_x" if s == "acc" else s + "_v"
        t, x = d[s + "_t"], d[v]
        ok = np.isfinite(t) & np.isfinite(x)
        t, i = np.unique(t[ok], return_index=True)
        d[s + "_t"], d[v] = t, x[ok][i]
    return dict(d, group=route, name=f"{route}/{seg}")


def comma2k19() -> list[dict]:
    f = CACHE / "comma2k19.pkl"
    if not f.exists():
        CACHE.mkdir(exist_ok=True)
        paths = sorted(glob.glob(str(ROOT / "comma2k19/Chunk_*/*/*/")))
        with ThreadPoolExecutor(16) as ex:
            f.write_bytes(pickle.dumps(list(ex.map(_segment, paths))))
    return pickle.loads(f.read_bytes())


def nuscenes(folder: str) -> list[dict]:
    """``folder`` is ``nuscenes`` or ``nuscenes_trainval01``. Needs ``extract_nuscenes`` to have run."""
    out = []
    for f in sorted((CACHE / "nuscenes").glob(f"{folder}__*.npz")):
        scene = f.stem.split("__")[1]
        d = dict(np.load(f), group=scene, name=scene)
        imu = json.loads((ROOT / folder / "can_bus" / f"{scene}_ms_imu.json").read_text())
        d["acc_t"] = np.array([r["utime"] for r in imu]) * 1e-6
        d["acc_x"] = np.array([r["linear_accel"][0] for r in imu])
        out.append(d)
    return out


def split(records: list[dict]) -> tuple[list[dict], list[dict]]:
    """Dev / test by alternating sorted group (route or scene), as in the project notes."""
    dev = set(sorted({r["group"] for r in records})[::2])
    return [r for r in records if r["group"] in dev], [r for r in records if r["group"] not in dev]


def vehicle_tracks(folder: str) -> dict[str, dict]:
    """Annotated vehicles (2 Hz, global frame) and the 50 Hz ego pose for every extracted scene."""
    f = CACHE / f"tracks_{folder}.pkl"
    if not f.exists():
        meta = ROOT / folder / ("v1.0-mini" if folder == "nuscenes" else "v1.0-trainval")
        load = lambda n: json.loads((meta / f"{n}.json").read_text())
        scenes = {p.stem.split("__")[1] for p in (CACHE / "nuscenes").glob(f"{folder}__*.npz")}
        tokens = {s["token"]: s["name"] for s in load("scene") if s["name"] in scenes}
        samples = {s["token"]: (tokens[s["scene_token"]], s["timestamp"] * 1e-6)
                   for s in load("sample") if s["scene_token"] in tokens}
        kinds = {c["token"]: c["name"] for c in load("category")}
        vehicle = {i["token"] for i in load("instance") if kinds[i["category_token"]].startswith("vehicle.")}
        out = {n: dict(tracks={}) for n in tokens.values()}
        for a in load("sample_annotation"):
            if a["sample_token"] in samples and a["instance_token"] in vehicle:
                scene, t = samples[a["sample_token"]]
                out[scene]["tracks"].setdefault(a["instance_token"], []).append((t, *a["translation"][:2]))
        for scene, d in out.items():
            d["tracks"] = {k: np.array(sorted(v)) for k, v in d["tracks"].items() if len(v) >= 12}
            pose = json.loads((ROOT / folder / "can_bus" / f"{scene}_pose.json").read_text())
            q = np.array([p["orientation"] for p in pose])
            yaw = np.unwrap(np.arctan2(2 * (q[:, 0] * q[:, 3] + q[:, 1] * q[:, 2]), 1 - 2 * (q[:, 2] ** 2 + q[:, 3] ** 2)))
            d["ego"] = np.c_[np.array([p["utime"] for p in pose]) * 1e-6, np.array([p["pos"][:2] for p in pose]), yaw]
        f.write_bytes(pickle.dumps(out))
    return pickle.loads(f.read_bytes())


GPS_TO_UNIX = 315964800 - 18  # start of GPS time, and the leap seconds of 2018


def comma_times() -> list[dict]:
    """Message times of comma2k19 on two independent clocks: the device clock and satellite time.

    ``frame_t`` camera frames and ``ublox_t`` GNSS arrivals (device clock), ``ublox_utc`` GNSS epochs
    (satellite time), ``to_device`` = device clock minus satellite time, from the dataset's own frame times.
    """
    f = CACHE / "comma_clock_times.pkl"
    if not f.exists():
        def one(path):
            p = path.replace("\\", "/").rstrip("/") + "/"
            route, seg = p.rstrip("/").split("/")[-2:]
            pose, u = p + "global_pose/", p + "processed_log/GNSS/live_gnss_ublox/"
            if not os.path.exists(u + "t"):
                return None
            device, week = np.load(pose + "frame_times"), np.load(pose + "frame_gps_times")
            gps = week[:, 0] * 604800 + week[:, 1]
            return dict(group=route, name=f"{route}/{seg}", frame_t=device, ublox_t=np.load(u + "t"),
                        ublox_utc=np.load(u + "value")[:, 3] / 1e3, to_device=float(np.median(device - gps - GPS_TO_UNIX)))
        with ThreadPoolExecutor(16) as ex:
            f.write_bytes(pickle.dumps([d for d in ex.map(one, sorted(glob.glob(str(ROOT / "comma2k19/Chunk_*/*/*/")))) if d]))
    return pickle.loads(f.read_bytes())


def nuscenes_stamps(folder: str) -> dict[str, list[np.ndarray]]:
    """Time stamps of every message of three sensors, one array per uninterrupted recording, read off the file names."""
    f = CACHE / f"stamps_{folder}.pkl"
    if not f.exists():
        out = {}
        for channel in ("CAM_FRONT", "LIDAR_TOP", "RADAR_FRONT"):
            logs = {}
            for sub in ("samples", "sweeps"):
                for n in os.listdir(ROOT / folder / sub / channel):
                    m = re.search(r"^(.*?)__.*__(\d{16})", n)
                    logs.setdefault(m.group(1), []).append(int(m.group(2)) * 1e-6)
            runs = [x for v in logs.values() for v in [np.unique(v)] for x in np.split(v, np.flatnonzero(np.diff(v) > 1.0) + 1)]
            out[channel] = [x for x in runs if len(x) > 50]
        f.write_bytes(pickle.dumps(out))
    return pickle.loads(f.read_bytes())
