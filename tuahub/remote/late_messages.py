"""Senders whose messages may come seconds late: is the message slow, or is the clock of its sender behind?

An old stamp can mean both, and the arrival time cannot tell them apart. Moving objects that both cars see can.
"""
from __future__ import annotations

import math
from collections import deque

import numpy as np

from .shared_objects import EgoObjectTracks, SharedObjectClock

EARLY = 0.45  # s; a stamp may lie this far ahead of its usual place. The filters search about this far
SLOW, CHANGED = (0.4, 1.0), (0.4, 1.5)  # s; belief about the smallest delay of senders with ``late`` (mean, std): at first, and after a change by seconds
SLACK, OLD = 0.05, 0.4  # s; what a message may take longer than the fastest ones, and how much older still a stamp is that raises the question
FIRST = -math.log(10)  # log odds before any evidence. ``late`` is set for senders with slow messages, so their clock is the less likely cause
DECIDED, MOST = 3.0, 12.0  # log evidence that changes the reading, and that is remembered at most
MOVES, ALIKE, REACH = 2.0, 3.0, 50.0  # m/s from which an object counts, m/s by which two velocities may differ, m that a sender looks far


class StampInterpretation:
    """Which of the two is true for one sender? Moving objects that both cars see were at another place at each of the two times.

    The filter for the clock looks for shared objects only at the time it believes in. If that is wrong by seconds, it finds nothing
    there that contradicts it. So both times are looked at here. Where the reported objects fit the own ones, there is the truth.
    ``late``: seconds; what is older than that can only come from a wrong clock.
    """

    def __init__(self, tracks: EgoObjectTracks, late: float):
        self.tracks, self.late = tracks, late
        self.evidence = 0.0  # log, for a clock that is behind and against slow messages
        self.recent: deque[float] = deque(maxlen=10)  # s, how old the last stamps were, if they were old

    def update(self, stamp: float, age: float, usual: float, zero: float, offset: float, objects) -> float:
        """One message, ``age`` = arrival - stamp. ``usual``: delay of the fastest messages. ``objects(t)``: positions and velocities, if captured at ``t``.

        ``zero`` is how far the clock is off by the present reading, ``offset`` the same with what the filter has found. Returns the new
        ``zero``: 0 if the messages are slow, or minus their age if the clock is behind.
        """
        old = age - usual - SLACK
        if old < 0.5 * OLD:  # as fast as usual by the stamp itself, so the clock is not behind
            self.recent.clear()
            self.evidence = -DECIDED
            return max(zero, 0.0)
        self.recent.append(old)
        since = min(self.recent)
        if since > OLD:
            now, other = stamp - offset, stamp + since if zero == 0.0 else stamp
            a, b = self._fit(*objects(now), now, 0.02), self._fit(*objects(other), other, 0.1)
            if a is not None and b is not None:  # half, because the errors of one message are found in the next one again
                self.evidence = min(max(0.95 * self.evidence + 0.5 * (b - a if zero == 0.0 else a - b), -MOST), MOST)
                if self.evidence > DECIDED and zero == 0.0:
                    return -since
                if self.evidence < -DECIDED:
                    return 0.0
        return zero

    @property
    def behind(self) -> float:
        """Probability that the clock is behind."""
        return 1.0 if min(self.recent, default=0.0) > self.late else 1 / (1 + math.exp(-self.evidence - FIRST))

    def extra_variance(self, zero: float) -> float:
        """What the other reading adds to the variance of the clock error, in s². It matters as long as nothing has decided between the two."""
        return (self.behind if zero == 0.0 else 1 - self.behind) * min(self.recent, default=0.0) ** 2

    def _fit(self, xy, velocity, t, doubt):
        """Log likelihood of the reported moving objects, given what the own car saw at ``t``. None: nothing to compare. ``doubt``: s."""
        if xy is None or velocity is None:
            return None
        speed = np.hypot(*velocity.T)
        moves = speed > MOVES
        _, place, v, *_ = self.tracks.at(t)
        if not moves.any() or not len(place):
            return None
        d = ((xy[moves, None] - place[None]) ** 2).sum(2)
        d[((velocity[moves, None] - v[None]) ** 2).sum(2) > ALIKE**2] = np.inf  # another direction or speed: another object
        d = np.fmin.reduce(d, 1, initial=np.inf)  # m², to the nearest one. Passes over objects without a position
        var = 0.8 + (doubt * speed[moves]) ** 2  # m², with the position error of the sender
        return float(np.log(0.6 * np.exp(-0.5 * d / var) / (2 * math.pi * var) + 0.4 / (math.pi * REACH**2)).sum())


class LateMessageClock(SharedObjectClock):
    """For a sender whose messages may be seconds late. When they arrive says nothing about its clock, until objects have shown the clock.

    From then on the smallest delay is known, and arrival times count as usual. Before that, the stamp is believed.
    """

    def __init__(self, tracks: EgoObjectTracks, sharp: float):
        super().__init__(tracks, SLOW)
        self.sharp, self.sure = sharp, False
        self._new_delay(*CHANGED)

    def push(self, stamp, arrival, *rest):
        if self.sure:  # a delay changes a little or by seconds. What fits this message better is compared with a change of the clock
            least = self.said.least_delay
            little = abs(arrival - stamp + self.said.offset - least) < EARLY
            self._new_delay(*((least, self.fresh[0][2]) if little else CHANGED))
        self.said = super().push(stamp, arrival, *rest)
        self.sure = self.sure or self.said.std < self.sharp
        return self.said

    def _new_delay(self, mean, std):
        """What the smallest delay may be after a change."""
        clock, (entries, *_), position = self.fresh
        self.fresh = clock, (entries, mean, std), position

    def _update_from_arrival(self, d, in_burst):
        if self.sure:
            super()._update_from_arrival(d, in_burst)
