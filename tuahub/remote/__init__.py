"""Clocks of other vehicles and roadside units. Their messages come late and at any rate, and their position may be wrong too.

======================== ==================================================================================================
module                   content
======================== ==================================================================================================
``remote_clock``         ``RemoteClock``: offset from arrival times, and from motion if there is a reference
``arrival_monitor``      ``ArrivalMonitor``: did the clock step or did the network change? For messages without a rhythm
``network_path``         ``NetworkPath``: the same question, answered by all senders that use one network
``shared_objects``       ``SharedObjectClock``: clock, network or position? Answered by objects that both vehicles see
``late_messages``        ``LateMessageClock``, ``StampInterpretation``: messages that may come seconds late
``_kernels``             compiled inner loops
======================== ==================================================================================================
"""
from .arrival_monitor import ArrivalMonitor
from .late_messages import LateMessageClock, StampInterpretation
from .network_path import NetworkPath
from .remote_clock import RemoteClock, causal_offset
from .shared_objects import EgoObjectTracks, SharedObjectClock

__all__ = ["ArrivalMonitor", "EgoObjectTracks", "LateMessageClock", "NetworkPath", "RemoteClock", "SharedObjectClock", "StampInterpretation", "causal_offset"]
