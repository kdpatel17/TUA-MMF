# How to run TUA: live messages, full datasets, and the GUI

*2026-12-26. Code: [tuarun](../tuarun/). GUI: [logs/gui](../logs/gui/). This page uses the rules of ASD-STE100 Simplified Technical English. The texts have no certificate.*

The package `tuahub` is TUA. The package `tuarun` uses it. You do not need the folder `evaluation/` to run TUA.

| Task | Command |
|---|---|
| Open the GUI | `python -m tuarun gui` |
| Receive live messages | `python -m tuarun live` |
| Run a full dataset | `python -m tuarun dataset nuscenes` |

## 1. The GUI

Start this command in the folder of TUA:

```powershell
python -m tuarun gui
```

The browser opens the address `http://127.0.0.1:8765`. Only this computer can open it. Push Ctrl+C to stop the server.

| Page | What you can do |
|---|---|
| Start | Read what TUA does, with all special words |
| Explore | The left half describes the selected module, class or function. The right half shows the parts that use it, and the parts that it uses |
| Playground | Select one of five examples or your own data. If you select no part, all of TUA runs. If you select a part, you see only its inputs and its output |
| README | Read your own README files about the parts of TUA. Put them into [docs/parts](parts/README.md) |
| Papers | Read the ranked list of improvements, and one summary for each paper, with four parts. The papers are in groups, one for each module of TUA. The files are in [notes/summaries](../logs/notes/summaries/) |
| Live | Receive messages, see the map and the clock errors at this moment, make a recording |
| Datasets | Start a run on a full dataset and look at the results |
| Diagrams | Look at the interactive diagrams of Archify |

On the page **Playground**, you can select one of three tasks:

- **All of TUA**: the full hub with the map of all vehicles. This is the task if you select no part.
- **One module, class or function**: TUA runs on your data and records each call of this part.
- **Compare methods**: a maximum of three classes on the same source. Each class operates alone.

Each example has a known answer, thus you can compare it with the result. The examples are in [examples.py](../tuarun/examples.py).

The connections on the page **Explore** come from [Graphify](https://github.com/Graphify-Labs/graphify). If you change the program, make the graph again:

```powershell
python -m tuarun.code_graph
```

This command needs Graphify (`uv tool install graphifyy`). All work stays on your computer, and no language model is necessary. On this computer, Windows blocks the library that Graphify uses to read code. Thus `tuarun/code_graph.py` reads the code with Python, and Graphify makes the graph and its groups.

If the selected data do not start a function, TUA uses a fixed example. The page then tells you which example it used. TUA cannot start two functions of `tuahub`: `Collector._run` has no contents of its own, and `njit` operates only without the package numba. The page also tells you this.

## 2. Live messages

This command starts senders on your computer and receives their messages through a WebSocket connection:

```powershell
python -m tuarun live --seconds 30
```

This command sends a drive of nuScenes at its real speed:

```powershell
python -m tuarun live --play nuscenes/scene-0001
```

To use your own senders, write a settings file. An example is [live_example.json](../logs/gui/live_example.json).

```powershell
python -m tuarun live my_settings.json --record drive.tua
```

| Part of the file | Contents |
|---|---|
| `sources` | The settings of each sender. The names are the names in the class [`Source`](../tuahub/messages.py) |
| `collect` | The connections: `websocket`, `mqtt`, `kafka` or `recording`, with one decoder for each stream |
| `place` | Latitude and longitude of the origin of the map. The decoders `cam` and `cpm` need it |

The decoders are `message`, `native`, `cam`, `cpm` and `fields`. The decoder `message` reads JSON with the names of the class [`Message`](../tuahub/messages.py).

Do not write a password into the file. Write it into an environment variable, and write the name of the variable into `password_env`.

You can also use the collectors in your own program:

```python
from tuarun import collect_live

with collect_live("my_settings.json") as run:
    for state in run.updates(every=0.5, seconds=60):
        for name, source in state["sources"].items():
            if "offset" in source:
                print(name, f"{1e3 * source['offset']:.0f} ms ± {1e3 * source['std']:.0f} ms")
        print(state["tracks"])  # all vehicles on the map
```

`run.latest()` gives the newest message of each source. `run.push(message)` adds a message from a sensor in your program.

**Delay of the computer.** TUA uses the arrival time of each message. If the computer is busy, the messages wait and the arrival times are too late. The value `state["stall"]` shows the longest wait in the last 10 seconds. On a quiet computer, the messages waited 8 ms (median) and 20 ms (maximum).

## 3. Full datasets

```powershell
python -m tuarun dataset nuscenes
```

```powershell
python -m tuarun dataset comma2k19
```

```powershell
python -m tuarun dataset second_car
```

Each command writes a new folder into [results/runs](../results/runs/). It never changes an old result.

| File | Contents |
|---|---|
| `summary.md` | The result page |
| `summary.json` | The values of the result page |
| `clocks.csv` | One line for each drive, added clock error and source |
| `fusion.csv` | One line for each drive, added clock error and method |

Use `--limit 20` for a short run, `--errors 0,50,100` for other clock errors in ms, `--workers 4` for the number of processes, and `--answers` to write each answer of TUA.

### Results of the full runs of 2026-12-26

Each value is the mean time error of a source. "Without TUA" is the error of the time stamps as sent.

| Dataset | Drives | Added clock error | Source | Without TUA | With TUA |
|---|---|---|---|---|---|
| [nuScenes](../results/runs/2026-12-26_215405_nuscenes/summary.md) | 979 | 100 ms | localisation (real signal) | 100 ms | 2.2 ms |
| nuScenes | 94 | 100 ms | camera (real images) | 100 ms | 4.8 ms |
| nuScenes | 835 | 100 ms | station (simulated) | 100 ms | 5.3 ms |
| nuScenes | 979 | none | localisation | 0 ms | 2.2 ms |
| [comma2k19](../results/runs/2026-12-26_214618_comma2k19/summary.md) | 382 | 100 ms | fused pose (real signal) | 100 ms | 5.4 ms |
| comma2k19 | 382 | none | satellite receiver, its real delay | 171 ms | 45 ms or less |
| [second car](../results/runs/2026-12-26_215057_second_car/summary.md) | 202 | 100 ms | fused pose (real signal) | 100 ms | 8.5 ms |
| second car | 202 | none | satellite receiver, its real delay | 136 ms | 77 ms or less |

- In nuScenes, the mean position error of the vehicles on the map is 0.28 m with TUA and 0.55 m without TUA (100 ms added).
- Without an added clock error, the position error is 0.28 m with TUA and 0.49 m without TUA. This gain comes from the position of the station, and not from the time.
- If all clocks are correct, TUA adds a small error of 1 ms to 9 ms.
- For the satellite receiver, the true values come from satellite time. Some of these labels are incorrect. Thus the error with TUA is an upper limit. The result for the second car is not good.

## 4. What you must know

- A dataset run is not a new test. The settings of TUA come from the same datasets. For the measured rules, read [results](../results/README.md).
- In nuScenes, the signals of the car and the movement of all vehicles are real. The station, the noise and the transport delays are simulated.
- In comma2k19, the speeds of the wheels, the satellite receiver and the fused pose are real. The labels of the satellite time can be incorrect by steps of 50 ms.
- The live senders on your computer are simulated. The network connection is real. A test with real V2X equipment is still necessary.
- The map in `tuarun/object_map.py` is a simple tracker around `DelayedFuser`. It shows the effect of the time correction. It is not a new contribution.

## 5. How the parts operate together

| File | Task |
|---|---|
| [drives.py](../tuarun/drives.py) | Read a drive from a dataset, a recording, a file or a simulation |
| [live.py](../tuarun/live.py) | Receive live messages |
| [run.py](../tuarun/run.py) | Run the hub on one drive and compare the answers with the truth |
| [fusion.py](../tuarun/object_map.py) | Put the vehicles of all sources on one map |
| [batch.py](../tuarun/batch.py) | Run a full dataset |
| [probe.py](../tuarun/part_runner.py) | Run and observe one part of TUA |
| [catalogue.py](../tuarun/catalogue.py) | Read the source code for the page Explore |
| [report.py](../tuarun/report.py) | Write the results as sentences |
| [ste.py](../tuarun/text_rules.py) | Examine all texts: `python -m tuarun.text_rules` |
| [server.py](../tuarun/server.py) | Supply the GUI |
| [graph.py](../tuarun/code_graph.py) | Make the graph of all connections with Graphify |
| [examples.py](../tuarun/examples.py) | Supply the examples for the page Playground |

The descriptions of all functions are in [logs/gui/text](../logs/gui/text/). If you change a function, change its description there. The tests in [test_tuarun.py](../tests/test_tuarun.py) find each part without a description.

`tuarun` changes no file in `tuahub`. Thus the fingerprint of the frozen method stays the same.
