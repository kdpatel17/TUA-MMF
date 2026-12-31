"""Fetch only the files this project needs from one chunk of comma2k19.

    python -m evaluation.fetch_comma 3

Chunks 1 and 2 come from a Toyota RAV4, chunks 3 to 10 from a Honda Civic. A chunk is a zip of 9 to 10 GB, mostly
video. The nine small files per segment that are used here add up to about 33 MB. They are read straight out of the
zip on Hugging Face with range requests and checked against its checksums. Files that are already there are kept.
"""
from __future__ import annotations

import io
import re
import struct
import sys
import urllib.request
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor

from evaluation.data import CACHE

URL = "https://huggingface.co/datasets/commaai/comma2k19/resolve/main/raw_data/Chunk_{}.zip"
HOME = CACHE / "second_car"
FILES = [f"processed_log/{s}/{x}" for s in ("CAN/speed", "IMU/accelerometer", "GNSS/live_gnss_ublox") for x in ("t", "value")]
FILES += [f"global_pose/{x}" for x in ("frame_times", "frame_velocities", "frame_gps_times")]
MEMBER = re.compile(r"Chunk_\d+/([0-9a-f]{16})\|(\d{4}(?:-\d\d){2}-(?:-\d\d){3})/(\d+)/(" + "|".join(FILES) + ")")


def get(url, first, last):
    r = urllib.request.Request(url, headers={"Range": f"bytes={first}-{last}", "User-Agent": "python"})
    with urllib.request.urlopen(r, timeout=60) as f:
        return f.read(), f


class Remote(io.RawIOBase):
    """Just enough of a file for ``zipfile`` to read the table of contents."""

    def __init__(self, url):
        _, f = get(url, 0, 0)
        self.url, self.size, self.pos = f.url, int(f.headers["Content-Range"].split("/")[1]), 0  # f.url: after the redirect

    readable = seekable = lambda self: True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=0):
        self.pos = offset + (0, self.pos, self.size)[whence]
        return self.pos

    def readinto(self, b):
        data = get(self.url, self.pos, min(self.pos + len(b), self.size) - 1)[0] if self.pos < self.size else b""
        b[: len(data)] = data
        self.pos += len(data)
        return len(data)


def fetch(url, info, target):
    """One member of the zip. Raises if the checksum does not match."""
    if target.exists() and target.stat().st_size == info.file_size:
        return 0
    data = get(url, info.header_offset, info.header_offset + 30 + len(info.orig_filename.encode()) + 256 + info.compress_size)[0]
    start = 30 + sum(struct.unpack("<HH", data[26:30]))
    data = data[start : start + info.compress_size]
    data = data if info.compress_type == zipfile.ZIP_STORED else zlib.decompress(data, -15)
    if len(data) != info.file_size or zlib.crc32(data) != info.CRC:
        raise ValueError(f"damaged: {info.filename}")
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    part.write_bytes(data)
    part.replace(target)
    return info.compress_size


def main(chunk="3"):
    remote = Remote(URL.format(int(chunk)))
    jobs = []
    for info in zipfile.ZipFile(io.BufferedReader(remote, 1 << 20)).infolist():
        m = MEMBER.fullmatch(info.filename)  # the path is built from checked parts only
        if m:
            jobs.append((info, HOME / "comma2k19" / f"Chunk_{int(chunk)}" / f"{m[1]}_{m[2]}" / m[3] / m[4]))
    print(f"{len(jobs)} files, {sum(i.compress_size for i, _ in jobs) / 1e6:.1f} MB of {remote.size / 1e9:.2f} GB")
    with ThreadPoolExecutor(8) as ex:
        done = list(ex.map(lambda j: fetch(remote.url, *j), jobs))
    print(f"fetched {sum(d > 0 for d in done)} files, {sum(done) / 1e6:.1f} MB, all checksums right -> {HOME}")


if __name__ == "__main__":
    main(*sys.argv[1:])
