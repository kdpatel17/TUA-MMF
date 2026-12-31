# When you cannot trust the time stamps

*2026-12-25. Code: [tuahub/onboard/](../tuahub/onboard/). Numbers: [results/README.md](../results/README.md), held-out half unless stated. Papers: [index of the 15 new notes](../logs/notes/G00_INDEX_timing_uncertainty.md).*

## 1. Your four questions, answered

**1. Which factor affects alignment most?**
Timing errors that *all messages of a sensor share*: a constant offset and a clock step. At 100 ms they raise the tracking error by 170 and 143 mm, on top of 251 mm. Jitter of 10 ms adds 0.8 mm. What spoils the *estimate* of the offset most is tyre slip in the wheel speed (12.6 → 72.7 ms). → [Section 2](#2-which-factor-matters-most)

**2. How can each factor be corrected?**
By the trace it leaves. Clock steps, lost messages and jitter show in the rhythm of the messages. A constant offset, and data that silently get older, show only in the motion. → [Section 3](#3-how-to-correct-each-factor)

**3. Which papers deal with this?**
15 new notes (G01 to G15) describe their methods, with an [index](../logs/notes/G00_INDEX_timing_uncertainty.md) and a [bibliography](../logs/notes/references_timing_uncertainty.bib). → the closest ones are in [section 7](#7-what-is-new-and-what-is-not)

**4. What would make an uncertainty-aware module a new contribution?**
Treat the clock as a robot treats its position. The message rhythm is the odometry: exact from one message to the next, but blind to a constant error. The car's motion is the landmark: absolute, but slow. One online filter combines both, keeps doubtful events open as probabilities, and tells the fusion which error is shared. I found no paper that does this. It is built and tested here. → [Sections 4 to 6](#4-why-no-single-source-is-enough)

**Your suspicion is right, even for a public dataset.** In comma2k19, the satellite time given for the camera frames jumps by one or more whole frames at 65 of 332 borders between files. A second car shows the same fault at 54 of 179 borders. Nothing was injected there. → [Section 2](#a-real-fault-in-a-public-dataset)

**If you change only one thing in your own setup:** log when each message *arrives*, on the clock of the car. In the first 10 s after a 100 ms clock step, the camera's timing error is 25 ms if the filter sees only motion and stamps, and 4.6 ms if it also sees arrival times.

## 2. Which factor matters most?

### In fusion

![Cost of each timing error](figures/factors.png)

*One timing error at a time on the nuScenes camera, at a size that occurs in practice, for 284 real vehicle tracks with simulated detections. Orange: what is left after the repair from section 3.*

- **Large errors hurt out of proportion.** An offset of 50 ms costs 31 mm, one of 100 ms costs 170 mm. A rare step therefore matters more than constant small jitter.
- **Shared errors do not average out.** If all messages are 50 ms off, more data do not help. If each message has its own error of that size, part of it cancels (20 mm).
- **The sign matters.** A stamp 100 ms too *new* costs 170 mm, one 100 ms too *old* costs 21 mm. The data that look newest dominate the current estimate, so a stamp that is too new gives wrong data the most weight. Stamping a message on arrival always errs on this harmful side.
- **Only relative speed turns time into metres.** Position error = timing error × speed relative to your car. Above 5 m/s the offset costs 216 mm. For a car that drives ahead at your speed it costs nothing.

### In finding the offset

Other things spoil the *estimate* of the offset. Mean error in ms, second half of each recording:

| Disturbance | GNSS pose clock | Camera clock |
|---|---|---|
| none | 12.6 | 8.4 |
| **tyre slip not corrected** | **72.7** | – (uses the gyro) |
| clock step of 100 ms, motion only | 34.0 | 30.7 |
| the same, stamps checked | 10.6 | 10.7 |
| data 100 ms older | 28.2 | 25.0 |
| sensor noise doubled | 12.7 | 23.7 |
| drift of 300 ppm | 15.3 | 9.9 |
| 30 % of messages lost | 12.1 | 12.5 |
| jitter of 10 ms | 11.0 | 8.0 |

The drive itself matters as much. In the calmest third of the camera recordings the error without any disturbance is 15.6 ms, in the liveliest third 4.5 ms. While a car drives straight at constant speed, motion says nothing about an offset.

### In real clocks

Here nothing was injected.

| Stream | Jitter (std) | What else was seen |
|---|---|---|
| Camera, comma2k19 | 0.2 ms or less | 0.02 % of messages follow a gap |
| Camera, nuScenes | 0.2 ms or less | fires on a 50 ms grid and leaves out periods on purpose |
| LiDAR, nuScenes | 0.3 ms | 0.6 % follow a gap |
| Radar, nuScenes | 2.2 ms | 1.1 % follow a gap |
| GNSS, comma2k19, stamped on arrival | 9.7 ms | arrives about 160 ms (10 Hz receivers) or 190 ms (5 Hz) after the satellite time; the motion alone gives 155 and 185 ms. On a [second car](04_second_car.md#6-what-else-came-out) the two do not agree (133 against 193 ms) |

The clocks themselves run well. The largest error is the latency of data stamped on arrival, which has the harmful sign. I know of no clock step inside these recordings. So they show what a step *costs*, not how *often* it happens.

### A real fault in a public dataset

comma2k19 gives each camera frame a satellite time, `global_pose/frame_gps_times`. At 65 of the 332 borders between two files of one drive, this label jumps by whole frames of 50 ms: 56 times by one frame, 9 times by more. Three witnesses contradict it:

| Witness | What it says at these borders |
|---|---|
| the device clock of the frames | exactly one frame interval, so no frame is missing |
| the GNSS messages, which carry satellite time too | the device clock did not jump (median change 0.9 ms). They contradict the label at all 65 borders |
| the car's own motion | the pose values did not move with the label (median change 3.2 ms at the 22 jumps with clear motion) |

Seen through the label alone, this could just as well be a lost frame. That is the question of section 4, so I replayed all borders live:

- **With the label alone,** `StampMonitor` leaves the question open at 64 borders (median probability of a clock step: 0.53). At one border the jump is almost exactly one period, and it wrongly settles on a lost frame.
- **With the device clock as arrival time,** it is sure at all 65 borders. At the other 267 it raises no false alarm.

Mean timing error in the 10 s after a border, in ms, while the car was moving:

| Used to find the time | At the wrong labels (55) | At the other borders (222) |
|---|---|---|
| the label, trusted | 64 | 0.8 |
| motion only | 49 | 14 |
| motion and label | 21 | 14 |
| **motion, label and device clock** | **7.9** | **10** |

*Both halves of the data, because nothing was tuned on these borders.*

Three limits of this test:

- The device clock is clean, which makes the case easy.
- Where the label is right, trusting it beats every estimate (0.8 ms).
- While the car stands or crawls, the motion says nothing. At the 4 wrong labels left out of the table, the error averages 127 ms.

**A second car has the same fault.** There 54 of 179 borders are wrong. With the device clock, `StampMonitor` noticed all of them, without a false alarm at the other 125. While the car was moving, the error after a wrong label was 78 ms with the label trusted and 16 ms with motion, label and device clock.

**When you use this dataset,** work with `frame_times`, the device clock. Do not rely on `frame_gps_times`: it can be off by one frame, sometimes more. I found no report of this problem, neither on the web nor in the [issue list of the dataset](https://github.com/commaai/comma2k19/issues), so the maintainers may like to know.

## 3. How to correct each factor

| Factor | What reveals it | What to do | Class | Tracking error added, in mm: before → after |
|---|---|---|---|---|
| Constant offset (100 ms) | only the motion | compare the motion the sensor sees with the car's own | `AlignmentTracker` | 170 → 1.7 |
| Clock step (100 ms) | stamp interval jumps, arrivals stay regular | shift all later stamps at once; in doubt, let the motion decide | `StampMonitor` with `AlignmentTracker` | 143 → 1.9 |
| Data silently older (100 ms) | only the motion | wait for the motion; takes seconds | `AlignmentTracker` | 59 → 24 |
| Position in the sweep (± 25 ms) | known geometry | use the time of the point or image row, not of the message | your driver | 5.9 → 0.0 |
| Jitter (10 ms) | stamps scatter around the rhythm | tell the fusion (`jitter_std`) | `StampMonitor`, `DelayedFuser` | 0.8 → 1.7 |
| Late, stamp right (20 ms) | arrival late, stamp regular | insert at the capture time, never stamp again | `DelayedFuser` | 3.6, the fuser already does this |
| Lost messages (1 %) | both intervals jump by whole periods | count periods, leave the clock alone | `StampMonitor` | 0.0 → 1.8 |
| Drift (1 ms) | offset grows slowly | let the offset wander slowly in the filter | `AlignmentTracker` | −0.1 → 1.8 |
| Transport slower for good | arrivals shift, stamps stay regular | nothing: the stamps are right | `StampMonitor` | not part of this study, see section 6 |
| Tyre slip in the reference | wheel leads more at higher speed | remove the slip | `ReferenceSpeed` | offset error 72.7 → 12.6 ms |

*Where these sizes come from: see [results](../results/README.md).*

**Where correcting is not worth it.** The full chain costs 1.8 mm even if nothing is wrong. Jitter, drift and losses at these sizes cost less than that. Their repair pays off only when they are larger: at 50 ms, repairing jitter brings 20 mm down to 8.6 mm, repairing drift 29 mm down to 3.9 mm.

## 4. Why no single source is enough

Three sources can tell something about time. Each event leaves a different trace in them:

| What happened | Interval between stamps | Interval between arrivals | Offset seen by the motion |
|---|---|---|---|
| Clock step of size J | off by J | regular | changes by J |
| Messages lost | off by whole periods | off by whole periods | unchanged |
| Sensor restarts at a new phase | off by J | off by J | unchanged |
| One message late | regular | off, then back | unchanged |
| Transport slower for good | regular | off by J | unchanged |
| One bad stamp | off, then back | regular | one odd value |
| Data silently older by J | regular | regular | changes by J |
| Constant offset | regular | regular | shows its value |

**No column separates all rows. The three together do.** This is the core argument for the method. The measurements agree: every simpler method fails in a row where another one works. This work falls short only in the last row, silent ageing, where it is no faster than the motion.

![Every event against every method](figures/live.png)

*Mean timing error per message in the 10 s after an event. "Sliding window" and "motion only" use the motion, "arrival times only" is the method of Olson (2010).*

## 5. The uncertainty-aware filter

```mermaid
flowchart LR
  S[Stamp] --> M[StampMonitor<br/>rhythm of the messages]
  R[Arrival time] --> M
  M -->|corrected time, jitter,<br/>probability of a clock step| T[AlignmentTracker]
  M -->|smallest possible offset| T
  A["Car's own motion"] --> T
  V[Motion seen by the sensor] --> T
  T -->|offset, shared error, own error| F[DelayedFuser]
```

Each design choice answers one failure:

1. **Doubt stays open.** After a gap, the monitor may report "60 % lost messages, 40 % clock step". The offset filter carries both versions until the motion favours one. A hard decision could be wrong for good.
2. **Arrival times limit the offset.** Nothing arrives before it was captured, so *offset ≥ stamp − arrival*. Offsets below that are removed from the distribution.
3. **Shared and own error stay apart.** An offset error stays the same from message to message, jitter does not. `now()` returns both, and `DelayedFuser` treats them differently.
4. **The newest message gets an answer at once.** The motion needs 0.6 to 2.7 s for its verdict. The stamps bridge that time.
5. **No rhythm, no claims.** For a sensor that sends irregularly, the monitor passes the stamps on unchanged and reports how much they scatter.
6. **Optional: the usual transport delay.** If you know it roughly, pass `delay=(mean, std)`. It helps sensors that see little motion (10.9 → 8.9 ms for LiDAR, 51 → 18.3 ms for radar). The price: silent ageing is noticed later (camera 28 → 34 ms). Use it for LiDAR and radar, not for a camera.

```python
tracker = AlignmentTracker(model, stamps=StampMonitor())      # one per sensor; model from fit_pair

tracker.push_reference(t, yaw_rate)                           # the car's own motion, on the car's clock
tracker.push_remote(stamp, value, arrival)                    # one sensor message
clock = tracker.now()                                         # what is known about this very message

fuser.add(stamp, z, R, offset=clock.offset, offset_std=clock.std, jitter_std=clock.jitter_std)
```

The [README](../README.md) has a version you can run. There a camera clock jumps by 100 ms, and already the first message after the jump gets the right offset.

To see whether a timing error matters at this moment, turn it into metres: speed of the object times `clock.std`. If that is small beside the error of the sensor, the clocks are good enough.

## 6. What the tests show

### Finding the offset

Mean timing error in ms per message. The recordings are real, the clock faults are injected. *No event* is this work without a fault, the other columns are the 10 s after a clock step of 100 ms.

| Sensor clock (recordings) | No event | Window | Arrival times only | Motion only | Motion, stamped on arrival | **This work** | This work, delay known |
|---|---|---|---|---|---|---|---|
| Localisation (52) | 2.7 | 100 | 17.6 | 19.1 | 9.8 | 3.6 | 3.9 |
| Camera (49) | 3.9 | 91 | 17.3 | 28 | 9.6 | 4.6 | 4.0 |
| LiDAR (48) | 10.9 | 84 | 17.6 | 76 | 16.7 | 11.1 | 9.3 |
| Radar (49) | 51 | 111 | 17.0 | 92 | 56 | 51 | 18.2 |
| GNSS pose (145) | 7.2 | 111 | 15.3 | 69 | 14.2 | 7.3 | 6.6 |
| Raw GNSS (145) | 24 | 112 | – | 89 | 28 | 29 | – |

- **Against a clock step, stamping on arrival is a good simple remedy.** This work is better on five of six clocks, but the large differences come elsewhere. When messages get stuck, stamping on arrival is off by 53 ms (camera) and 59 ms (GNSS pose), when the transport slows down for good by 31 and 71 ms. This work stays at 3.8 to 4.1 and 7.2 ms.
- **For radar, the arrival times do the work.** The motion it sees is too noisy. With the usual delay known, this work reaches 18.2 ms, Olson's much simpler method 17.0 ms.
- **Raw GNSS is an exception.** Its stamps already are arrival times, so the rival that stamps on arrival never sees the injected fault.
- **Silent ageing stays the hard case.** Only the motion can show it. In the first 10 s the camera is still 28 ms wrong, LiDAR and radar 70 and 64 ms.
- **The reported uncertainty is roughly right.** The truth lies within two standard deviations for 82 to 98 % of the messages (ideal: 95 %). After silent ageing it is often much too small (26 to 86 %).

### Tracking objects

Position error in metres (RMSE), 284 vehicle tracks, camera with a faulty clock plus LiDAR:

| Camera clock | No event | Clock step 100 ms | Transport 100 ms slower |
|---|---|---|---|
| LiDAR only, no camera | 0.276 | 0.276 | 0.276 |
| Stamps used as they are | 0.525 | 0.994 | 0.413 |
| Sliding window | 0.253 | 0.349 | 0.262 |
| Motion only | 0.253 | 0.293 | 0.263 |
| Motion, stamped on arrival | 0.254 | 0.254 | 0.277 |
| **This work** | 0.253 | 0.254 | 0.263 |
| Perfect stamps | 0.252 | 0.252 | 0.262 |

Motion alone loses after a clock step, stamping on arrival loses when the transport slows down. This work matches the better of the two each time and stays within 2 mm of perfect stamps. Against motion alone after a clock step that is −39 mm (95% CI −58 to −25). It also removes a weak point of the first round, where the camera added nothing over LiDAR alone after a step: −22 mm (95% CI −25 to −18).

### Real transport jitter, nothing injected

comma2k19 logs satellite time next to the arrival time of its GNSS messages. That is an independent truth. `StampMonitor` lowers the scatter of the arrival times from 9.7 to 6.2 ms, and the 95th percentile from 20 to 11 ms (193 recordings). On the [second car](04_second_car.md) the scatter falls from 6.7 to 3.8 ms, but there the monitor is too sure of itself.

### Cost

One camera message takes 336 µs on average, stamp check included, and 99 of 100 stay below 1.3 ms. `now()` takes another 9 µs. Adding a detection to the fuser takes 27 µs. All of it runs on one thread, in Python with compiled kernels.

## 7. What is new, and what is not

| Part | Closest earlier work | What is different here |
|---|---|---|
| Rhythm of the messages | Huck, Westenberger et al. 2011 ([G02](../logs/notes/G02_Westenberger-Huck_PreciseTimestamping_2011.md)) follow the rhythm and detect lost frames | The result is a probability, and the motion has the last word |
| Stamp filter next to a motion filter | Hartzer & Saripalli 2022 ([G03](../logs/notes/G03_Hartzer_OneWayTimeTranslation_SSRR2022.md)) | Their stamp filter decides alone and hands over one time. Here the open alternatives are handed over |
| Limit from arrival times | Olson 2010 ([G01](../logs/notes/G01_Olson_PassiveSync_IROS2010.md)) | A hard limit inside a motion-based distribution, not the estimate itself |
| Several versions of an uncertain time | Julier & Uhlmann 2005 ([G05](../logs/notes/G05_Julier-Uhlmann_CovarianceUnion_ACC2005.md)) | Versions gain or lose weight with evidence |
| Filter bank over the offset | Lee & Johnson 2020 ([G06](../logs/notes/G06_Lee-Johnson_LatencyCompensatedVIO_2017-2020.md)) | Not new. It is the carrier for the rest |
| Clock error as a shared state | Brouk & DeMars 2024 ([note 04](../logs/notes/04_UncertainEpochs_NAVIGATION2024.md)) | Both parts of the error, shared and own, come from the same online filter |

**The claim I would defend:**

> Message stamps, arrival times and vehicle motion each miss some timing faults. A single online filter that keeps competing explanations open across all three identifies faults that none of them identifies alone, and reports how much of the remaining error is shared.

**Do not claim** any single part as new, a gain from separating shared and own error on real tracks (there was none, see below), or that nobody has done this. My search found no such paper, but it was limited. **Read G02 in full first.** I only saw its abstracts, and it is the closest threat to the novelty.

## 8. Weak points a reviewer will find

1. **Most faults are injected.** Motion, sensor data and message rhythm are real. The only real faults tested are the wrong labels of section 2: 65 on the first car and 54 on the second.
2. **Most arrival times are simulated.** The variation comes from real GNSS messages. The smallest delay is assumed to lie between 20 and 80 ms and is unknown to the methods, except to Olson's and to the variant with a known delay: both learned its usual value on the dev half.
3. **Separating shared and own error made no difference** on real tracks (0.254 against 0.254 m after a clock step). A few milliseconds of clock error are small next to 251 mm of tracking error. It pays off only with more precise sensors or poorer clocks.
4. **A clock step cannot always be told from lost messages.** If a sensor leaves out periods at will and its transport changes at the same moment, two explanations fit equally well. The filter then says so, but it needs the motion to decide.
5. **The held-out half is no longer untouched.** I changed the design after earlier runs on it. Two weaknesses found on the dev half led to the last changes. Treat the margins as slightly optimistic. For the two GNSS clocks this is settled: the frozen method passed all its rules on [a second car](04_second_car.md) it had never seen. For camera, LiDAR and radar it is not.
6. **Few vehicles:** two for the GNSS clocks, one for camera, LiDAR and radar. The detections in the tracking test are simulated.
7. **Rare false steps.** In 11 hours of untouched message streams the monitor claimed 3 clock steps. Nothing is known to have happened there, so I count them as false.

## 9. What to do next for a paper

1. **Run the finished method once on unseen camera, LiDAR and radar data.** Another part of nuScenes would do. For the GNSS clocks this is done: on a [second car](04_second_car.md) the frozen method passed all its rules.
2. **Record your own data with real faults.** Half an hour is enough to start. Log three things per message: stamp, arrival time, trigger counter. Provoke faults: restart the time synchronization, load the bus or the processor, unplug a sensor. This settles weak points 1 and 2. The 119 label jumps in comma2k19 make a good first test, because others can repeat it.
3. **Get a true reference.** A hardware trigger, or an LED that camera and data logger both see.
4. **Re-implement two published rivals:** Huck/Westenberger for the stamps, and Li & Mourikis ([G04](../logs/notes/G04_Kelly_DelayIdentifiability_2021-2026.md)) for the motion. Olson is already included.
5. **Use a real detector** instead of simulated detections.
6. **Tackle silent ageing.** It is the least solved factor. More than one motion signal per sensor, for example speed and yaw rate together, should shorten the seconds it takes now.

**Suggested title:** *"Clock step or lost frame? Online temporal alignment from message rhythm, arrival times and vehicle motion"*. The frozen method has already passed on a [second car](04_second_car.md).
