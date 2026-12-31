"""Known values for the sensors of the datasets.

The noise values come from the development half of each dataset (``python -m evaluation.run_clock``).
The lags and delays come from ``cache/uncertain_constants.json``.
"""
from __future__ import annotations

from tuahub import PairModel, SlipModel

SLIP = {"comma2k19": SlipModel(kappa=0.0021781392347063238), "nuscenes": SlipModel(kappa=0.007239630146133871)}
MODELS = {
    "gnss": PairModel(noise=0.02084421275457637, bias_walk=0.009196386358794918, support_s=0.05, gain_std=0.05, block_s=1.0),
    "fused pose": PairModel(noise=2.8384408928082625e-06, bias_walk=0.033417506243872415, support_s=0.05, gain_std=0.05, std_scale=1.5692099499862338, block_s=0.2),
    "localisation": PairModel(noise=0.0007351021014490439, bias_walk=4.700161660974667e-06, support_s=0.02, std_scale=2.52674093241864, block_s=0.1),
    "camera": PairModel(noise=0.0009591096511227406, bias_walk=0.003290747975581401, support_s=0.083),
}
LAG = {"fused pose": -0.0031, "localisation": 0.0032, "camera": -0.0209}  # s, constant difference of a sensor pair with right clocks
DELAY = {"camera": (0.0496, 0.0185), "localisation": (0.03, 0.02), "fused pose": (0.05, 0.02)}  # s, mean and std from capture to receipt
