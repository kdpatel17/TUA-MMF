"""Clocks of the sensors of the car. Evidence: the motion that two sensors measure alike, the rhythm of the stamps, and arrival times.

======================== ==================================================================================================
module                   content
======================== ==================================================================================================
``alignment_tracker``    ``AlignmentTracker``: the class to use online. Offset, its error, and an alarm when the clock steps
``offset_filter``        ``OffsetFilter``: probability of every possible offset, from the motion alone
``stamp_monitor``        ``StampMonitor``: what the rhythm of the stamps says about a clock step
``signal_buffer``        ``SignalBuffer``: recent samples of a signal, and its mean over any time span
``wheel_slip``           ``ReferenceSpeed``: a speed without tyre slip, from wheels and accelerometer
``_kernels``             compiled inner loops
======================== ==================================================================================================
"""
from .alignment_tracker import Alignment, AlignmentTracker
from .offset_filter import OffsetEstimate, OffsetFilter, PairModel
from .signal_buffer import SignalBuffer
from .stamp_monitor import StampMonitor, StampReport
from .wheel_slip import ReferenceSpeed, SlipModel

__all__ = ["Alignment", "AlignmentTracker", "OffsetEstimate", "OffsetFilter", "PairModel", "ReferenceSpeed", "SignalBuffer", "SlipModel", "StampMonitor", "StampReport"]
