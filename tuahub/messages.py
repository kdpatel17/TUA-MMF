"""Data types of the hub: ``Message`` goes in, ``Source`` describes a sender, ``Aligned`` comes out."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .onboard import PairModel


@dataclass(frozen=True, slots=True)
class Message:
    """One decoded message, in seconds and metres. The fields that are filled say what it can prove about its time.

    ``arrival`` is the time of receipt on the clock of the car, taken before any queue. ``stamp`` is what the sender claims,
    on the same time scale (:mod:`tuahub.decoders` converts the usual ones). Positions are in one fixed world frame, or
    relative to the own car (x forward, y left) if ``in_car`` is set.
    """

    source: str
    arrival: float
    stamp: float
    value: float = math.nan  # a motion that a reference measures as well: speed or yaw rate. For the own pose: the yaw angle
    behind: float = 0.0  # the value is centred this long before the stamp, for example half a frame interval
    count: int | None = None  # trigger counter, if the sensor has one
    xy: np.ndarray | None = None  # positions of the objects, one row each
    velocity: np.ndarray | None = None  # of the objects, over ground
    std: np.ndarray | None = None  # m, of each position
    ids: np.ndarray | None = None  # track numbers of the objects; own sensors need them
    origin: np.ndarray | None = None  # where the sender believes to be
    in_car: bool = False


@dataclass(frozen=True)
class Source:
    """What is known about a source before its first message. It decides how far each piece of evidence is trusted.

    ============= ==========================================================================================
    kind          role
    ============= ==========================================================================================
    ``reference`` a sensor whose stamps are right. Its motion or its objects are what others are compared with, e.g. gyro or LiDAR
    ``pose``      position and yaw of the car, on the clock of the car
    ``own``       a sensor of the car. Its corrected objects are the witness for everybody else
    ``remote``    anybody else. Never a witness
    ============= ==========================================================================================
    """

    kind: str = "remote"
    model: PairModel | None = None  # noise of ``value`` against the reference (evaluation.calibration.fit_pair). Without it the value is not used
    reference: str | None = None  # stream with the same motion; "{}" stands for the name of the source. Not needed if there is only one
    delay: tuple[float, float] | None = None  # s from capture to receipt, (mean, std). Own: the usual one. Remote: the smallest one
    lag: float = 0.0  # s by which the motion of this sensor pair always overestimates the offset (estimate minus truth)
    clock: str | None = None  # the stream whose clock this one shares: several topics of one device have one clock
    link: str | None = None  # network path. Senders on the same path are compared with each other
    late: float | None = None  # s; its messages may be up to this late, for example over a mobile network. The stamp is believed until objects speak against it

    def __post_init__(self):
        if self.kind not in ("reference", "pose", "own", "remote"):
            raise ValueError(f"unknown kind of source: {self.kind!r}")
        if self.late is not None and (self.kind != "remote" or self.model is not None or not self.late > 0):
            raise ValueError("late (seconds) is for remote senders without a motion model. If an own sensor always takes long, say so with delay=(mean, std)")


@dataclass(frozen=True, slots=True)
class Aligned:
    """A message on the clock of the car, with what is still unknown about it.

    ``std`` is the error that all messages of this source share, it does not average out. ``jitter_std`` belongs to this
    message alone. ``cov`` is what the correction of the positions leaves open. For objects with a reported velocity it
    already contains the doubt about the time, so use either ``cov`` or ``std`` along the movement;
    :class:`tuahub.ObjectFuser` does that.
    """

    message: Message
    offset: float  # s, stamp minus true time
    std: float
    jitter_std: float
    witness: str  # what the answer rests on: "motion", "objects", "arrival", "reference", "stamp" (believed, see ``late``) or, in the first seconds, "delay"
    xy: np.ndarray | None = None  # world frame, without the position error of the sender
    velocity: np.ndarray | None = None
    cov: np.ndarray | None = None  # one 2x2 matrix per object
    carrier: np.ndarray | None = None  # m/s of a point fixed to the car at each object: a wrong time also picks a wrong pose of the car

    @property
    def time(self) -> float:
        """Best estimate of the capture time on the clock of the car."""
        return self.message.stamp - self.offset
