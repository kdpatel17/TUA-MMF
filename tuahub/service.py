"""The running program: collectors, decoders and hub together, one answer for every message."""
from __future__ import annotations

import logging
import threading
from collections import Counter, deque

from .collectors import Collector, Frame, SteadyClock
from .decoders import pack, unpack, validate
from .hub import Hub
from .messages import Message

log = logging.getLogger("tuahub")
OWN = ""  # name of the stream with the own messages in a recording


class Service:
    """Feeds the hub from any number of collectors and hands every answer to ``out``.

    ::

        with Service(hub, [Mqtt("localhost", {"vanetza/out/cpm": cpm_json(frame)})], out=print) as s:
            s.push(Message("gyro", s.clock(), s.clock(), value=yaw_rate))  # own sensors, from any thread

    Each collector has a thread of its own, the hub and ``out`` run in one more. A slow hub therefore makes answers late, but does not
    change them. If more than ``waiting`` messages wait, the oldest are dropped and counted in ``lost``. Messages that cannot be read are
    counted in ``broken``. ``record`` writes all others, own ones as well, so that :class:`tuahub.Replay` gives the same answers again.
    """

    def __init__(self, hub: Hub, collectors: list[Collector] = (), out=None, clock=None, record=None, waiting: int = 20_000):
        self.hub, self.collectors, self.out, self.clock, self.record, self.waiting = hub, list(collectors), out, clock or SteadyClock(), record, waiting
        self.lost, self.broken, self.error = 0, Counter(), None
        self._inbox, self._change, self._closing = deque(), threading.Condition(), False
        self._thread = threading.Thread(target=self._guard, name="tuahub hub", daemon=True)

    # ---- life ------------------------------------------------------------------------------------------------------
    def start(self) -> "Service":
        self._thread.start()
        for c in self.collectors:
            c.start(lambda f, c=c: self._put(f, c.decoders.get(f.stream), c.waits), self.clock)
        return self

    def join(self) -> None:
        """Wait until all recordings are played and answered, then close."""
        for c in self.collectors:
            if c.waits:
                c.join()
        self.close()

    def close(self) -> None:
        """Stop receiving, answer what is still waiting, and report the first error if there was one."""
        for c in self.collectors:
            c.stop()
        with self._change:
            self._closing = True
            self._change.notify_all()
        if self._thread.is_alive():
            self._thread.join()
        if self.record is not None:
            self.record.close()
            self.record = None
        error = self.error or next((c.error for c in self.collectors if c.error is not None), None)
        if error is not None:
            raise error

    def __enter__(self):
        return self.start()

    def __exit__(self, kind, *_):
        try:
            self.close()
        except BaseException:
            if kind is None:
                raise
            log.exception("error while closing")  # do not hide the first one

    # ---- messages ----------------------------------------------------------------------------------------------------
    def push(self, m: Message) -> None:
        """A message of an own program. ``arrival`` has to come from ``clock``."""
        self._put(m, None, False)

    def _put(self, x, decoder, wait):
        with self._change:
            while wait and len(self._inbox) >= self.waiting and self.error is None and not self._closing:
                self._change.wait()
            if len(self._inbox) >= self.waiting:
                self._inbox.popleft()
                self.lost += 1
            self._inbox.append((x, decoder))
            self._change.notify_all()

    def _guard(self):
        try:
            while True:
                with self._change:
                    while not self._inbox and not self._closing:
                        self._change.wait()
                    if not self._inbox:
                        return
                    x, decoder = self._inbox.popleft()
                    self._change.notify_all()
                self._one(x, decoder)
        except BaseException as e:
            log.exception("the hub stopped")
            with self._change:
                self.error = e
                self._change.notify_all()

    def _one(self, x, decoder):
        own = isinstance(x, Message)
        stream = OWN if own else x.stream
        try:
            if own:
                got = [validate(x)]
            else:
                got = (decoder or {OWN: unpack}[stream])(x.raw, x.arrival, x.topic)
                got = [validate(m) for m in ([got] if isinstance(got, Message) else got)]
        except Exception:  # whatever a sender from outside sends, the hub has to go on
            self.broken[stream] += 1
            if self.broken[stream] == 1:
                log.exception("cannot read a message of %r. More of them are only counted", stream or "own")
            return
        if self.record is not None:
            self.record.write(Frame(x.arrival, OWN, x.source, pack(x)) if own else x)
        for m in got:
            a = self.hub.push(m)
            if a is not None and self.out is not None:
                self.out(a)
