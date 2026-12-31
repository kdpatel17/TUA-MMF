# One hub for all sources: which message can prove which time?

*2026-12-25. Code: [tuahub](../tuahub/), study: [run_hub.py](../evaluation/run_hub.py), added check: [run_hub_start.py](../evaluation/run_hub_start.py). All numbers: [results/hub.md](../results/hub.md). Papers: [reading guide I00](../logs/notes/I00_READING_GUIDE_2026-12.md), close rivals: [note I01](../logs/notes/I01_time_offset_from_shared_targets_2020-2024.md).*

## 1. The answer in short

`tuahub` joins `tempalign` (own sensors) and `remotealign` (other vehicles) behind one call and feeds them from WebSocket, MQTT or Kafka. Both packages stayed unchanged for this study. One error in `tempalign` was corrected afterwards (section 6). Since 2026-12-26 both are part of `tuahub`, as [`own`](../tuahub/onboard/) and [`remote`](../tuahub/remote/).

| Question | Result |
|---|---|
| Is one entry point possible? | Yes. The **content** of a message decides which evidence it carries, its **source** how far that is trusted |
| Does the order matter? | Yes. An own clock that is 60 ms wrong and not checked makes the clocks of *others* look wrong by 41 ms instead of 4. Checking it first removes 97 % of that extra error |
| Can other senders tell a clock from the network? | If the whole network gets slower: yes. If only one sender gets slower: **no, then they do harm** (53 → 88 ms) |
| Where must the time of receipt be noted? | In the thread that reads the socket. A loop of 100 ms makes the error of senders without objects 4.6 times as large |
| Does it place hidden objects better? | Hardly: 2 to 4 cm of about 0.9 m |

All 13 rules written beforehand passed. Two weak points that I had predicted are real (section 5). Clock errors, delays and noise are simulated, the movement is real.

## 2. The idea

| The message contains | From an own sensor | From anybody else |
|---|---|---|
| speed or yaw rate | compared with a sensor whose stamps are right | arrival times |
| a list of objects | compared with objects of other own sensors, plus arrival times | compared with objects of the own sensors, plus arrival times |
| only a time stamp | arrival times | arrival times, plus other senders on the same network |

- **Own sensors first.** Only their corrected objects may judge others. Otherwise an error of the own camera is blamed on every vehicle around.
- **Two frames.** Two own sensors are compared as seen from the car. There even parked cars move, so they show the time as well. Other vehicles are compared on the map.
- **Ask the others.** If a sender suddenly seems slower, either its clock went back or the network got slower. If other senders on the same network are as fast as before, it was probably the clock.

## 3. The test

| Part | Real or simulated |
|---|---|
| movement of the own car and all vehicles, what the LiDAR hits | real: 182 held-out town scenes (28 drives) of nuScenes. **They were scored once before**, for the witness of [document 06](06_second_witness.md) |
| yaw rate of the own camera and the gyro | real, from other nuScenes recordings |
| senders without objects | send times from 15 real drives of the second car (comma2k19), not used for this before |
| clock errors, delays, losses, noise | simulated, so the truth is known |

An event happens in the middle of each scene. "Arrival times only" is Olson's bound (2010): the fastest message plus the known smallest delay. It has to be beaten in every table.

## 4. Results

![Clock error with and without checking the own clock, and what other senders add](figures/hub.png)

**Own clock 60 ms ahead.** Mean clock error of the other vehicle (ms):

| What the hub does | Nothing happens | Its clock jumps back | Network slower | Its position jumps |
|---|---|---|---|---|
| arrival times only | 20.6 | 63.3 | 21.6 | 19.4 |
| believes the own stamps | 41.0 | 41.0 | 49.3 | 40.1 |
| **checks them first** | **4.6** | **23.7** | **20.6** | **17.0** |
| for comparison: own clock right | 3.9 | 22.7 | 20.2 | 16.2 |

If the network gets slower, the simple bound is as good as the hub.

**An own camera that only sends objects** (a "smart camera") is found to within 10 ms if its smallest delay is known to 20 ms (arrival times: 16 ms), and to within 21 ms if it is not known (41 ms). Comparing on the map instead of from the car costs 12 ms more in that case.

**Time of receipt.** With shared objects, a badly noted time does little harm (4 → 11 ms with a loop of 100 ms). Without objects it is everything (8 → 37 ms).

**Real sockets on one computer** (real MQTT client, small stand-in broker, vehicles in another process): with 40 vehicles and 264 messages per second, a message is noted 0.6 ms after sending (99 %: 7 ms) and answered 0.9 ms later. The hub is busy 21 % of the time. Nothing was lost.

### Rules written before the held-out data was scored

| Rule | Result |
|---|---|
| 1. Own clock 60 ms ahead: checking beats believing in all four cases | passed (by 17 to 36 ms) |
| 2. At least 80 % of the extra error is gone | passed (97 %) |
| 3. Checking a right own clock costs at most 2 ms | passed (0.6 ms) |
| 4. Own clock steps by 60 ms: checking beats believing in three of four cases | passed (all four, by 7 to 20 ms) |
| 5. Own clock 60 ms ahead: hidden object placed better in three of four cases | passed (all four, by 2 to 4 cm) |
| 6. At least 95 % of the positions inside the 95 % region | passed (97 to 99 %) |
| 7. Own camera, delay unknown: objects beat arrival times | passed (by 20 ms) |
| 8. The same: seen from the car beats seen on the map | passed (by 12 ms) |
| 9. A loop of 100 ms at least doubles the error without objects | passed (4.6 times) |
| 10. Shared objects keep it below 15 ms wherever the time is noted | passed (at most 14 ms) |
| 11. Clock goes back: other senders lower the error by at least 30 % | passed, **but see below** |
| 12. Network slower for all: other senders lower the error | passed (by 13 to 14 ms) |
| 13. Nothing happens: they change it by at most 1 ms | passed (0.1 ms) |
| *Expected to fail:* A. one sender slower alone, the others do no harm | **failed** (32 to 34 ms worse) |
| *Expected to fail:* B. at least 90 % of the clock errors within two standard deviations | **failed** after events (62 to 66 %) |

### Added afterwards: rule 11 depends on the start

After the scoring I noticed that every sender with an event had started 30 ms ahead. That is a lucky value for a clock that then goes back. So I ran the unchanged code from five starting errors (−100, −30, 0, +30, +100 ms), each with two other senders:

| Event | Alone | With two others | Told the cause | Arrival times only |
|---|---|---|---|---|
| its clock goes back | 31 to 71 (mean 49) | 20 to 40 (mean 33) | 32 to 38 | 80 |
| network slower for all | 29 to 72 (mean 53) | 15 to 36 (mean 25) | 15 to 36 | 21 |
| network slower for it alone | 29 to 72 (mean 53) | **73 to 99 (mean 88)** | 15 to 36 | 21 |

For a clock that goes back, the others help in three of the five starts. With 100 ms at the start, in either direction, they change nothing. The 20 ms of the first run was the best case, not the usual one.

### Added afterwards: an option for messages that are seconds late

The hub got the option `late` ([document 08](08_long_delays.md)). It is off unless you set it. With the option off, I ran the whole study above again: all 1,339 numbers are the same. That checks the code, it is not a second scoring.

## 5. Where it breaks

- **One sender with a bad connection.** The others are as fast as ever, so the hub blames the clock. It is worse than without the others in all five starts. Only shared objects can settle this. If single bad connections are common in your network, give the senders no common `link`.
- **Too sure after an event.** Only 62 to 66 % of the clock errors lie within two standard deviations, instead of 95 %. With a start of −30 ms it is 82 to 89 %.
- **The pair lag must be known.** Camera and gyro differ by a constant few milliseconds even with perfect clocks. If that is not measured once, the own camera is wrong by 18 ms instead of 3, and others by 12 instead of 5.
- **Little gain in metres.** In town, 40 ms are about 20 cm at 5 m/s, and other errors are larger.
- **Delays of seconds.** If a sender is always 3 s late or more, the hub takes that for another time scale and is wrong by the whole delay. If that can happen to a sender, say so with `Source(late=...)`. What happens at which delay, and what the option costs: [document 08](08_long_delays.md).
- **Not tested:** a real broker under load, real V2X messages, motorway traffic with objects, computers that share the hub's processor.

## 6. An error found in `tempalign`

`DelayedFuser` with **eight or more sources** gave a wrong uncertainty: arbitrary numbers were added instead of a part of the process noise. No result in this project is affected, all studies use at most two sources.

The cause is not the compiler (numba), as first written here, but Intel's matrix library (MKL 2025.0.0, here on an AMD processor under Windows). In products from 12 states on, it overwrites processor registers that it must leave alone, and the compiled code kept the time step in one of them. Intel lists [errors of this version on AMD processors](https://www.intel.com/content/www/us/en/developer/articles/release-notes/onemkl/2025.html), fixed from version 2025.0.1 on. That covers this case: 2025.0.1 and 2025.3.1 leave the registers alone (tested). In all comparisons, 2025.0.1 gave the same numbers bit for bit, and 2025.3.1 changed the last digits.

**Corrected on 2026-12-25, after the study above.** `cv_predict` now keeps these numbers in memory during the product. With up to seven sources the results are the same bit for bit, with more they are now right. The fingerprint of `tempalign` changed from `46c7e5a7cd7b6c51` to `326372716bbc297b`. `ObjectFuser` in `tuahub` still refuses more than seven slots, because more were never tested there.

**Merged on 2026-12-26.** `tempalign` and `remotealign` moved into `tuahub`, and unused functions were removed. The fingerprint of the hub changed from `5450548a7d28df87` to `ec8961633c2ce390`. All parts of this study, of [document 05](05_remote_sources.md), [06](06_second_witness.md) and [08](08_long_delays.md) were repeated with the merged code: every held-out number is the same, bit for bit.

**Restructured on 2026-12-31.** Modules, classes and functions got professional names, and parts that only studies used moved to `evaluation/`. The table of old and new names is in [document 11](11_structure_and_names.md). The fingerprint of the hub is now `337f9a41c26f7e0d`. The hub study and the long-delay study were repeated: all 4,620 values are equal, and so is each rule outcome.

## 7. Which collector?

A small own one for each protocol, built on the usual client libraries. A finished streaming platform would add its own queues before the time of receipt is noted, and that time is a measurement here.

| Protocol | Good for | Look out for |
|---|---|---|
| WebSocket | one server to one car, for example a cloud service | connects again by itself; every address is its own stream |
| MQTT | many small senders, V2X stacks such as Vanetza-NAP | "retained" messages are old and are left out |
| Kafka | recording and replay, fleets | hands messages on in batches. Take the time of receipt in the car, do not use the time of the broker |

For live data in the car I would take MQTT or WebSocket, and Kafka behind it for storage.

## 8. What this means for a paper

**Not new:** estimating clock *and* position errors of sensors from shared targets, online, even with uncertain pairing (Bu, Kirubarajan, Zhou 2021 and 2023). That only differences between clocks can be seen (Li et al. 2020). A third participant that decides whose clock is wrong is part of a patent (US 12513636).

**Not found in a limited search:**

1. choosing the evidence by the content of a message and the trust by its source, with own sensors corrected first,
2. measuring how much of an own clock error is blamed on others,
3. other senders as evidence for "clock or network", including the case in which this does harm.

The first two are more a design rule with numbers than a new method. **What a paper still needs is real V2X data.** A draft in IEEE format is in [research_paper](../research_paper/README.md).

## 9. Use it

```python
from tuahub import Hub, LocalFrame, Message, Mqtt, ObjectFuser, PairModel, Recorder, Service, Source, cpm_json, warm_up

camera = PairModel(noise=0.00096, bias_walk=0.0033, support_s=0.083)  # yaw rate, camera against gyro: fit_pair on your own recordings
hub = Hub({
    "gyro": Source("reference"),                                      # stamps are right
    "lidar": Source("reference"),
    "pose": Source("pose"),                                           # position and yaw of the car
    "camera": Source("own", model=camera, reference="gyro", delay=(0.05, 0.01)),  # checked before it judges others
    "station *": Source("remote", delay=(0.05, 0.05), link="radio"),  # V2X senders on one network
    "bus *": Source("remote", late=15.0),                             # mobile network: messages may be up to 15 s late
})
frame = LocalFrame(48.7665, 11.4258)                                  # zero point of the map
fused = ObjectFuser()


def out(a):                                                           # called for every message, on the clock of the car
    print(a.message.source, f"{a.time:.3f} s, clock off by {1e3 * a.offset:+.0f} ± {1e3 * a.std:.0f} ms, seen by: {a.witness}")
    if a.xy is not None and len(a.xy):
        fused.add(a, 0)                                               # object 0 of the message; pairing objects is up to you


warm_up()
with Service(hub, [Mqtt("localhost", {"vanetza/out/cpm": cpm_json(frame, std=0.3)})], out, record=Recorder("drive.tua")) as service:
    now = service.clock()                                             # stamp own sensors on the same computer with this clock
    service.push(Message("gyro", now, now, value=0.02))
    service.push(Message("pose", now, now, value=1.57, origin=(0.0, 0.0)))
```

- **Other layouts:** `Fields("header.t", "ms", source="bus {id}", value="speed", factor=1 / 3.6)` reads any JSON by its paths.
- **Why did a clock change?** `hub.cause("station 42")` gives probabilities for clock, network and position.
- **Messages that may be seconds late:** `late` is off unless you set it. When to use it, and what it costs: [document 08](08_long_delays.md), section 5.
- **Play a drive again:** `Service(hub, [Replay("drive.tua", decoders)], out).start().join()` gives the same answers.
- **Libraries:** `paho-mqtt`, `websockets` or `kafka-python` for the protocol you use, and `msgpack`.
- **Names:** give senders from outside a prefix of their own (`"bus {id}"`), so that none can pass for an own sensor. This is no protection against forged messages.
