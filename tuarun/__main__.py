"""Command line of TUA. ``python -m tuarun --help`` shows all commands."""
from __future__ import annotations

import argparse
import sys


def _progress(x) -> None:
    """Write the progress of a dataset run on one line."""
    if x["failed"]:
        print(f"\n{x['drive']} did not run: {x['failed']}")
    left = x["seconds"] / x["done"] * (x["all"] - x["done"])
    print(f"\r{x['done']} of {x['all']} runs done, {left / 60:.0f} minutes left   ", end="", flush=True)


def main() -> None:
    """Read the command and start it."""
    p = argparse.ArgumentParser(prog="python -m tuarun", description="Run TUA on live messages, on a full dataset, or in the local GUI.")
    sub = p.add_subparsers(dest="command", required=True)
    a = sub.add_parser("live", help="receive messages now, correct their time and fuse the objects")
    a.add_argument("config", nargs="?", help="JSON file with the sources and the connections. Without it, the demo sender is used")
    a.add_argument("--play", metavar="DRIVE", help="send a drive at its real speed, for example nuscenes/scene-0001")
    a.add_argument("--seconds", type=float, help="stop after this time")
    a.add_argument("--record", metavar="FILE", help="write all messages into this .tua file")
    a = sub.add_parser("dataset", help="run TUA on a full dataset and write the results into results/runs/")
    a.add_argument("name", choices=("nuscenes", "comma2k19", "second_car"))
    a.add_argument("--errors", help="clock errors in ms that are added to the stamps, for example 0,100")
    a.add_argument("--limit", type=int, help="use only this number of drives")
    a.add_argument("--workers", type=int, default=6)
    a.add_argument("--answers", action="store_true", help="also write each answer of TUA")
    a = sub.add_parser("gui", help="start the local GUI")
    a.add_argument("--port", type=int, default=8765)
    a.add_argument("--no-browser", action="store_true")
    o = p.parse_args()
    if o.command == "live":
        from .live import main as live

        live(o.config, o.play, o.seconds, o.record)
    elif o.command == "dataset":
        from .batch import run_dataset

        folder = run_dataset(o.name, None if o.errors is None else tuple(float(x) * 1e-3 for x in o.errors.split(",")), limit=o.limit, workers=o.workers, keep_answers=o.answers, tell=_progress)
        print("\n\n" + (folder / "summary.md").read_text(encoding="utf-8") + f"\nAll files are in {folder}")
    else:
        from .server import serve

        serve(o.port, not o.no_browser)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
