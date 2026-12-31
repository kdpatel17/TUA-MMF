# Which challenges you can address, and what is new

*2026-12-24, extended on 2026-12-25 by uncertain timing (C4) and by a second car. Based on the papers in [notes/](../logs/notes/) and on measurements on the three datasets in `G:\dataset`. All numbers come from [results/README.md](../results/README.md), held-out half of the first car, unless stated.*

## 1. The short version

There are two papers in this work. My advice on the order:

1. **First: uncertain timing (C4).** *Clock step or lost frame? One online filter that uses stamps, arrival times and motion together.* It was tested on six sensor clocks, and the frozen method also passed all its rules on a [second car](04_second_car.md). Details are in [document 03](03_timing_uncertainty.md).
2. **Then: tyre slip (C1).** The more surprising finding, and now much stronger: the effect has the same size on a second car, and on the first car the same clock seems 131 ms off with the front wheels but 15 ms off with the rear wheels, from the same message. One proof failed on the second car, and the better proofs were designed afterwards. If they hold on fresh drives ([section 6](#6-what-to-do-next-in-order)), I would put C1 first. This document explains it.

**The finding behind C1:** *a car's own motion sensors can act as a live clock reference for its other sensors, but only after tyre slip is removed, because slip looks exactly like a clock error.*

The parts:

| | Contribution | Main evidence | Main weakness |
|---|---|---|---|
| **C1** | Tyre slip imitates a clock offset that grows with speed: about 70 ms at highway speed. A one-parameter model plus an accelerometer removes most of it. | Two cars, 494 recordings, 63 drives. The wheels follow the road slope, and the front wheels differ from the rear ones | The first proof failed on the second car; the better ones came afterwards. Not confirmed on the nuScenes car |
| **C2** | A clock tracker that needs no sliding window. It follows clock steps in seconds and reports an uncertainty that is roughly right. | Camera clock: 100 ms step followed in 2.7 s (median). Windows did not follow it within the recording | Faults are injected. LiDAR and radar do not improve |
| **C3** | That uncertainty carried into object tracking with late data, with no waiting. | Tracking error after a clock step 0.293 m against 0.349 m with windows; with C4 0.254 m | Detections are simulated |
| **C4** | Stamps, arrival times and motion in one filter. Doubtful events stay open as probabilities. | Camera timing error after a 100 ms step: 28 ms with motion alone, 4.6 ms with all three | Faults are injected, most arrival times simulated |

C1 is a finding, C4 a method. C2 and C3 are sound engineering with smaller novelty; both papers need them.

![Tyre slip](figures/slip.png)

*First car. Left: apparent wheel lead over the fused GNSS pose, held-out routes. Right: the first control. The accelerometer shows no such drift.*

## 2. What the papers leave open

Read across your notes, the field splits into two halves that rarely meet:

- **Papers that compensate a delay take it as given.** 15 papers in your index do this (A01–A10, B02, B03, E02–E04; for A05 the note says "probably").
- **Papers that estimate a delay rarely say how sure they are, or need special conditions**: two-way messages (C02), offline processing (C06, D03, D04), one-frame resolution (C01), or simulation only (D01).

The table lists each open challenge, and what this work does about it.

| # | Open challenge | Where in your notes | Status now | Evidence |
|---|---|---|---|---|
| 1 | Wheel (CAN) and GNSS speed disagree at window scale, for unknown reasons | [07_lag_reliability §3](../logs/notes/07_lag_reliability.md) | **Largely explained and corrected** on two vehicles | Error of the window search by changing only the reference signal: 57.0 → 16.4 ms on the first car, 40.9 → 16.6 ms on the second |
| 2 | Windows of 10–30 s turn a clock step into a slow ramp | [02_tua_improvements](../logs/notes/02_tua_improvements.md), [05_results §6.4](../logs/notes/05_results.md) | **Addressed**: no window | Recovery from 100 ms: 2.7 s camera, 1.5 s localisation, 10.9 s GNSS pose |
| 3 | The detector stops the clock filter from following a step | [02_tua_improvements, item 1](../logs/notes/02_tua_improvements.md) | **Addressed**: detection switches between two filters and blocks neither | Same figures as row 2 |
| 4 | The method was never tried on camera or LiDAR | [10_AION](../logs/notes/10_AION_ICLR2026.md), [01_overview, Q3](../logs/notes/01_overview_and_comparison.md) | **Tested.** Works for camera; weak for LiDAR | Camera error 4.4 ms (windows 5.5, not a significant difference) but steps are followed; LiDAR 14.3 ms (windows 10.1) |
| 5 | A frozen stream raises no alarm | [02_tua_improvements, item 3](../logs/notes/02_tua_improvements.md) | **Addressed**, with false flags on two pairs | 85–100% noticed in 1–8 s; flag also on 0–16% of clean recordings |
| 6 | Clock error is treated as new noise in every message | [02_tua_improvements, item 4](../logs/notes/02_tua_improvements.md) | **Implemented; no gain on this data** | Real tracks after a clock step: position error 0.254 → 0.254 m. Synthetic 50 ms error: NEES 6.2 → 1.75 (ideal 2) |
| 7 | Reported uncertainty is not calibrated | A07 and A08 in the [index](../logs/notes/00_README_1.md); [05_results](../logs/notes/05_results.md) | **Addressed** without ground truth | 95% interval covers 86–95% per pair (windows 38–100%) |
| 8 | "Is the remaining timing error small enough?" | [12_SyncOrSink](../logs/notes/12_SyncOrSink_RTAS2024.md) | **Answered for tracking** | With C4 tracking comes within 2 mm of perfect stamps |
| 9 | False-alarm guarantee fails on real data | [05_results](../logs/notes/05_results.md) | **Improved, still open** | See section 5 |
| 10 | Small steps (50 ms) go undetected | [02_EDetectors](../logs/notes/02_EDetectors_NEJSDS2024.md) | **Partly** | With the motion alone, alarm for 73% (camera) and 41% (GNSS pose); 0% with raw GNSS, LiDAR and radar. With arrival times (C4), steps from 30 ms on are found in synthetic tests |
| 11 | Stamps are trusted, although clocks step, messages get lost and transport slows down | [G00, section 2](../logs/notes/G00_INDEX_timing_uncertainty.md) | **Addressed** (C4), except data that silently get older | Camera error after a 100 ms step 28 → 4.6 ms. All 119 wrong time labels in comma2k19 (two cars) noticed, with the device clock as arrival time |
| 12 | Clocks between vehicles, unknown relative pose | [07_FreeAlign](../logs/notes/07_FreeAlign_ICRA2024.md) | **Not addressed** | – |
| 13 | Feeding learned BEV networks | [09_CoBEVFlow](../logs/notes/09_CoBEVFlow_NeurIPS2023.md), [B02](../logs/notes/B02_AsyncBEV_ICLR2026.md) | **Not addressed** | They could take the offset and its std as input |

## 3. The contribution in detail

### C1: slip looks like delay

A driven wheel turns slightly faster than the road passes under it. In normal driving that slip is proportional to the forward force per unit mass *f*, with one constant κ:

$$ v_{wheel} = v\,(1+\kappa f) $$

On a flat road *f* is the acceleration, so

$$ v_{wheel}(t) = v(t) + \kappa v\,\dot v(t) \;\approx\; v(t+\kappa v) $$

**The wheel signal looks κ·v seconds early.** With κ = 0.0022 s²/m that is 66 ms at 30 m/s. No averaging removes it, because it is not noise.

What supports this:

1. **It grows with speed as predicted.** On held-out routes the apparent lead rises from 36 ms below 10 m/s to 98 ms above 31 m/s. On the second car it rises from 14 to 60–70 ms.
2. **κ agrees between two references and two cars.** First car: 0.0020 with the fused pose, 0.0027 (CI 0.0020 to 0.0034) with raw GNSS. Second car: 0.0019 and 0.0023. All on held-out routes.
3. **A clock error is ruled out as the only cause:**
   - *Front against rear wheels, first car.* All four speeds come in one message, so a clock error would hit them alike. But the window search finds an offset of 131 ms with the front wheels and 15 ms with the rear ones. κ is 0.0037 at the front and 0.0006 at the rear.
   - *Slope of the road, both cars.* The wheels turn faster uphill and slower downhill, by the amount that slip predicts. No clock knows the slope.
4. **More slip, more error, and the correction removes it.** The window search is wrong by 41, 57 and 72 ms with rear, all and front wheels. With the corrected reference it is 17, 16 and 17 ms.

![Front against rear wheels](figures/axles.png)

*First car. Left: slip constant per axle. Right: error of the window search with each choice of wheels, before and after the correction.*

What does not fit yet: in quick changes of speed, the wheels lead by more than slip alone explains on the first car, and on the second car the first control was too noisy to decide. [Document 04](04_second_car.md) has the details.

### C2: tracking the clock without a window

Each remote sample updates a probability distribution over the offset, so there is no window to fill or empty. Two copies run: one assumes no steps (precise), one allows them (agile). Evidence decides which to trust.

![Clock step](figures/step.png)

*Median error after a 100 ms step at the midpoint, over held-out recordings.*

### C3: fusion that knows its clock

Late detections are inserted at their corrected capture time as soon as they arrive. Waiting for the slowest sensor instead costs 0.041 m, or 16% (0.253 → 0.294 m), when all clocks are steady.

### C4: stamps, arrival times and motion together

The rhythm of the messages is exact from one message to the next, but blind to a constant error. The motion is the opposite. [Document 03](03_timing_uncertainty.md) has the argument, the tests against simpler methods, the closest papers and the weak points.

## 4. How new is it?

| Part | Closest earlier work | What is different here |
|---|---|---|
| **C1** | A [GPS/wheel calibration patent](https://image-ppubs.uspto.gov/dirsearch-public/print/downloadPdf/7957897) uses the *mirror image*: GPS lag makes the speed ratio follow acceleration. [Wheel-visual-inertial calibration](https://udel.edu/~ghuang/papers/tr_wheel-vio.pdf) estimates a constant wheel time offset. Another [patent](https://image-ppubs.uspto.gov/dirsearch-public/print/downloadPdf/11187793) aligns wheel and IMU by shifting accelerations | Slip as a *bias on delay estimates*, its κ·v law, the tests that separate the two (road slope, front against rear wheels), and the correction |
| **C2** | Kalman banks over a delay grid are old (Kenefic 1981). [Kelly et al. 2021](https://arxiv.org/abs/2106.00391) show that a delay inside one EKF is biased and suggest windows. E-detectors: Shin et al. 2024 | The combination: grid, free gain and drifting bias, outlier handling, and a likelihood ratio that is a proper e-value because it uses no overlapping windows |
| **C3** | Uncertain measurement times: Brouk & DeMars 2024. Late data: Bar-Shalom 2002 | One *shared* error per source, tied to velocity *relative to the car* |

C4 has its own comparison in [document 03, section 7](03_timing_uncertainty.md#7-what-is-new-and-what-is-not).

**How far to trust this table.** I ran several web searches and found no earlier statement of C1. That is not a literature review. Before submitting, search vehicle-dynamics work for "tyre relaxation" and "slip slope" together with "delay", and read the patents above in full. I saw them only through search summaries.

**Do not claim:** the Kalman bank, the e-detector or the consider filter as new in themselves; that the method is faster to compute than windows (it is not, see section 5); or a gain on LiDAR or radar.

## 5. Weak points a reviewer will find

1. **C1 is confirmed on two cars, but not cleanly.** κ agrees, but the control fixed in advance failed on the second car. The two better tests were designed afterwards, and the one with front and rear wheels has only been run on the first car. On the nuScenes car κ is 0.0045 with radar (CI 0.0015 to 0.0067) but −0.0014 with the localisation speed, which contradict each other. The anchor also does not help on nuScenes radar.
2. **What counts as the true offset.** I score against one constant per sensor pair. Your notes score against each recording's own wheel-based lag. **By that measure the new method looks worse** (mean 71 ms against 51 ms for windows). I think that reference is wrong, because it is itself a wheel-speed lag and so contains the slip effect. The front and rear wheels support this: they give 131 and 15 ms from the same message, so a wheel lag cannot be the truth. Hardware-synchronised data would settle it.
3. **The fused pose is not independent.** As far as I know it was computed using the same IMU, which flatters the 11 ms result. The raw GNSS result is the fair one: 67.3 → 32.9 ms.
4. **The anchor matters less with the new filter on raw GNSS.** There the filter alone reaches 36.3 ms, and the anchor adds only 3 ms. On the fused pose the anchor is essential (81.8 ms without it, 11.0 ms with it).
5. **False alarms.** The tracker is set for one per 100 hours. On GNSS pose it raised 4 in 2.5 hours. In the two worst cases I checked (dev and test), the car had stopped and the offset ended more than 100 ms wrong.
6. **With the motion alone, the camera is useless right after a step**: 0.293 m against 0.276 m with LiDAR only, because the fault does harm until it is noticed. C4 solves this if arrival times are logged (0.254 m).
7. **Injected faults and simulated detections.** The signals, trajectories and ego motion are real. The clock faults and the detection noise are not.
8. **The test half was looked at more than once.** Settings were chosen on the dev half, but earlier versions had been scored on the test half too, so treat the margins as slightly optimistic. For the two GNSS clocks this is settled: the frozen method kept its lead on a second car it had never seen ([document 04](04_second_car.md)). Camera, LiDAR and radar still need fresh data.
9. **Computing cost.** A window search takes 0.5 ms once every second or two. The new tracker takes about 2–5 ms per second of driving: more, but under 1% of one core.

## 6. What to do next, in order

For C4, the next steps are in [document 03, section 9](03_timing_uncertainty.md#9-what-to-do-next-for-a-paper). For C1:

1. **Fresh drives of the second car, with single wheel speeds.** Chunk 4 of comma2k19 has 205 segments from 16 drives; 40 MB of it are needed. The rules are fixed in [document 04, section 8](04_second_car.md#8-next-step). If the front wheels differ from the rear ones there too, the main weak point of C1 is gone.
2. **More vehicles of your own.** Record the single wheel speeds, accelerometer and an RTK-GNSS speed with a pulse-per-second time stamp. Include rear- and all-wheel drive: with rear-wheel drive, the rear wheels should show the effect.
3. **Hardware truth for the offset**, from the same recordings. It settles weak points 2, 3 and 7 together.
4. **Behaviour at standstill.** Holding the offset when the car stops should remove the worst failures.
5. **LiDAR.** Find out why the window search wins; the noise model for scan matching is the first suspect.
6. **Give the offset and its std to a learned method** such as CoBEVFlow or AsyncBEV, which today take the delay as exact. That links this work to the perception community.

**Suggested title for C1:** *"Tyre slip is not latency: a slip-aware motion anchor for online temporal alignment"*. Steps 1 to 3 make C1 a paper of its own. C2 is then the method section, and C3 the application.
