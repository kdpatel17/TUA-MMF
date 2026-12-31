"""Comparison of all senders on one network path: did one clock go back, or did the network become slower?

One sender alone cannot say why its messages take longer. All senders of a network path together can.
"""
from __future__ import annotations

import math
from collections import deque


class NetworkPath:
    """Did the clock of one sender go back, or did the network they all use become slower?

    Both look the same in the arrival times of this sender. But a slower network slows everybody down. So a message of *any
    other* sender that travels as fast as usual speaks for the clock, and messages of the others that are slow as well speak for
    the network. Every message counts by how unusual it is for its sender.

    ``clock_rate`` and ``slower_rate`` are events per second, as in :class:`tuahub.ArrivalMonitor`. ``alone`` is the share of
    network troubles that hit one sender only, for example a bad radio channel. Nothing but shared objects can tell those from
    a clock, so this number limits how sure the verdict can become. ``odd`` is how often a message is fast although the network is slower.
    The ``most`` senders heard last are asked. More of them would not make the verdict surer, only slower.
    """

    def __init__(self, clock_rate: float = 1 / 600, slower_rate: float = 1 / 200, alone: float = 0.1, odd: float = 0.02,
                 memory: int = 300, learn: int = 15, drift: float = 1e-4, cap: float = 5.0, most: int = 8):
        self.clock_rate, self.slower_rate, self.alone, self.odd = clock_rate, slower_rate, alone, odd
        self.memory, self.learn, self.drift, self.cap, self.most = memory, learn, drift, cap, most
        self._best: dict[str, tuple[float, float]] = {}  # largest stamp - arrival so far, and when it was updated
        self._heard: dict[str, deque] = {}  # (arrival, how much slower than the fastest message so far)

    def observe(self, name: str, stamp: float, arrival: float) -> None:
        """Every message of every sender on this path, in the order of receipt."""
        d = stamp - arrival
        best, last = self._best.get(name, (d, arrival))
        best = max(best - self.drift * max(arrival - last, 0.0), d)
        self._best[name] = best, arrival
        self._heard.setdefault(name, deque(maxlen=self.memory)).append((arrival, best - d))

    def clock_step_probability(self, name: str, slower: float) -> float:
        """Probability that the clock of ``name`` went back, given that its messages now take ``slower`` seconds longer."""
        half, since = 0.5 * slower, -math.inf
        for arrival, x in reversed(self._heard[name]):
            if x < half:  # its last message at the usual speed: whatever happened, happened after it
                since = arrival
                break
        evidence = 0.0  # log of: how likely the others are if the network is as before, against slower for all
        others = sorted((heard for other, heard in self._heard.items() if other != name), key=lambda heard: heard[-1][0], reverse=True)
        for heard in others[:self.most]:
            fast, slow, new_fast, new_slow = 1, 1, 0, 0
            for k, (arrival, x) in enumerate(heard):
                if k < self.learn and len(heard) < self.memory:
                    continue  # its fastest message is not known yet
                if arrival <= since:
                    fast, slow = fast + (x < half), slow + (x >= half)
                else:
                    new_fast, new_slow = new_fast + (x < half), new_slow + (x >= half)
            if fast + slow > 2:
                usual = fast / (fast + slow)
                x = new_fast * math.log(usual / self.odd) + new_slow * math.log((1 - usual) / (1 - self.odd))
                evidence += min(max(x, -self.cap), self.cap)  # the messages of one sender are not independent of each other
        network = self.slower_rate * (self.alone + (1 - self.alone) * math.exp(-evidence))
        return self.clock_rate / (self.clock_rate + network)

    def forget(self, name: str) -> None:
        self._best.pop(name, None)
        self._heard.pop(name, None)
