"""TUA: every message of own sensors and other vehicles is put on the clock of the car, with an honest error.

=================== ===================================================================================================
module              content
=================== ===================================================================================================
``hub``             ``Hub``: the one entry point. It chooses the method for each message
``messages``        ``Message`` goes in, ``Source`` says what is known about a sender, ``Aligned`` comes out
``onboard``         clocks of the sensors of the car
``remote``          clocks of other vehicles and roadside units
``ego_pose``        ``EgoPoseHistory``: where the car was at any recent time
``object_fusion``   ``ObjectFuser``: where an object is now, from messages that come late and with uncertain clocks
``collectors``      receive from WebSocket, MQTT and Kafka, record and replay
``decoders``        from bytes to ``Message``: JSON, MessagePack, V2X messages, and the usual time scales
``service``         ``Service``: collectors, decoders and hub together in one running program
=================== ===================================================================================================
"""
from .collectors import Frame, Kafka, Mqtt, Recorder, Replay, SteadyClock, WebSocket
from .decoders import SCALES, Fields, LocalFrame, cam_json, cpm_json, pack, unpack, unwrap_cam_time
from .ego_pose import EgoPoseHistory
from .hub import Hub, warm_up
from .messages import Aligned, Message, Source
from .object_fusion import DelayedFuser, ObjectFuser
from .onboard import Alignment, AlignmentTracker, OffsetEstimate, OffsetFilter, PairModel, ReferenceSpeed, SignalBuffer, SlipModel, StampMonitor, StampReport
from .remote import ArrivalMonitor, EgoObjectTracks, LateMessageClock, NetworkPath, RemoteClock, SharedObjectClock, StampInterpretation, causal_offset
from .service import Service

__all__ = [
    "Hub", "Message", "Source", "Aligned", "Service", "warm_up",
    "Alignment", "AlignmentTracker", "OffsetEstimate", "OffsetFilter", "PairModel", "ReferenceSpeed", "SignalBuffer", "SlipModel", "StampMonitor", "StampReport",
    "ArrivalMonitor", "EgoObjectTracks", "LateMessageClock", "NetworkPath", "RemoteClock", "SharedObjectClock", "StampInterpretation", "causal_offset",
    "DelayedFuser", "ObjectFuser", "EgoPoseHistory",
    "Frame", "Kafka", "Mqtt", "Recorder", "Replay", "SteadyClock", "WebSocket",
    "SCALES", "Fields", "LocalFrame", "cam_json", "cpm_json", "pack", "unpack", "unwrap_cam_time",
]
