# Does it hold on a second car?

*2026-12-25. Data: chunk 3 of comma2k19, 202 one-minute segments from 21 drives with a Honda Civic. The numbers are from the held-out half unless stated. All tables: [results of the second car](../results/second_car/README.md).*

## 1. The short answer

**Mostly yes.** The method was frozen and seven rules were fixed before the download. **Six rules passed, one failed.**

- **Uncertain timing (C4) works on the second car, unchanged.** After a clock step of 100 ms, the timing error is 5.5 ms, against 63 ms with motion alone.
- **Tyre slip (C1) has the same size on both cars:** κ = 0.0019 against 0.0020.
- **The rule that failed** was the proof that the effect comes from slip and not from a clock. On this car that control was too noisy to decide.
- **It led to better proofs.** On both cars the wheels follow the *slope of the road*, which no clock can know. And on the first car, one and the same clock seems to be off by 131 ms when measured with the front wheels, but by 15 ms with the rear wheels, although all four speeds are in the same message. For the second car this last test still needs a small download.

## 2. The seven rules

| | Question | First car (Toyota RAV4) | Second car (Honda Civic) | |
|---|---|---|---|---|
| 1 | Does slip make the wheel speed look early? κ in s²/m, against fused pose; raw GNSS | 0.0020; 0.0027 | 0.0019 (0.0017 to 0.0022); 0.0023 (0.0021 to 0.0026) | passed |
| 2 | Is it slip, and not a clock error? How fast the lead grows with speed, in ms per m/s: wheels; accelerometer | 2.9; −0.3 | 0.9 (−1.4 to 2.8); 0.1 | **failed** |
| 3 | Does the tracker beat sliding windows? Difference in ms, fused pose; raw GNSS | −46; −34 | −30 (−44 to −21); −31 (−72 to −14) | passed |
| 4 | Do arrival times help after a clock step of 100 ms? Error in ms, motion alone → with arrival times, fused pose; raw GNSS | 69.5 → 7.3; 89.0 → 29.1 | 62.9 → 5.5; 96.5 → 29.8 | passed |
| 5 | Better than stamping on arrival, if messages are stuck or the transport slows down? Error in ms for both cases, stamped on arrival → this work, fused pose; raw GNSS | 59 → 7 and 71 → 7; 75 → 24 and 86 → 26 | 54 → 5 and 65 → 5; 80 → 28 and 91 → 29 | passed |
| 6 | Is the reported uncertainty roughly right? Share within two standard deviations | 82 to 94% | 92 to 98% | passed |
| 7 | Does this car have wrong frame labels too? | 65 of 332 borders | 54 of 179; all noticed, no false alarm | passed |

![Lead of the wheel speed on both cars](figures/two_cars.png)

*Lead of the wheel speed over the fused GNSS pose, median per speed class, held-out half.*

## 3. Why rule 2 failed

Rule 2 looks at quick changes of speed. There the lead of the wheels should grow with speed, and that of the accelerometer should not. On the second car the wheels' lead scatters so much that its growth cannot be told from zero.

- **5 of 154 recordings go the wrong way.** In them the wheel speed looks 153 to 260 ms *late*, compared with the fused pose. All were driven at 29 to 33 m/s with almost constant speed. I do not know why. My first guess was hills, and it was wrong: an invented wheel signal with slip, on the same roads, shows no late wheel at all.
- **The first car does not fit perfectly either.** There the lead grows by 2.9 ms per m/s in this control, but slip alone would give only 0.75. I had not noticed this before.

So **slip does not explain everything the wheels do in quick changes.** The method does not depend on it: `ReferenceSpeed` takes quick changes from the accelerometer, and only the slow average from the wheels.

## 4. Better proofs that it is slip

I designed both tests after rule 2 had failed. That makes them weaker evidence than the rules above, until they are repeated on fresh drives (section 8).

### The slope of the road, both cars

Uphill the wheels push harder, even at constant speed. With slip they then turn a little faster than the car moves. A clock error cannot know whether the road goes up or down.

![How strongly the wheels follow the road slope](figures/slope.png)

*Filled: measured. Hollow: invented wheel signals with a known cause, on the same drives. All drives, 95% intervals.*

Against the fused pose the answer is clear on both cars: 2.2 and 1.9, where a clock error would give 0.0. This is rule 8, and it passed. Against raw GNSS it passed on the second car only just (2.42 against a limit of 2.35), because the raw GNSS speed of this car has an error of its own that follows the slope.

### Front against rear wheels, first car only

All four wheel speeds arrive in one message with one stamp. A clock error would hit them alike.

![Front against rear wheels](figures/axles.png)

*Left: slip constant per axle, all drives. Right: error of the clock offset against the fused pose, held-out half. Each choice of wheels has its own κ, learned on the development half.*

- **The same clock, two answers:** the window search finds an offset of 131 ms with the front wheels and 15 ms with the rear wheels.
- **Slip differs by a factor of six:** κ is 3.7 for the front wheels and 0.6 for the rear wheels (in 0.001 s²/m, against the fused pose). Against raw GNSS it is 4.1 and 0.9.
- **More slip, more error:** the window search is wrong by 41, 57 and 72 ms with rear, all and front wheels.
- **After the correction the choice no longer matters:** 17, 16 and 17 ms.
- **It is not load transfer.** When the car accelerates or climbs, weight moves to the rear and presses the rear tyres flatter. That would make the *rear* wheels turn faster, not the front ones.
- **"Why not simply use the rear wheels?"** A reviewer will ask this. It helps (57 → 41 ms), but much less than `ReferenceSpeed` (16 ms).

## 5. What a new car needs

In a second round I took κ and all noise settings from the first car. It hardly made a difference:

| Error in ms, held-out half of the second car | Own settings | Settings of the first car |
|---|---|---|
| Motion alone, injected drift and jitter, fused pose | 10.5 | 8.9 |
| Motion alone, injected drift and jitter, raw GNSS | 35.4 | 35.6 |
| With stamps and arrival times, after an event*, fused pose | 5.0 to 5.5 | 5.8 to 6.3 |
| With stamps and arrival times, after an event*, raw GNSS | 27.1 to 30.6 | 29.1 to 32.2 |
| Share within two standard deviations | 92 to 98% | 80 to 100% |

\* *all events except data that silently get older*

**Only one number per clock has to be learned for a new car: its constant latency.** For raw GNSS it is 160 ms on the first car and 188 ms on the second.

## 6. What else came out

1. **The wrong time labels are a fault of the dataset, not of one car.** Over both cars, 119 of 511 borders between files are wrong, always by whole camera frames. Use `frame_times`, not `frame_gps_times`.
2. **Motion does not reliably give the absolute latency of a GNSS receiver.** On the first car it agreed with satellite time (155 against 160 ms). On the second car it does not (193 against 133 ms). I cannot say which one is right: motion also sees delay inside the receiver, and the satellite time depends on the dataset's frame labels. The scores above are not affected, because the constant latency is learned as one number.
3. **`StampMonitor` alone is too sure of itself on this receiver.** Only 79% of its cleaned arrival times lie within two standard deviations; on the first car it was 87%, and it should be 95%.
4. **Data that silently get older remain unsolved:** 64 ms error on fused pose, no better than motion alone (64 ms).

## 7. Limits

- **Similar conditions.** Same type of recording device, and mostly the same commuting route in California.
- **GNSS clocks only.** Camera, LiDAR and radar have not been tested on new data.
- **Injected faults.** The clock steps and most arrival times are still simulated. Only the wrong labels are real.
- **Two tests came later** (section 4). For the second car, rule 8 was fixed before it was run there. The test of front against rear wheels has not been run there.
- **One departure from the plan.** The second round was meant to use *all* settings of the first car. In fact, the constant latency of each clock and the usual transport delay came from the second car's development half in both rounds.

## 8. Next step

**Fresh drives of the second car, with single wheel speeds.** Chunk 4 has 205 segments from 16 drives. The test needs 2,255 files, 40 MB in total. The rules, fixed on 2026-12-25 while no file of chunk 4 was on this computer:

- **Rule 8**, unchanged.
- **Rule 9:** front minus rear wheel speed grows with the acceleration *and* with the road slope. Both 95% intervals must lie above zero.
- **Rule 2** runs again and is reported, whatever it says.

To repeat everything in this document:

```powershell
python -m evaluation.fetch_comma 3
```

```powershell
python -m evaluation.run_second_car
```

```powershell
python -m evaluation.run_slope
```

```powershell
python -m evaluation.figures two_cars slope axles; python -m evaluation.report
```

**New fingerprint after this study:** `326372716bbc297b` instead of `46c7e5a7cd7b6c51`, because an error in `DelayedFuser` with eight or more sources was corrected ([document 07](07_hub.md), section 6). This study does not use `DelayedFuser`, so its results stay valid.

**Since 2026-12-26:** `f89ee7cf9e0bec4d`, because `tempalign` moved to `tuahub/onboard` and unused functions were removed. The whole study was repeated with the merged code, and every number is the same.

---

*Below: the plan and the later addition, exactly as written at the time.*

## The plan, fixed before the download

*Written 2026-12-25 10:01. At this time no file of the new data was on this computer; only the list of files in the archive had been read. Fingerprint of the method (all files in `tempalign/`, today [tuahub/onboard/](../tuahub/onboard/)): `46c7e5a7cd7b6c51`. The rules below are also written as code in [run_second_car.py](../evaluation/run_second_car.py).*

**Data.** Chunk 3 of comma2k19: 202 one-minute segments from 21 drives with a Honda Civic. Everything so far was developed on chunks 1 and 2, a Toyota RAV4. The recording device is of the same type.

**What may be learned from the new data.** The slip constant κ, the noise settings of the two GNSS clocks, their constant latency and the usual transport delay. All of this comes from one half of the drives (development half), with unchanged code. The other half is scored once.

**What may not change.** The method and the rules. If loading the data needs a repair, it will be reported here.

| | Question | First car | Passed on the second car if |
|---|---|---|---|
| 1 | Does tyre slip make the wheel speed look early here too? | κ = 0.0020 (fused pose) and 0.0027 (raw GNSS) | the 95% interval of κ is above zero for both, held-out half |
| 2 | Is it slip, and not a clock error? | lead of the wheel grows by 2.9 ms per m/s, that of the accelerometer by −0.3 | the interval for the wheel is above zero, and the accelerometer shows less than half of the wheel's growth |
| 3 | Does the tracker beat sliding windows? | −46 ms and −34 ms | the 95% interval of the difference is below zero for both clocks |
| 4 | Do arrival times help after a clock step of 100 ms? | 69.5 → 7.3 ms and 89.0 → 29.1 ms | the interval of the difference to motion alone is below zero for both clocks |
| 5 | Is the filter better than stamping on arrival, if messages are stuck or the transport slows down? | 7.2 ms against 59 and 71 ms; 24 and 26 against 75 and 86 ms | the interval of the difference is below zero in all four cases |
| 6 | Is the reported uncertainty roughly right? | 82 to 94% within two standard deviations | 80 to 99% for every event except silent ageing |
| 7 | Does this car have wrong frame labels too? | 65 of 332 borders | no rule for the number; all must be noticed with the device clock, without a false alarm |

**Second round.** The same held-out half is scored with *all* settings of the first car. This shows whether a new car needs its own settings. It has no pass rule.

## One test added later

*Written 2026-12-25 10:30, after rule 2 had failed and before this test was run on the second car. It was developed on the first car only.*

**Question.** Is it slip or a clock error? A clock error cannot know whether the road goes up or down. Slip does, because the wheels push harder uphill.

**Test.** [run_slope.py](../evaluation/run_slope.py) splits the speed difference between wheels and satellites into a part that follows the acceleration and a part that follows the road slope. Each gets its own constant. The slope comes from the climb rate of the satellite-based pose, not from the accelerometer. Two imitated wheel signals show what the test says for a pure clock error and for pure slip.

**Rule 8, for all drives and both satellite speeds:** the interval of the constant on the road slope lies above zero and above that of the imitated clock error, and it overlaps the interval of the constant on the acceleration.
