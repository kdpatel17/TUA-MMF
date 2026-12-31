# What is new in TUA, and what comes first

*31 December 2026. A plan, no code was changed. The 27 papers in section 4 were read in full. Papers of which only the abstract is known are listed separately in section 6. The numbers come from documents [01](01_challenges_and_contribution.md) and [03](03_timing_uncertainty.md) to [08](08_long_delays.md).*

## 1. The short answer

**The most novel part of TUA is one principle:**

> When the time of a stream seems wrong, TUA asks **what changed**: the clock, the transport, or the position of the sender. It keeps the possible causes open as probabilities, lets several kinds of evidence decide, and tells the fusion how much doubt is left.

Three modules carry it: `onboard/stamp_monitor` and `onboard/alignment_tracker` for the sensors of the car, and `remote/shared_objects` for other senders. They are the core. All other modules support the core, can come later, or are not research.

| Level | Modules | Lines | Share |
|---|---|---|---|
| **1. Core**: the contribution | `stamp_monitor`, `alignment_tracker`, `shared_objects` (with `remote/_kernels`) | 1,187 | 31 % |
| **2. Support**: needed, but do not claim it as new | `offset_filter`, `signal_buffer`, `onboard/_kernels`, `messages`, `hub`, `ego_pose`, `object_fusion` | 1,305 | 34 % |
| **3. Later**: add one at a time | `remote_clock`, `arrival_monitor`, `late_messages`, `network_path`, `wheel_slip` | 641 | 17 % |
| **4. Program**: not research | `collectors`, `decoders`, `service` | 595 | 16 % |

The remaining 74 lines are the three `__init__` files. So a TUA for the paper needs about two thirds of the present code.

## 2. All modules by priority

**How the order was made.** *Novelty* compares with the papers read in full. *Need* is the measured error without and with the module. *Proof* says how far the test can be trusted. The levels are my judgement from these three; the numbers are measured.

| # | Module | Novelty | Need: without → with | Proof |
|---|---|---|---|---|
| 1 | `stamp_monitor` + `alignment_tracker` | **High**: the combination | Camera, 10 s after a clock step of 100 ms: 28 → 4.6 ms | Real drives, injected faults. For GNSS repeated unchanged on a second car: 62.9 → 5.5 ms |
| 2 | `shared_objects` | **High**: names the cause, learns the smallest delay | Clock goes back: 81 ms with arrival times only, 44 with objects only, **30 with both** | Real movement, but the sender is simulated |
| 3 | `hub` | **Medium**: a design rule with numbers | Own clock 60 ms wrong: clocks of others 41 → 4.6 ms wrong | As above |
| 4 | `offset_filter` | **Low**: filter banks over a delay are old | It carries number 1. Not measured alone against a simple replacement | Real drives |
| 5 | `object_fusion` | **Low**: known steps | Late data 0.53 → 0.50 m. Separating shared and own error: no gain (0.254 m both) | Real tracks, simulated detections |
| 6 | `late_messages` | **Medium** | Every message 3 s late: wrong in 99 % → 0 % of the scenes | Development data only |
| 7 | `remote_clock` + `arrival_monitor` | **Low**: the bound is from Olson | 0.83 m, Olson's one-line bound alone 0.81 m | Held-out drives. One of seven rules failed |
| 8 | `network_path` | **Medium**, but it can do harm | Clock goes back: 49 → 33 ms. **One sender slower: 53 → 88 ms** | Simulated senders, five starts |
| 9 | `wheel_slip` | **High as a finding**, but another topic | GNSS pose 81.8 → 11.0 ms, raw GNSS 36.3 → 32.9 ms | Two cars. The first proof failed on the second car |
| – | `signal_buffer`, `ego_pose`, `messages`, `_kernels` | None | The others do not run without them | – |
| – | `collectors`, `decoders`, `service` | None | One rule matters: note the time of receipt in the thread that reads the socket. Otherwise the error is 4.6 times as large | Simulated |

**Why number 1 comes before number 2.** Both are the same principle. Number 1 treats the streams of a multimodal car directly (camera, LiDAR, radar, GNSS), uses real sensor data, and part of it was confirmed on a second car. Number 2 may be the clearer gap in the literature, but it has no real V2X test yet.

## 3. The core in detail

### 3.1 `stamp_monitor` + `alignment_tracker`: own sensors

**Problem.** A clock step, a lost frame and a slower transport can look the same. A wrong guess moves the data to a wrong time.

**What the papers leave open**

| Paper | What it gives | What is missing there |
|---|---|---|
| [Wodtko 2024](../logs/notes/summaries/09_wodtko.md) | A changing offset from the turning of two sensors | The uncertainty has no unit; nothing on *why* the offset changed; simulation only |
| [Hartzer 2022](../logs/notes/summaries/24_hartzer.md) | First a clock filter, then a motion filter | The mean delay goes into the offset; no clock steps |
| [Olson 2010](../logs/notes/summaries/21_olson.md) | A limit from the fastest message | No clock that goes back, no error bar |
| [E-detectors 2024](../logs/notes/summaries/02_e_detectors.md) | An alarm with a stated false-alarm rate | Says *that* something changed, not what |
| [AION](../logs/notes/summaries/11_aion.md) and [DejaVu 2026](../logs/notes/summaries/12_dejavu.md) | Show the danger, and an alarm | No size and no correction. DejaVu recommends a check with IMU and odometry, but does not test it |

**What TUA improves.** Rhythm of the stamps, arrival times and motion go into one online filter. A doubtful event stays open with a probability, and the motion decides. The answer is an offset in milliseconds with an error bar.

**Why all three are needed.** Each kind of evidence is blind to some faults: the rhythm to a constant offset, the arrival times to data that got older inside the sensor, the motion to everything while the car drives steadily.

**Weak points**

- The faults are injected. Only the wrong time labels in comma2k19 are real.
- For radar the arrival times do the work: Olson's bound reaches 17.0 ms, TUA with a known delay 18.2 ms.
- Data that silently get older stay hard: the camera is still 28 ms wrong in the first 10 s.

### 3.2 `shared_objects`: other vehicles and roadside units

**Problem.** "The clock went back" and "the network became slower" look the same in the arrival times. A wrong position of the sender adds a third cause.

**What the papers leave open**

| Paper | What it gives | What is missing there |
|---|---|---|
| [CoMET 2026](../logs/notes/summaries/18_comet.md) | A position error of the sender, tracked over messages | Trusts all stamps: a wrong clock is taken for a wrong position |
| [FreeAlign 2024](../logs/notes/summaries/08_freealign.md) | Time and position from the pattern of the objects | No memory, no error bar, does not say why |
| [Paxson 1998](../logs/notes/summaries/23_paxson.md) | Separates a clock step from a network change | Needs messages in both directions; not online |
| [Han 2026](../logs/notes/summaries/05_han_aoi.md) | From clock synchronisation to the fusion weight | The sender must cooperate; no clock jumps, no wrong position |

**What TUA improves.** One filter holds clock, smallest delay, position and heading together, and asks for each if it changed. It needs messages in one direction only. It also **learns the smallest delay**: if the belief is wrong by 100 ms, the clock error is 10 ms instead of 116 ms.

**Weak points**

- Clock, delay, noise and position error of the sender are simulated.
- Without shared objects around the event, it names the right cause in only 46 % of the scenes.
- It is too sure after an event: in the hub test, 62 to 66 % of the errors lie within two standard deviations instead of 95 %.

## 4. Which paper belongs to which module

**In TUA:** *named* = the code names this paper. *same idea* = TUA contains the idea or solves the same task, but the code does not name the paper. *not used* = only a proposal. The column *Module* shows the main module; the summary may name a second one. Details are in part 4 of each summary.

| Paper | Module | What the paper gives | What TUA adds, or could take | In TUA |
|---|---|---|---|---|
| **Level 1: core** | | | | |
| [E-detectors](../logs/notes/summaries/02_e_detectors.md) | `alignment_tracker` | Alarm with a stated rate | The alarm switches filters and never stops the tracking | named |
| [Wodtko](../logs/notes/summaries/09_wodtko.md) | `alignment_tracker`, `offset_filter` | Online offset from turning | No window, error in ms, reason for the change | same idea |
| [Hartzer](../logs/notes/summaries/24_hartzer.md) | `stamp_monitor`, `remote_clock` | Clock filter before motion filter | Open alternatives are handed over, not one time | same idea |
| [DejaVu](../logs/notes/summaries/12_dejavu.md) | `stamp_monitor`, `alignment_tracker` | Attacks on stamps | Two of the recommended defences, joined | same idea |
| [AION](../logs/notes/summaries/11_aion.md) | `alignment_tracker`, `stamp_monitor` | Alarm from the content only | Size of the error. Its faults are a good test | same idea |
| [BONE](../logs/notes/summaries/15_bone.md) | `alignment_tracker`, `remote_clock` | One plan for drift and jumps | Could take: a jump rate learned for each sender | same idea |
| [DtACI](../logs/notes/summaries/07_dtaci.md) | `alignment_tracker` | Several speeds side by side | Could take: an error band that adapts | same idea, for the offset only |
| [Conformal PID](../logs/notes/summaries/06_conformal_pid.md) | `alignment_tracker` | Error band that corrects itself | Could take: replaces the fixed `std_scale` | not used |
| [CoMET](../logs/notes/summaries/18_comet.md) | `shared_objects` | Position error as a state | Adds clock, delay, heading and the cause | named |
| [FreeAlign](../logs/notes/summaries/08_freealign.md) | `shared_objects` | Time and place from object patterns | Adds memory and an error bar. Could take: pairs by their distances | named |
| **Level 2: support** | | | | |
| [Kelly](../logs/notes/summaries/16_kelly.md) | `offset_filter` | Proof that one filter with a delay state is too sure | Many small cells instead of one linear filter | named |
| [Qin and Shen](../logs/notes/summaries/19_qin_shen.md) | `alignment_tracker`, `signal_buffer` | Offset as movement of points | Jumps, drift, error bar, no images. Baseline to add | same idea |
| [Štironja](../logs/notes/summaries/26_stironja.md) | `offset_filter`, `signal_buffer` | Radar offset online | Large offsets in one pass. Baseline to add | same idea |
| [Uncertain epochs](../logs/notes/summaries/03_uncertain_epochs.md) | `object_fusion` | Late data with an uncertain time | Shared and own share of the error; the clock is estimated | same idea |
| [Lee and Johnson](../logs/notes/summaries/27_lee_johnson.md) | `object_fusion`, `offset_filter` | Late data and unknown delay together | Clock steps, different delays for each message | same idea |
| [Julier and Uhlmann](../logs/notes/summaries/22_julier_uhlmann.md) | `object_fusion` | Safe answer for an unknown delay | The delay is learned over many messages | same idea |
| [CoBEVFlow](../logs/notes/summaries/10_cobevflow.md) | `object_fusion`, `late_messages` | Moves old data to the present | Corrected time with an error bar. Could take: turning motion | same idea, for objects only |
| [Syncline](../logs/notes/summaries/25_syncline.md) | `object_fusion`, `hub` | Clock or sensor: what limits you? | Error by probability, for each object | same idea |
| [Sync or Sink](../logs/notes/summaries/13_sync_or_sink.md) | `object_fusion`, `hub` | Defines "robust against time errors" | Could take: a "safe to fuse" value | not used |
| [WoLF](../logs/notes/summaries/01_wolf.md) | `object_fusion` | Limits the influence of wild values | Could take: softer weight instead of a hard gate | not used |
| [Goal-oriented scheduling](../logs/notes/summaries/04_goal_oriented.md) | `hub` | Which message is worth most | Leave out: it does not solve an alignment problem | not used |
| **Level 3: later** | | | | |
| [Olson](../logs/notes/summaries/21_olson.md) | `remote_clock` | Limit from the fastest message | Clock that goes back, error bar | named |
| [Moon](../logs/notes/summaries/20_moon.md) | `remote_clock` | Speed error of a clock | Online. Baseline to add | same idea |
| [Han](../logs/notes/summaries/05_han_aoi.md) | `remote_clock` | Two-way synchronisation, then weights | Works without cooperation. **The draft must cite it** | not used |
| [Real V2X delays](../logs/notes/summaries/17_v2x_delays.md) | `remote_clock`, `messages` | Measured delays on a motorway | Shows that the assumed 0.05 s is too small | not used |
| [DSM-BOCD](../logs/notes/summaries/14_dsm_bocd.md) | `arrival_monitor` | Change detector that ignores wild values | Same goal, solved in another way | same idea |
| [Paxson](../logs/notes/summaries/23_paxson.md) | `network_path`, `arrival_monitor` | Clock or network, with two directions | One direction: other senders replace the second one | same idea |

`wheel_slip` has no paper among the 27. Its closest sources are patents and a wheel calibration report ([document 01, section 4](01_challenges_and_contribution.md#4-how-new-is-it)).

## 5. What can be added later, and when

One module at a time. A module comes in only if its condition is met.

| Order | Module | Add it when | Until then |
|---|---|---|---|
| 1 | `remote_clock` + `arrival_monitor` | Senders without objects matter, and the assumed delay is corrected ([improvements, part 1](../logs/notes/summaries/00_improvements.md)) | Olson's bound: a few lines, equal on average |
| 2 | `late_messages` | Real delays of seconds occur, and it passes on fresh data | State the limit: messages less than 1 s late. At 1 s, 12 % of the scenes are already wrong |
| 3 | `network_path` | It no longer does harm when only one sender becomes slower | Shared objects decide |
| 4 | `wheel_slip` | A second paper. It needs fresh drives with single wheel speeds, and it is not connected to the hub today | Use the yaw rate as reference, or name slip as a limit |
| 5 | New ideas: adaptive error band, "safe to fuse", learned jump rate | The core is frozen and has its baselines | They stay in the [list of improvements](../logs/notes/summaries/00_improvements.md) |

`collectors`, `decoders` and `service` stay useful for the live demo. They can move out of the method, for example next to `tuarun`.

## 6. What could break the claim

1. **Close papers that are known only from their abstracts.** No free full text was found. Read these before you claim anything:

   | Paper | Threatens |
   |---|---|
   | Westenberger, Huck et al. 2011 | `stamp_monitor`: rhythm of the stamps and lost frames |
   | Bu and Zhou 2023 | `shared_objects`: clock and position errors from shared targets |
   | Li et al. 2020 | `shared_objects`: time offset from common targets |
   | Schäfer et al. 2024 | `shared_objects`: position and clock together |

2. **Two patents** were read only in parts: US 11866058 (stamps corrected for each V2X sender) and US 12513636 (whose clock is wrong?).
3. **No real V2X test.** This is the largest gap for `shared_objects`. V2X-Seq is the candidate.
4. **Missing baselines:** Wodtko for own sensors, one complete registration method for shared objects.
5. **The search was limited.** "Not found" does not mean "does not exist".

**Do not claim as new:** the filter bank, the alarm method, the limit from the fastest message, shared objects as such, late data in a Kalman filter, or "clock doubt lowers the fusion weight" (Han 2026 has it).

## 7. Next steps, before any refactoring

1. **You decide** if the core in section 1 is right.
2. Get the four papers of section 6. They can still change the order of numbers 1 and 2.
3. Test the small core against the full TUA: the same drives, once with level 1 and 2 only. If the results stay close, level 3 can leave the package. The hub calls `remote_clock`, `late_messages` and `network_path` directly today, so this test needs a small change there or a copy.
4. Only then restructure. Each change in `tuahub/` gives a new fingerprint, so the studies must run again.
