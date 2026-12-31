"""Use TUA: with live messages, on a full dataset, or in the local GUI.

====================== ===============================================================
what you want          what to call
====================== ===============================================================
live messages          ``collect_live(...)`` or ``python -m tuarun live``
a full dataset         ``run_dataset("nuscenes")`` or ``python -m tuarun dataset nuscenes``
one drive              ``run(load("nuscenes/scene-0001"))``
the local GUI          ``python -m tuarun gui``
====================== ===============================================================

The methods are in the package :mod:`tuahub`. This package only uses them.
"""
from .batch import run_dataset
from .drives import Drive, from_recording, from_text, load
from .object_map import ObjectMap
from .live import LiveRun, Sender, collect_live
from .run import Result, clocks, run

__all__ = ["Drive", "LiveRun", "Result", "Sender", "ObjectMap", "clocks", "collect_live", "from_recording", "from_text", "load", "run", "run_dataset"]
