# The functions and classes: what each does, why, and how much it helps

*2026-12-24, extended on 2026-12-25. On 2026-12-26 the package `tempalign` became `tuahub/onboard`; two unused functions (old sections 8 and 9) were removed. Code: [tuahub/onboard/](../tuahub/onboard/). Numbers: [results/README.md](../results/README.md), held-out half unless stated. Why this work matters: [01_challenges_and_contribution.md](01_challenges_and_contribution.md).*

## 1. How the parts fit together

```mermaid
flowchart LR
  W[Wheel speed] --> A[ReferenceSpeed]
  X[Accelerometer] --> A
  G[Gyro yaw rate] --> T
  A --> T[AlignmentTracker<br/>one per sensor]
  C[Camera / LiDAR / radar / GNSS<br/>speed or yaw rate] --> T
  P[Stamps and arrival times] --> M[StampMonitor]
  M -->|corrected stamps, possible clock steps| T
  T -->|offset, shared error, own error| F[DelayedFuser]
  D[Late object detections] --> F
  F --> O[Object state now]
```

**The idea in one line:** the car's own sensors feel the same motion that the other sensors see, so comparing the two reveals how far a sensor's clock is off.

**The offset is defined as** *remote stamp minus true time*. True time = stamp − offset.

| You want to | Use | Section |
|---|---|---|
| Build a trustworthy speed reference | `SlipModel`, `SlipCorrector`, `ReferenceSpeed` | 2 |
| Track one sensor's clock live | `AlignmentTracker` | 4 |
| Use stamps and arrival times as evidence | `StampMonitor`, `AlignmentTracker.now` | 5 |
| Fit the noise settings of a sensor pair | `fit_pair`, `calibrate_std` | 6 |
| Fuse late detections | `DelayedFuser` | 7 |

## 2. `SlipModel`, `SlipCorrector`, `ReferenceSpeed`: the reference

**Problem.** Your [note 07](../logs/notes/07_lag_reliability.md) found that wrong lags come from the CAN–GNSS pair itself, not from the injected fault, and left the cause open.

**Cause.** Tyre slip makes the wheel signal look κ·v seconds early (derivation in [document 01, section 3](01_challenges_and_contribution.md#3-the-contribution-in-detail)).

**What they do**

- `fit_slip(logs)` (in `evaluation/calibration.py`) finds κ from logs that contain any slip-free speed, for example GNSS. A clock offset between the logs is estimated at the same time, so the two are not mixed up. The fit is repeated with corrected stamps, because one pass gives a κ more than twice too large when GNSS is 160 ms late.
- `SlipCorrector` divides the wheel speed by (1 + κf), live.
- `ReferenceSpeed` goes further and combines two sensors that fail in opposite ways:

| | Good at | Bad at |
|---|---|---|
| Wheel speed, slip-corrected | the slow average | fast changes |
| Integrated accelerometer *u* | fast changes | the slow average (road slope makes it drift) |

$$ anchor = \overline{v_{wheel}} + u - \overline{u} \qquad \text{(means over 3 s)} $$

**Why not only the slip correction?** It fixes the average lead of a recording but not the wander between windows inside one. The accelerometer supplies that missing shape.

**Why not simply use the wheels that roll freely?** That helps, but less. On the first car the rear wheels alone lower the error of the window search from 57 to 41 ms. The anchor brings it to 16 ms, whichever wheels are used.

**How much it helps** (error in ms, comma2k19, held-out half)

| | First car, fused GNSS pose | First car, raw GNSS | Second car, fused GNSS pose | Second car, raw GNSS |
|---|---|---|---|---|
| Windows, plain wheel speed | 57.0 | 67.3 | 40.9 | 66.1 |
| Windows, `ReferenceSpeed` | **16.4** | **39.7** | **16.6** | 49.9 |

On the second car the gain on raw GNSS is not certain (95% CI of the difference: −58 to +2 ms).

**Limits**

- κ is known for two cars: 0.0020 for a Toyota RAV4 and 0.0019 for a Honda Civic. On the nuScenes car it could not be determined, and the anchor did not help there.
- κ depends on which wheels the speed comes from. On the RAV4 the speed signal is the mean of all four wheels. For the front wheels alone κ is about 0.0037, for the rear wheels 0.0006. Fit it again if you change the signal.
- Slip does not explain everything the wheels do in quick changes of speed ([document 04, section 3](04_second_car.md#3-why-rule-2-failed)). That is why the anchor takes those from the accelerometer.
- The anchor is 1.65 s behind live, because it needs the second half of its 3 s average. This delays knowledge *about the clock*, never the fused detections.
- For yaw rate you do not need any of this: use the gyro directly.

## 3. `OffsetFilter`: an offset estimate without a window

**Problem.** Windows mix data from before and after a clock step, and overlapping windows repeat each other's errors. The usual alternative, a delay state in a Kalman filter, is biased, as [Kelly et al. 2021](https://arxiv.org/abs/2106.00391) show.

**Model.** For a remote sample *y* with stamp *s*, and a reference signal *x*:

$$ y = g\,x(s-\theta) + b(s) + noise $$

The gain *g* and the slowly drifting bias *b* are unknown and estimated too. A disagreement that a scale error or a drift explains is therefore not mistaken for a delay.

**How it works**

1. The range ±0.5 s is split into 40 ms cells. Each cell runs a small Kalman filter that also refines θ inside the cell. Inside so small a cell the linear approximation is accurate, which avoids the bias above.
2. Every new sample re-weights the cells by how well they predicted it (Bayes' rule).
3. Three noise levels run in parallel (0.4, 1 and 2.5 times the fitted noise), because some recordings are noisier than others.
4. A sample that fits no cell counts as an outlier with a heavy-tailed error model, so one bad value cannot remove the right cell. Robust weighting in WoLF ([note](../logs/notes/01_WoLF_ICML2024.md)) serves the same purpose.
5. If samples keep disagreeing with *every* cell, the streams no longer show the same motion. The tracker reports this as `coherent = False`.

**Origin.** Kalman banks over a delay grid are an established idea. Added here: the free gain and drifting bias, the parallel noise levels, the disagreement flag, and compiled code.

**Use it directly** only for experiments. For live use, take `AlignmentTracker`.

## 4. `AlignmentTracker`: precise when steady, quick after a step

**Problem.** A filter that expects steps is noisy; one that does not is slow. In TUA the detector also blocks the filter from following a real step ([improvement 1](../logs/notes/02_tua_improvements.md)).

**How it works.** Two `OffsetFilter`s see every sample: `steady` allows no steps, `free` does. The ratio of how well they predicted the sample, *L = p_free / p_steady*, is on average 1 while nothing has happened. That is the property the e-detector of Shin et al. 2024 ([note](../logs/notes/02_EDetectors_NEJSDS2024.md)) needs:

$$ R \leftarrow (1+R)\,L^{0.25} $$

- **R crosses the limit:** alarm, and `steady` takes over the state of `free`. Tracking never stops.
- **R is rising but below the limit:** the output already leans towards `free`, and its std widens.

**Why this is simpler than in TUA.** Your [D2 note](../logs/notes/02_D2_anytime_valid_e_detector.md) needs special handling because overlapping windows break the condition on L. Here each sample is scored once, before it is used, so nothing overlaps.

**What you get for every sample:** `offset`, `std`, `alarm`, `coherent`.

**How much it helps** (mean error in ms; recovery = median time until the live error is back within 20 ms)

| Sensor clock | Windows | `AlignmentTracker` | Recovery from 100 ms | 95% interval covers |
|---|---|---|---|---|
| GNSS pose | 57.0 | **11.0** | 10.9 s | 95% |
| Raw GNSS | 67.3 | **32.9** | not within the recording | 86% |
| Localisation | 2.4 | 2.2 | 1.5 s | 94% |
| Camera | 5.5 | 4.4 | 2.7 s | 91% |
| LiDAR | **10.1** | 14.3 | not within the recording | 95% |
| Radar | 63.4 | 71.0 | not within the recording | 90% |

Windows did not recover from any step within the recording for most recordings (20 s for nuScenes, 60 s for comma2k19).

**The cost of leaning early.** With `blend_rate_hz=0` the steady error falls (GNSS pose 7.9 ms, camera 3.0 ms), but recovery is slower (14.3 s and 3.2 s) and the interval covers less (89% and 82%).

**Frozen sensors.** Holding the remote value constant is noticed in 85–100% of cases, in 1–8 s. On untouched recordings the flag also appears in 16% (GNSS pose), 15% (camera), 5% (raw GNSS) and 0% (others).

**Limits**

- **Do not rely on the false-alarm setting.** Set for one per 100 hours, it raised 4 in 2.5 hours on GNSS pose. The bound assumes a correct noise model, and real data violate it: the mean of L should be at most 1, but is 1.1 to 2.2. The power 0.25 softens this, without restoring the guarantee.
- With a stopped car or constant motion the offset cannot be seen. The std grows, as it should, but errors at standstill were the worst found.
- Very small steps stay below the noise: 50 ms is never flagged with raw GNSS, LiDAR or radar.

## 5. `StampMonitor` and `now()`: the stamps as evidence

**Problem.** The motion needs seconds to show a clock step, and it says nothing about the newest message.

**Idea.** A sensor that fires regularly carries a second clock: its own rhythm. [Document 03](03_timing_uncertainty.md) explains why rhythm, arrival times and motion together can tell apart what none of them can tell alone.

**How it works.** The monitor keeps up to 12 weighted explanations of the recent messages: regular, one bad stamp, clock step, new phase of the sensor, slower transport, each with the plausible number of lost messages. Four messages later most doubts are settled. Whatever is still open goes to both offset filters as a probability, and the motion decides.

**How to use it.** `AlignmentTracker(model, stamps=StampMonitor())`, then `push_remote(stamp, value, arrival)`, then `now()`.

| Setting | Use it when |
|---|---|
| `arrival` in `push_remote` | whenever you can. It is the time of receipt on the car's clock |
| `count` in `push_remote` | the message carries a *trigger* counter, which also advances for periods the sensor leaves out |
| `behind` in `push_remote` | the value belongs to an earlier moment than the stamp, for example half a frame interval for a rate from two images |
| `arrival_stamped=True` in `StampMonitor` | the stamp itself is the time of receipt, as with GNSS over a serial line |
| `delay=(mean, std)` in `AlignmentTracker` | you roughly know the usual transport delay *and* the sensor sees little motion (LiDAR, radar) |

**How much it helps** (mean timing error in ms in the 10 s after a 100 ms clock step)

| Sensor clock | Motion only | With stamps | With stamps and arrival times |
|---|---|---|---|
| Localisation | 19.1 | 12.6 | **3.6** |
| Camera | 28 | 25 | **4.6** |
| LiDAR | 76 | 63 | **11.1** |
| Radar | 92 | 75 | **51** |
| GNSS pose | 69 | 48 | **7.3** |
| Raw GNSS | 89 | 89 | **29** |

**What this says.** Arrival times make the difference. Stamps alone cannot tell a step of one period from a lost message, so the motion has to decide, and that takes time.

**Limits**

- It needs a rhythm. For a sensor that sends irregularly it stays passive and passes the stamps on.
- It cannot see data that silently get older. Only the motion can.
- `now()` returns `None` until the first motion estimate exists.

## 6. `fit_pair`, `calibrate_std`: settings without ground truth

**Problem.** Robust and conformal filters need a noise level, and a true offset is rarely available to fit it.

**What they do**

- `fit_pair(logs, start)` picks the noise values under which the recorded data are most probable. The offset is averaged out, so the logs may themselves be misaligned.
- `calibrate_std(logs, model)` compares the reported std with the actual scatter in fault-free logs, and scales it. One constant offset per sensor pair is assumed.

**How much they help.** The 95% interval covers the true offset in 86–95% of cases per pair. For the window baseline it is 38–100%: far too narrow on speed signals, too wide on yaw rate.

**Limits.** Use fault-free logs from the same sensor pair. I used 20 to 28 recordings per pair. `block_s` (averaging length for sensors with correlated errors) is chosen by hand; see the values in [run_clock.py](../evaluation/run_clock.py).

## 7. `DelayedFuser`: late data, no waiting

**Problem.** Sensors arrive with different delays. Waiting for the slowest makes every output old. In addition, all messages of one sensor share one clock error, which does not average out ([improvement 4](../logs/notes/02_tua_improvements.md)).

**How it works**

1. **Late data.** A detection is inserted at its corrected capture time, and the filter is replayed from there. The result equals processing everything in order.
2. **Shared clock error.** Each source has one extra state for its clock error. Detections never change it, but its effect on the object is tracked (the "consider" idea of Brouk & DeMars, [note](../logs/notes/04_UncertainEpochs_NAVIGATION2024.md)).
3. **Own clock error.** Jitter is new for every message and partly averages out. Pass it as `jitter_std`; it becomes measurement noise along the relative velocity.
4. **Your own motion counts.** A wrong stamp also picks the wrong ego pose, so the position error is *clock error × velocity relative to the car*. A parked car is misplaced too. Pass `frame_velocity` for this.

**How much it helps** (284 real vehicle tracks, simulated detections, simulated transport delays, position error in m)

| Camera clock | No event | 100 ms step | Transport 100 ms slower | 95% region covers, after the step |
|---|---|---|---|---|
| Stamps used as they are | 0.525 | 0.994 | 0.413 | 28% |
| Windows | 0.253 | 0.349 | 0.262 | 86% |
| `AlignmentTracker`, motion only | 0.253 | 0.293 | 0.263 | 94% |
| **`AlignmentTracker` with `StampMonitor`** | 0.253 | 0.254 | 0.263 | 99% |
| Same, but waiting for the slowest sensor | 0.294 | 0.295 | 0.308 | 99% |
| LiDAR only, no camera | 0.276 | 0.276 | 0.276 | 99% |
| Perfect stamps | 0.252 | 0.252 | 0.262 | 99% |

**What this says**

- Estimating the clock at all is the big win: error halves.
- Without steps, windows are good enough for tracking.
- After a step, motion alone recovers most of the loss, but for those seconds the camera adds nothing over LiDAR. With `StampMonitor` the step does no measurable harm.

**Limits.** The shared-error state made no difference on these tracks, since a few ms of clock error is small beside 0.25 m of detection noise. It matters when clock error × speed exceeds the noise: in a synthetic test (50 ms, 20 m/s, 0.1 m noise) it brings the consistency score NEES from 6.2 to 1.75, where 2 is ideal. The class tracks one object with a constant-velocity model. Matching detections to objects is left to you.

## 8. Low latency: what is fast and what is not

| | Time |
|---|---|
| Fuse one late detection, then predict to now | 0.02 ms + 0.01 ms (median); 99% of calls below 0.04 ms and 0.01 ms |
| Process one sensor sample in the tracker, motion only | 4–45 µs on average; 99% below 0.16 ms |
| Process one message with stamp check | 336 µs (camera), 117 µs (GNSS) on average; 99% below 1.30 ms |
| Ask for the clock of the newest message, `now()` | 9 µs on average |
| Share of one CPU core, per sensor | under 1% |
| **Age of the motion's verdict on the clock** | 0.6 s (yaw rate), 2.3–2.7 s (speed with anchor). The stamps bridge this time |
| First estimate with std below 20 ms | 1.9 s camera (windows 6.1 s), 9.4 s GNSS pose (windows 20.1 s) |

- **Detections never wait.** Only the motion's verdict is behind.
- **The new tracker does not save computing time.** A window search costs 0.5 ms and runs once every second or two. The gain is in how soon a change is known.
- Rare calls took 10–12 ms. I did not trace the cause; measure this on your target computer, which should run a real-time system.

## 9. How it was tested

| | comma2k19 | nuScenes mini | nuScenes trainval01 |
|---|---|---|---|
| Recordings used | 312 of 382 (speed must vary) | 10 scenes | 84 further scenes |
| Sensors compared | wheel, accelerometer, GNSS pose, raw GNSS | gyro, wheel, camera, LiDAR, radar, localisation | same |
| Split | by route, dev / held-out | all held-out | by scene, dev / held-out |

- **Camera** yaw rate comes from optical flow, **LiDAR** yaw rate from scan matching, **radar** speed from Doppler: simple methods, computed from the raw files by [extract_nuscenes.py](../evaluation/extract_nuscenes.py).
- **Fault added to the stamps:** 120 ms, plus 300 ppm drift, 5 ms jitter, and optionally a step of 50, 100 or 200 ms.
- **Baseline:** sliding-window correlation with a Kalman filter, rebuilt from your notes. Its lag errors match the notes (median 43.9 against 43.5 ms). It is not your TUA code, and the best TUA variants (D1, D4, reliability floor) were not re-run.
- **Fairness:** every method is scored at the same moments, using only data available by then.
- **Unit tests:** 55, including "live equals offline", "late equals in order", and one test per timing fault.
- **Uncertain timing** has its own test, described in [document 03](03_timing_uncertainty.md): seven faults and a run without any, message by message, against four simpler methods. It also covers a real fault in comma2k19.
