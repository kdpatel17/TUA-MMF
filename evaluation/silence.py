"""Only for the study of remote senders: it brought less than 0.1 % (docs/05), so the hub does not use it.

A station that sends on change also says something when it stays silent: nothing has changed much.

The idea is known from send-on-delta sampling (Suh 2007; Nguyen & Suh 2009). What is added here is that a missing
message can also be late or lost, so the silence only counts for the past that would have been heard by now, and
only with the probability that it is a real one.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class SendRule:
    """When a station reports an object again. Defaults: ETSI rules for cooperative awareness and collective perception."""

    position: float = 4.0  # metres moved since the last report
    speed: float = 0.5  # m/s
    heading: float = math.radians(4.0)
    shortest: float = 0.1  # seconds between two reports
    longest: float = 1.0


def _inside(mean: float, sd: float, limit: float) -> float:
    """Probability that a normal variable lies within +-limit."""
    q = lambda z: 0.5 * math.erfc(-z / math.sqrt(2.0))
    return q((limit - mean) / max(sd, 1e-9)) - q((-limit - mean) / max(sd, 1e-9))


def use_silence(x, P, sent_position, sent_velocity, elapsed: float, rule: SendRule = SendRule(), missed: float = 0.15):
    """State ``[px, py, vx, vy]`` and covariance at a moment up to which nothing new was heard.

    ``x, P`` is the prediction for that moment, ``elapsed`` the time since the last report was captured, ``missed`` the
    probability that a message sent since then is lost or still under way. Returns the improved state, unchanged if
    the silence says nothing.
    """
    v = float(np.hypot(*sent_velocity))
    if elapsed < rule.shortest or v < 0.3 and elapsed > rule.longest:
        return x, P
    u = np.asarray(sent_velocity) / v if v > 0.3 else np.array([1.0, 0.0])
    U = np.array([u, [-u[1], u[0]]])
    moved, dv = U @ (x[:2] - sent_position), U @ (x[2:4] - sent_velocity)
    sp, sv = (np.sqrt(np.maximum(np.diag(U @ P[i:i + 2, i:i + 2] @ U.T), 1e-12)) for i in (0, 2))
    turn = rule.heading * max(v, 1.0)
    quiet = _inside(moved[0], sp[0], rule.position) * _inside(dv[0], sv[0], rule.speed) * _inside(dv[1], sv[1], turn)
    if elapsed > rule.longest:
        quiet = 0.0
    real = quiet / (quiet + (1 - quiet) * missed + 1e-12)  # a real silence, or did we miss a message?
    if real < 0.05:
        return x, P
    H = np.zeros((2, 4))
    H[:, 2:] = U
    R = np.diag([rule.speed**2 / 3, turn**2 / 3])  # uniform within the limits
    K = np.linalg.solve(H @ P @ H.T + R, H @ P).T
    d = K @ (U @ np.asarray(sent_velocity) - H @ x)
    return x + real * d, P - real * (K @ H @ P) + real * (1 - real) * np.outer(d, d)
