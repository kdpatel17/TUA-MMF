# TUA

Puts every message a car receives on one clock, live: its own sensors and other vehicles. Everything is in one package, `tuahub`.

**New here? Read in this order:**

1. [Slides: the idea, every step, what is new](https://claude.ai/artifact/XnnW3AmVDvQ59juhp53HBL), 17 slides (only you can open them until you share them)
2. [How TUA works: every step in charts, from the raw message to the answer](docs/09_how_tua_works.md). In a browser: [docs/09_how_tua_works.html](docs/09_how_tua_works.html)
3. The two interactive diagrams: [the whole way of a message](logs/archify/tua_dataflow.html) and [one message over time](logs/archify/tua_station_message.html)
4. [Which challenges this addresses, and what is new](docs/01_challenges_and_contribution.md)

**Want to run it?** `python -m tuarun gui` opens a local GUI: every module, class and function with a description next to its connections, a playground that runs all of TUA or one part on examples or your own data, your README files, paper summaries, live messages, and full datasets. All commands: [How to run TUA](docs/10_run_tua.md).

| Part of `tuahub/` | What it does | Before |
|---|---|---|
| `hub`, `messages`, `service`, `collectors`, `decoders`, `ego_pose`, `object_fusion` | receives messages, picks a method for each, fuses objects | `hub`, `message`, `service`, `collect`, `formats`, `poses`, `fusion` |
| [`onboard/`](tuahub/onboard/) | clock errors of the car's own sensors, tyre slip | `tuahub/own/`, `tempalign/` |
| [`remote/`](tuahub/remote/) | clock errors of other vehicles, late messages | `remotealign/` |

You import everything from `tuahub`. Structure, rules and the full table of old and new names: [document 11](docs/11_structure_and_names.md).

## All documents

- [Which challenges this addresses, and what is new](docs/01_challenges_and_contribution.md)
- [What each function does, why, and how much it helps](docs/02_methods.md)
- [When you cannot trust the time stamps: which errors matter, and how to correct them](docs/03_timing_uncertainty.md)
- [Does it hold on a second car?](docs/04_second_car.md)
- [Messages from another vehicle: late, early, at a changing rate](docs/05_remote_sources.md)
- [A second witness: was it the clock, the network or the position?](docs/06_second_witness.md)
- [One hub for all messages: own sensors, other vehicles, MQTT, Kafka, WebSocket](docs/07_hub.md)
- [When messages come seconds late, not milliseconds](docs/08_long_delays.md) (option `late` of the hub)
- [How to run TUA: live messages, full datasets, and the GUI](docs/10_run_tua.md) (package `tuarun`, it uses `tuahub` and changes nothing in it)
- [What every function does, one by one](logs/describe_modules/01_modules.md)
- [All measured results](results/README.md)
- [What to improve next: the ideas of 27 papers in one order](logs/notes/summaries/00_improvements.md)
- [Structure of the packages, and the old and new names](docs/11_structure_and_names.md)
- [What is new in TUA, and what comes first: papers, modules, priorities](docs/12_novelty_and_priorities.md)
- [Summaries of 27 papers, each read in full, with ideas for TUA](logs/notes/summaries/) (also on the page "Papers" of the GUI)
- [Reading guide: which papers to read, and in which order](logs/notes/I00_READING_GUIDE_2026-12.md)
- [Paper in IEEE format, draft](research_paper/README.md)

Needs Python 3.10 or newer (tested with 3.14). All packages, with the versions that were tested, are in [requirements.txt](requirements.txt):

```powershell
python -m pip install -r requirements.txt
```

For the methods alone, the first block of that file is enough: `numpy`, `scipy`, `numba`.

## Quick start

A camera clock is 120 ms wrong and jumps by another 100 ms after 20 s. Track it against the gyro, then fuse a late detection:

```python
import numpy as np
from tuahub import AlignmentTracker, DelayedFuser, PairModel, StampMonitor

# noise settings of this sensor pair; fit your own with fit_pair and calibrate_std
tracker = AlignmentTracker(PairModel(noise=0.001, bias_walk=0.003, support_s=0.08), stamps=StampMonitor())
yaw_rate = lambda t: 0.2 * np.sin(0.8 * t) + 0.1 * np.sin(2.1 * t)
rng = np.random.default_rng(0)

events = [(0.01 * k, "gyro", 0.01 * k) for k in range(3000)]                                   # 30 s on the car's clock
events += [(0.08 * k + 0.04 + rng.exponential(0.01), "camera", 0.08 * k) for k in range(370)]  # arrives 40 ms later or more
for arrival, sensor, t in sorted(events):
    if sensor == "gyro":
        tracker.push_reference(t, yaw_rate(t))
        continue
    stamp = t + 0.120 + (0.100 if t > 20 else 0.0)
    tracker.push_remote(stamp, yaw_rate(t) + rng.normal(0, 0.003), arrival)
    clock = tracker.now()                                                                      # about this very message
    if 19.9 < t < 20.1:
        print(f"captured {t:.2f} s, offset {1e3 * clock.offset:.0f} ms, std {1e3 * clock.std:.0f} ms")

fuser = DelayedFuser(sources=1)
fuser.add(stamp, z=[25.0, 3.0], R=0.25 * np.eye(2), offset=clock.offset, offset_std=clock.std, jitter_std=clock.jitter_std)
state, covariance = fuser.predict(arrival)                                                     # position and velocity now
```

Already the first message after the jump gets the right offset, because the arrival time gives the jump away. Without arrival times, leave the third argument out: the motion then has to find the jump, which takes seconds.

`now()` returns `None` until the motion has given a first estimate.

For a speed signal, use `ReferenceSpeed` as the reference instead of raw wheel speed.

## Repeat the evaluation

Datasets are read from `G:/dataset` (or the folder in `TA_DATASETS`) and never written to. Derived data goes to `cache/`. From this folder:

```powershell
python -m pytest -q tests
```

```powershell
python -m evaluation.run_clock
```

Then `run_slip`, `run_slope`, `run_freeze`, `run_stamps` and `run_latency` in the same way. Each takes about a minute, `run_slope` a little longer.

The studies on uncertain timing take 1 to 7 minutes each. They first learn constants on the development half (`dev`), then score the held-out half:

```powershell
python -m evaluation.run_uncertain nuscenes dev; python -m evaluation.run_uncertain nuscenes
```

```powershell
python -m evaluation.run_uncertain comma2k19 dev; python -m evaluation.run_uncertain comma2k19
```

```powershell
python -m evaluation.run_factors offset dev; python -m evaluation.run_factors offset; python -m evaluation.run_factors tracking
```

```powershell
python -m evaluation.run_fusion; python -m evaluation.run_labels
```

The second car needs a download of 33 MB from [comma2k19](https://github.com/commaai/comma2k19), once. The second command then repeats all comma2k19 studies on it in about 8 minutes:

```powershell
python -m evaluation.fetch_comma 3
```

```powershell
python -m evaluation.run_second_car
```

Messages from another vehicle, about 3 minutes for the development drives and 8 for the held-out ones. This study also reads the original TUA package from `C:/personal/ChronoFusion_TA_Report` (or the folder in `TA_TUA`), without changing it:

```powershell
python -m evaluation.run_remote dev; python -m evaluation.run_remote
```

The second witness, about 1 minute for the development scenes and 4 for the held-out ones. The first run also prepares the scenes and needs the nuScenes annotations for that:

```powershell
python -m evaluation.run_witness dev; python -m evaluation.run_witness
```

The hub, 20 to 45 seconds per part on the development data and a few minutes on the held-out data. `live` measures the speed of this computer over real sockets:

```powershell
foreach ($part in "town", "smart", "receipt", "link", "live") { python -m evaluation.run_hub dev $part }
```

```powershell
foreach ($part in "town", "smart", "receipt", "link") { python -m evaluation.run_hub test $part }; python -m evaluation.run_hub rules
```

```powershell
python -m evaluation.run_hub_start link; python -m evaluation.run_hub_start town
```

The stress test with messages that come seconds late, about 15 minutes:

```powershell
foreach ($part in "choose", "settings", "belief", "town", "why", "road 3", "own 6", "minute", "rules") { python -m evaluation.run_long_delay $part.Split(" ") }
```

The charts of document 09: trace the example drive, then write the pages:

```powershell
python -m evaluation.explain; python -m evaluation.explain_pages
```

Finally `figures` and `report` write the figures and the results page. Without the cache, run `python -m evaluation.extract_nuscenes` first; that takes longer, because it reads the raw images and point clouds.
