"""The hub: one entry point that chooses the clock filter for each message.

The content of a message decides which evidence it carries, its source decides how far that is trusted.
"""
from __future__ import annotations

import fnmatch
import math

import numpy as np

from .messages import Aligned, Message, Source
from .onboard import AlignmentTracker, PairModel, StampMonitor
from .ego_pose import EgoPoseHistory
from .remote import EgoObjectTracks, LateMessageClock, NetworkPath, RemoteClock, SharedObjectClock, StampInterpretation
from .remote.remote_clock import FALL
from .remote.late_messages import EARLY

MOUNTED = 0.3, 0.005  # m and rad by which two sensors of one car may disagree about positions
LATE = {"own": 0.45, "remote": 3.0}  # s; the filters search about this far back, and ``EARLY`` ahead. Beyond it the device uses another time scale


class _SourceClock:
    """One device clock, with the filter that follows it."""

    def __init__(self, name: str, spec: Source):
        self.name, self.spec = name, spec
        self.delay = spec.delay or (0.05, 0.05)
        self.filter = None
        self.zero = 0.0  # s between the time scale of the device and that of the car, if it uses another one
        self.odd: list[tuple[float, float]] = []  # recent messages that do not fit the time scale
        self.heard: float | None = None
        self.offset = 0.0
        self.interpretation: StampInterpretation | None = None  # only with ``late``
        self.slow = spec.late is not None  # its stamps are believed, and its messages may be late. Not if its time scale is only known from arrival times
        self.turned: tuple[float, dict[str, float]] | None = None  # when the reading changed, and what that says about the cause


class Hub:
    """Routes every message to the filter that can use it, and returns it on the clock of the car.

    ======================= ============================================= =============================================
    the message contains    from an own sensor                            from anybody else
    ======================= ============================================= =============================================
    speed or yaw rate       motion, rhythm and arrival of the messages    arrival times, and motion if there is a reference
                            (``AlignmentTracker``)                        (``RemoteClock``)
    a list of objects       objects of the other own sensors, arrival     objects of the own sensors, arrival times
                            times (``SharedObjectClock``)                    (``SharedObjectClock``)
    only a time stamp       arrival times (``RemoteClock``)               arrival times (``RemoteClock``)
    ======================= ============================================= =============================================

    Own sensors come first: their objects are corrected and then serve as the witness for everybody else. So an error of an
    own clock does not turn into an error of all others. Two sensors of the car are compared in the frame of the car, where even
    parked cars move. Other vehicles are compared in the world frame, and that needs a source of kind ``pose``.

    ``sources``: what is known, by name. A name may be a pattern like ``"bus *"``. Everybody else is a ``remote``. ``own_std``:
    metres, noise of the own detections. ``sharp``: own objects become witnesses once their time is known this well, in seconds.

    If messages of a sender may be seconds late, ``Source(late=10.0)`` says so. Without it, the hub takes such a sender for one with a wrong
    clock. With it, moving objects that both cars see decide. If there are none, the stamp is believed, and ``std`` says how unsure that is.
    """

    def __init__(self, sources: dict[str, Source] | None = None, remote: Source = Source(delay=(0.05, 0.05)), own_std: float = 0.25,
                 sharp: float = 0.05, forget_s: float = 300.0):
        self.sources, self.remote, self.sharp, self.forget_s = dict(sources or {}), remote, sharp, forget_s
        self.tracks, self.near, self.poses, self.links = EgoObjectTracks(own_std), EgoObjectTracks(own_std), EgoPoseHistory(), {}  # own objects in the world, and seen from the car
        self.clocks: dict[str, _SourceClock] = {}
        self._specs: dict[str, Source] = {}
        self._listen: dict[str, list[_SourceClock]] = {}  # reference -> clocks that are compared with it
        self._track_var, self._n = 0.0, 0
        self.tracks.history = max([self.tracks.history, *(s.late + self.tracks.far for s in (*self.sources.values(), remote) if s.late)])
        for name, s in self.sources.items():
            if s.kind == "own" and s.model is not None and s.clock is None and not any(x in name for x in "*?["):
                self._clock(name)  # exists before its first message, so that it hears the reference from the start

    # ---- one message -------------------------------------------------------------------------------------------------
    def push(self, m: Message) -> Aligned | None:
        """One message, in the order of receipt. None: it only serves as a reference, or nothing can be said about its time."""
        spec = self.spec(m.source)
        if spec.kind == "reference":
            if not math.isnan(m.value):
                for c in self._listen.get(m.source, ()):
                    c.filter.push_reference(m.stamp, m.value)
            if m.xy is None:
                return None
            xy, velocity, carrier = self._to_world(m, m.stamp)
            self._store_objects(m, m.stamp, xy, 0.0)
            return Aligned(m, 0.0, 0.0, 0.0, "reference", xy, velocity, None, carrier)
        if spec.kind == "pose":
            self.poses.push(m.stamp, m.origin, m.value)
            return None
        c = self._clock(spec.clock or m.source)
        stamp = self._to_time_scale(c, m)
        self._n += 1
        if self._n % 1000 == 0:
            self._remove_inactive(m.arrival)
        if stamp is None:
            return None
        if isinstance(c.filter, AlignmentTracker):
            return self._by_motion(c, m, stamp)
        if m.xy is not None or isinstance(c.filter, SharedObjectClock) or c.slow:
            return self._by_objects(c, m, stamp)
        return self._by_arrival(c, m, stamp)

    def _by_motion(self, c, m, stamp):
        if m.source == c.name:
            c.filter.push_remote(stamp, m.value, m.arrival, m.count, m.behind)
        now, delay = c.filter.now(), self.spec(m.source).delay or c.spec.delay
        if now is not None:
            offset, std, jitter, witness = now.offset - c.spec.lag, now.std, now.jitter_std, "motion"
        elif delay is not None:  # the first seconds
            offset, std, jitter, witness = stamp - m.arrival + delay[0], delay[1], 0.0, "delay"
        else:
            return None
        xy, velocity, carrier = self._to_world(m, stamp - offset)
        if m.xy is not None and std < self.sharp:
            self._store_objects(m, stamp - offset, xy, std)
        c.offset = offset + c.zero
        return Aligned(m, c.offset, std, jitter, witness, xy, velocity, None, carrier)

    def _by_objects(self, c, m, stamp):
        inside = c.spec.kind == "own" and m.in_car
        if not isinstance(c.filter, SharedObjectClock):
            if inside:
                c.filter = SharedObjectClock(self.near, c.delay, pose_std=MOUNTED, pose_walk=(0.01, 1e-4))
            else:
                c.filter = LateMessageClock(self.tracks, self.sharp) if c.slow else SharedObjectClock(self.tracks, c.delay)
        if inside:
            n = c.filter.push(stamp, m.arrival, m.xy, (0.0, 0.0), None, m.std)
            c.offset = n.offset + c.zero
            xy, velocity, carrier = self._to_world(m, m.stamp - c.offset)
            return Aligned(m, c.offset, math.sqrt(n.std**2 + self._track_var), n.jitter_std, "objects" if n.shared else "arrival", xy, velocity, None, carrier)
        if m.xy is not None and len(self.near._t) and not any(s.kind == "pose" for s in self.sources.values()):
            raise ValueError(f"{m.source!r} reports objects in the world, the own sensors report them relative to the car. A source of kind 'pose' has to say where the car is")
        xy, velocity, _ = self._to_world(m, m.stamp - c.offset)
        origin = m.origin if m.origin is not None or xy is None or not len(xy) else np.mean(xy, 0)
        n = c.filter.push(stamp, m.arrival, () if xy is None else xy, origin, velocity, m.std)
        self._observe_path(c, m, stamp)
        cov, var, witness = None, self._track_var, "objects" if n.shared else "arrival"
        if c.slow:
            var += c.interpretation.extra_variance(c.zero)
            if not n.shared and not c.filter.sure:
                witness = "stamp"
        if xy is not None:
            xy, cov = c.filter.correct_positions(xy, velocity, var)
        c.offset = n.offset + c.zero
        return Aligned(m, c.offset, math.sqrt(n.std**2 + var), n.jitter_std, witness, xy, velocity, cov)

    def _by_arrival(self, c, m, stamp):
        if c.filter is None:
            self._start(c)
        c.filter.push_remote(stamp, m.value if c.filter.motion is not None else math.nan, m.arrival)
        link = self._observe_path(c, m, stamp)
        if link is not None and c.filter.fallen > FALL:
            c.filter.back = link.clock_step_probability(c.name, c.filter.fallen)
        n = c.filter.now()
        c.offset = n.offset + c.zero
        return Aligned(m, c.offset, n.std, n.jitter_std, "arrival")

    # ---- what is known about the sources -------------------------------------------------------------------------------
    def spec(self, name: str) -> Source:
        s = self._specs.get(name)
        if s is None:
            s = self.sources.get(name) or next((v for k, v in self.sources.items() if fnmatch.fnmatchcase(name, k)), self.remote)
            self._specs[name] = s
        return s

    def cause(self, source: str, within: float = 3.0) -> dict[str, float]:
        """Probability that the clock, the network or the position of a source has changed in the last seconds. Empty: nothing can be said."""
        c = self.clocks.get(self.spec(source).clock or source)
        if c is None or c.heard is None:
            return {}
        if c.turned is not None and c.turned[0] >= c.heard - within:
            return c.turned[1]
        if isinstance(c.filter, SharedObjectClock):
            return c.filter.change_probabilities(c.heard - within)
        if isinstance(c.filter, RemoteClock) and c.filter.fallen > FALL:
            p = c.filter.back
            return {"clock": p, "network": 1 - p}
        return {}

    def _clock(self, name: str) -> _SourceClock:
        c = self.clocks.get(name)
        if c is None:
            c = self.clocks[name] = _SourceClock(name, self.spec(name))
            if c.spec.late is not None:
                c.interpretation = StampInterpretation(self.tracks, c.spec.late)
            if c.spec.kind == "own" and c.spec.model is not None:
                self._start(c)
        return c

    def _start(self, c: _SourceClock) -> None:
        """A new filter. The one for objects is made when the first object comes."""
        spec = c.spec
        if spec.kind == "own" and spec.model is not None:
            c.filter = AlignmentTracker(spec.model, stamps=StampMonitor(), delay=spec.delay)
        else:
            c.filter = RemoteClock(spec.model, c.delay)
        if spec.model is not None:
            hears = self._listen.setdefault(self._reference(c), [])
            if c not in hears:
                hears.append(c)

    def _reference(self, c: _SourceClock) -> str:
        if c.spec.reference is not None:
            return c.spec.reference.replace("{}", c.name)
        known = [n for n, s in self.sources.items() if s.kind == "reference"]
        if len(known) != 1:
            raise ValueError(f"{c.name!r} has a motion model, but {len(known)} references are known. Name one with Source(reference=...)")
        return known[0]

    # ---- time scale, place, network ------------------------------------------------------------------------------------
    def _to_time_scale(self, c: _SourceClock, m: Message) -> float | None:
        """Stamp on the time scale of the car, up to an error that the filters can find.

        Some devices count from their start, others jump by hours when they get satellite time. The arrival time shows that, up
        to the delay. A single wrong stamp must not move the scale, and neither must a jam in the network.
        """
        if not (math.isfinite(m.stamp) and math.isfinite(m.arrival)):
            return None
        if c.interpretation is not None:
            self._interpret_stamp(c, m)
        x, first = m.stamp - m.arrival - c.zero + c.delay[0], c.heard is None
        c.heard = m.arrival
        if -(c.spec.late if c.slow else LATE[c.spec.kind]) < x < EARLY:
            c.odd.clear()
            return m.stamp - c.zero
        c.odd.append((m.arrival, x))
        lasts = m.arrival - c.odd[0][0]
        if first or len(c.odd) >= 5 and lasts > (1.0 if x > 0 else 10.0):  # being late is common, coming from the future is not
            c.zero += max(x for _, x in c.odd[-5:])
            c.slow = False
            c.odd.clear()
            if c.filter is not None:
                c.filter = None
                self._start(c)
        elif x > 0:
            return None
        return m.stamp - c.zero

    def _interpret_stamp(self, c: _SourceClock, m: Message) -> None:
        """For senders with ``late``: does an old stamp mean a slow message, or a clock that is behind?"""
        zero = c.interpretation.update(m.stamp, m.arrival - m.stamp, c.delay[0], c.zero, c.offset, lambda t: self._to_world(m, t)[:2])
        if zero != c.zero:
            p = c.interpretation.behind if c.interpretation.recent else 1.0  # without old stamps the clock was set right
            c.turned = m.arrival, {"clock": p, "network": 1 - p, "position": 0.0}
            c.zero = c.offset = zero
            c.slow, c.filter = True, None
            self._start(c)

    def _to_world(self, m: Message, t: float):
        """Positions, velocities and the speed of the car at the objects, all in the world frame."""
        if m.xy is None:
            return None, None, None
        if m.in_car:
            return self.poses.world(m.xy, m.velocity, t) or (None, None, None)
        velocity = None if m.velocity is None else np.asarray(m.velocity, float).reshape(-1, 2)
        return np.asarray(m.xy, float).reshape(-1, 2), velocity, None

    def _store_objects(self, m: Message, t: float, xy, std: float) -> None:
        """Own objects whose time is known become witnesses."""
        if m.ids is None:
            return
        ids = [hash((m.source, i)) for i in np.asarray(m.ids).tolist()]
        if m.in_car:
            self.near.push(t, ids, m.xy)
        if xy is not None:
            self.tracks.push(t, ids, xy)
        self._track_var = std**2

    def _observe_path(self, c: _SourceClock, m: Message, stamp: float) -> NetworkPath | None:
        if c.spec.link is None:
            return None
        link = self.links.setdefault(c.spec.link, NetworkPath())
        link.observe(c.name, stamp, m.arrival)
        return link

    def _remove_inactive(self, now: float) -> None:
        """Senders change their names for privacy, so old ones have to go."""
        for name, c in list(self.clocks.items()):
            if c.heard is not None and now - c.heard > self.forget_s and name not in self.sources:
                del self.clocks[name]
                self._specs.pop(name, None)
                for x in self._listen.values():
                    x[:] = [q for q in x if q is not c]
                if c.spec.link in self.links:
                    self.links[c.spec.link].forget(name)


def warm_up() -> None:
    """Load the compiled parts before the first real message. That takes a moment, and compiling them for the first time takes longer."""
    hub = Hub({"gyro": Source("reference"), "camera": Source("own", PairModel(noise=0.01, bias_walk=0.01), delay=(0.05, 0.02))})
    x, v = np.array([[0.0, 0.0], [20.0, 5.0], [-15.0, 8.0]]), np.array([[0.0, 0.0], [9.0, 0.0], [0.0, -8.0]])
    for k in range(400):
        t = 0.02 * k
        hub.push(Message("gyro", t, t, value=math.sin(t)))
        if k % 5 == 0:
            hub.push(Message("camera", t + 0.05, t, value=math.sin(t), xy=x + v * t, ids=[1, 2, 3]))
            hub.push(Message("a", t + 0.06, t, xy=x + v * t, velocity=v, std=np.full(3, 0.3), origin=x[0]))
            hub.push(Message("b", t + 0.06, t))
