# Structure of the packages, and the old and new names

*31 December 2026.*

## 1. Three packages, three tasks

| Package | Task | Rule |
|---|---|---|
| [`tuahub`](../tuahub/) | The method. Everything that runs in the car | Only what the hub, the service or a live or dataset run uses |
| [`tuarun`](../tuarun/) | Live runs, dataset runs, the local GUI | Uses `tuahub`, never changes it |
| [`evaluation`](../evaluation/) | Studies, learning of constants, figures | Uses `tuahub`, is never used by it |

Every message takes the same way: `collectors` → `decoders` → `hub` → a clock in `onboard` or `remote` → `object_fusion`.

## 2. The modules of `tuahub`

| Module | Before | Task |
|---|---|---|
| `hub` | `hub` | Chooses the clock method for each message. The one entry point |
| `messages` | `message` | Data types: what goes in, what is known of a sender, what comes out |
| `ego_pose` | `poses` | Position and direction of the own car at any recent time |
| `object_fusion` | `fusion` | Fuses objects from late messages with uncertain clocks |
| `collectors` | `collect` | Receives, records and replays raw messages |
| `decoders` | `formats` | Bytes to messages |
| `service` | `service` | Runs collectors, decoders and hub together |
| **`onboard/`** | `own/` | **Clocks of the car's own sensors** |
| `onboard/offset_filter` | `own/offset` | Clock error from motion |
| `onboard/alignment_tracker` | `own/monitor` | Motion, stamps and arrival times together, with clock steps |
| `onboard/stamp_monitor` | `own/stamps` | Clock steps from the rhythm of the stamps |
| `onboard/signal_buffer` | `own/signals` | The last seconds of a signal |
| `onboard/wheel_slip` | `own/slip` | Reference speed, corrected for tyre slip |
| **`remote/`** | `remote/` | **Clocks of other vehicles and roadside units** |
| `remote/remote_clock` | `remote/clock` and `remote/causal` | Clock error from arrival times and motion |
| `remote/shared_objects` | `remote/witness` | Clock and position error from objects that both see |
| `remote/arrival_monitor` | `remote/arrivals` | Clock steps from arrival times |
| `remote/network_path` | `remote/link` | Clock or network? Compares all senders of a path |
| `remote/late_messages` | `remote/late` | Messages that come seconds late |
| `_kernels` in both | `_kernel` | Compiled inner loops |

In `tuarun`: `fusion` → `object_map`, `probe` → `part_runner`, `graph` → `code_graph`, `ste` → `text_rules`, `settings` → `sensor_models`.

## 3. Classes and important methods

| Before | Now |
|---|---|
| `WitnessedClock` | `SharedObjectClock` |
| `Witnessed` | `SharedObjectEstimate` |
| `OwnTracks` | `EgoObjectTracks` |
| `SlowWitness` | `LateMessageClock` |
| `Readings` | `StampInterpretation` |
| `Link` | `NetworkPath` |
| `Poses` | `EgoPoseHistory` |
| `MotionAnchor` | `ReferenceSpeed` |
| `Tracks`, `Track` (`tuarun`) | `ObjectMap`, `MappedObject` |
| `Link.hear`, `.clock_or_network` | `NetworkPath.observe`, `.clock_step_probability` |
| `Readings.hear`, `.doubt` | `StampInterpretation.update`, `.extra_variance` |
| `WitnessedClock.changed`, `.place`, `.places` | `SharedObjectClock.change_probabilities`, `.correct_position`, `.correct_positions` |

Rules for the names: a class is a thing, a method is an action, a module says what it holds. No pictures ("witness", "anchor", "link"), no short forms.

These names stay on purpose: `tuahub` and `tuarun` (your programs import them), `Source(kind="own")`, the decoder type `"native"` in the settings files, `Hub.cause` and `Aligned.witness`.

## 4. Removed or moved

| Part | What happened | Reason |
|---|---|---|
| `KafkaRecorder`, `Kafka(recorded=, topic=)` | removed | Nothing used them. `Recorder` writes recordings |
| `fit_pair`, `calibrate_std` | moved to [`evaluation/calibration.py`](../evaluation/calibration.py) | They learn constants before a drive. The hub never calls them |
| `SlipModel.fit` | moved there, now `fit_slip` | the same |
| `ArrivalMonitor.lateness` | moved to `evaluation/run_remote.py` | One study used it |
| `SlipCorrector` | stays, but is no longer exported by `tuahub` | Only `ReferenceSpeed` needs it |
| `remote/causal` | joined with `remote_clock` | One function with one user |

## 5. Old programs and saved files

- Change the imports with the tables above. There are no second names for old programs, so an old name fails at once and not silently.
- `cache/models.pkl` was written again with the new class names, with equal values. The original is `cache/models_before_2026-12-31.pkl`.
- The state before this change is in `logs/backup_before_restructure_2026-12-31.zip`.
- Older notes and the records in `results/` keep the names of their time.

## 6. Proof that the results did not change

The hub study and the long-delay study ran again with the new code (fingerprint `337f9a41c26f7e0d`), on copies. Every value was compared with `results/`, without a tolerance.

| Study | Parts | Values compared | Different |
|---|---|---|---|
| `run_hub` | `smart`, `receipt`, `link`, `town` | 894 | 0 |
| `run_long_delay` | `own 6`, `why`, `minute`, `settings`, `belief`, `town`, `road 3` | 3,726 | 0 |

The outcomes of all rules are equal too. The files in `results/` were not changed and keep the code of their time.

Limits of this check:

- Drive `G:` was not connected. The nuScenes drives came from the cache, without the accelerometer files. These studies do not read them.
- The other studies (`run_remote`, `run_witness`, `run_second_car` and others) were not repeated. For them, only the tests and the loading of each script were checked.
