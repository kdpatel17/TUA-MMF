# When messages come seconds late, not milliseconds

*2026-12-25. Code: [run_long_delay.py](../evaluation/run_long_delay.py). All numbers: [results/long_delay.md](../results/long_delay.md). A stress test of the hub ([document 07](07_hub.md)) on **development data**, with simulated delays: it shows limits, it is no new proof of quality.*

## 1. The answer in short

The hub was built for delays of about 0.2 s. With seconds, it depends on **how** the messages are late. For senders to which that can happen, the hub now has an option: `Source(late=15)` means "messages may be up to 15 s late". It is off unless you set it.

| Scenario | Typical cause | Does the hub still find the right time? | With `late=15` |
|---|---|---|---|
| **Connection lost, then everything at once** | tunnel, gap in the mobile network | **Yes.** 3 to 4 ms error after 1 to 5 s of silence. But in between there is no news | Yes, 5 to 7 ms |
| **A queue of old messages waits when the hub starts** | MQTT session, Kafka | **Yes,** after about 1 s | Yes, at once |
| **Every message 1 or 2 s late** | processing in the cloud | **Mostly.** Wrong in 12 to 14 % of the scenes | Yes, wrong in 0 % |
| **Every message 3 s late or more** | several relays, a long queue | **No.** Wrong by the whole delay in 99 to 100 % | Yes, wrong in 0 to 1 % |
| **Suddenly late, or a backlog that grows, and it stays so** | receiver or broker falls behind | **Only at first.** From 3 s on, the hub changes its mind after 10 s and is then wrong by the whole delay (suddenly 3 s: 79 %, 5 s: 100 % of the simulated scenes) | Yes, wrong in 0 % |
| **Slow and irregular** | overloaded radio cell, lost packets | Wrong in 9 % (1 s on average), 17 % (3 s), 43 % (5 s) | Yes, wrong in 1 / 2 / 1 % |
| **Sender that shares no objects, always late** | vehicle out of sight | **No.** Wrong by the whole delay from 1 s on, like every method that only uses arrival times | Yes, **if its clock is right** (12 to 13 ms) |
| **Own camera, always late** | overloaded computer | Up to 0.5 s yes. At 1 s wrong by 0.5 s, at 3 s by 2.8 s. **If the hub is told the usual delay: 3 ms** | only for remote senders |

"Wrong" means: most messages of the scene are off by more than 100 ms, that is one metre at 10 m/s.

Three more results:

1. **If the sender's clock is right, trusting its stamps is better than "repairing" them.** The error then does not depend on the delay at all. And if a delay comes *suddenly*, the simple bound of Olson beats the hub: 18 to 24 ms, because it remembers the fastest message. It does not notice a clock that goes back, though.
2. **The option does both: it believes the stamp, and it checks it** as soon as both cars see the same moving object. Then a clock that is seconds behind is found as well (wrong in 4 % of the scenes), and one that goes back by seconds (5 to 7 %). Without shared objects, the option finds neither.
3. **Even with the right time, the message is old.** The object it reports has moved on: 2 m error after 1 s, 4 m after 2 s, 6 m after 3 s (usual: 0.8 m). From about 2 s on, that is more than the width of a lane.

![Share of scenes with a wrong time, and position error, for delays up to 5 s](figures/long_delay.png)

## 2. When does it happen?

With direct radio between vehicles it should not: the whole chain takes about 0.3 s ([note I03](../logs/notes/I03_measured_V2X_delays_2025-2026.md)). It is a matter of mobile networks, brokers and clouds.

| Cause | What it looks like | Source |
|---|---|---|
| Mobile network while driving | the round trip usually takes 60 to 76 ms, but up to 2 to 3 s with all three operators | Ghoshal et al., IMC 2023 ([DOI](https://doi.org/10.1145/3618257.3624814)) |
| A lost packet is sent again (MQTT, Kafka and WebSocket run on TCP) | the recommended waiting time is at least 1 s and doubles with every failed try: 1, 2, 4 s | [RFC 6298](https://www.rfc-editor.org/rfc/rfc6298) |
| Connection lost with an MQTT session | the broker keeps messages with QoS 1 and 2 and delivers them later | [MQTT 5](https://docs.oasis-open.org/mqtt/mqtt/v5.0/os/mqtt-v5.0-os.html), section 4.1 |
| Processing in the cloud, a receiver that falls behind | constant or growing | not measured here |

**The look-alike:** the clock of the sender is behind, or your own is ahead. If your computer has missed a leap second, every message looks 1 s late. If it runs on GPS time instead of UTC, 18 s. Hint: if *all* senders are late by the same amount, look at your own clock first.

## 3. Why the hub fails

A stamp is 3 s older than the arrival. Either the message took 3 s, or the clock is 3 s behind. In the arrival times both are the same. The hub has three habits that were made for milliseconds:

1. **"More than 3 s must be another time scale."** The hub then shifts the stamps by the whole difference (own sensors: from 0.45 s on). That is right for a device that counts from its start, and wrong for a slow message.
2. **"The smallest delay is about 50 ms."** Moving objects that both cars see could correct this, but only if there are some. In the scenes that failed at 1 or 2 s, the first messages contained 0.4 to 0.5 moving objects on average, in the others 0.9. Once the hub looks at the wrong moment, it finds nothing there that contradicts it.
3. **"Own objects older than 3 s are not needed."** A message that is 3 s old finds nothing to compare with.

Without shared objects no method can solve this from the messages alone: a constant delay and a constant clock error are the same thing in arrival times. Something from outside has to help: a clock set by satellite, or a delay that was measured once.

## 4. What helps if objects are shared

Share of town scenes with a wrong time, on 138 scenes of 21 drives that were not used for choosing:

| | hub as it is | four other settings | option `late=15` |
|---|---|---|---|
| always 1 / 2 / 3 / 5 s late | 12 / 14 / 99 / 100 % | 0 / 0 / 0 / 4 % | 0 / 0 / 0 / 1 % |
| suddenly 1 / 3 / 5 s late | 7 / 5 / 64 % | 0 / 0 / 1 % | 1 / 1 / 1 % |
| slow and irregular, 1 / 3 / 5 s on average | 9 / 17 / 43 % | 1 / 2 / 4 % | 1 / 2 / 1 % |
| connection lost for 1 / 3 / 5 s | 0 / 0 / 0 % | 1 / 1 / 1 % | 1 / 1 / 1 % |
| **look-alike:** clock 1 / 3 / 5 s behind | 1 / 1 / 0 % | **54 / 100 / 100 %** | 4 / 4 / 4 % |
| **look-alike:** clock goes back by 1 / 3 / 5 s | 15 / 100 / 100 % | **89 / 100 / 100 %** | 5 / 7 / 6 % |
| nothing happens: mean error | 3 ms | 6 ms | 5 ms |
| ordinary trouble: network 100 ms slower / clock 100 ms back / stamps 120 ms ahead, mean error | 21 / 26 / 9 ms | 26 / 27 / 15 ms | 24 / 29 / 16 ms |

- **Four other settings:** smallest delay 0.4 ± 1 s instead of 0.05 ± 0.02 s, a delay may change by 1.5 s instead of 0.2, own objects kept for 10 s instead of 3, another time scale only from 30 s on instead of 3. That only decides which of the two look-alikes is believed: before "the clock is behind", now "the message is slow". So this is not in the hub.
- **The option looks at both moments** and asks where the moving objects were at each of them. So it finds out which one it is.
- **It misses a wrong clock where the two cars hardly ever see the same moving object.** On the drives used for choosing, a clock went back by 3 s and was missed in 9 of 42 scenes. There, both cars saw the same moving object 3 times in the 10 s after the jump, in the other scenes 45 times (median).
- **Sometimes it is wrong for a while.** A scene counts as wrong only if most of its messages are. If all messages are 3 s late, no scene does, but in 7 of the 138 the option is off in between, for up to half of the messages. Mostly it then blames the clock. That raises the mean error to 27 ms (four other settings: 6 ms), without these 7 scenes it is 3 ms.
- **Until objects have shown the clock, the stamp is believed** and arrival times do not count. That is why the option is also right for senders without shared objects, as long as their clock is right.
- **The doubt is reported.** While nothing has decided, `std` contains the possibility that the clock is behind: 1.5 s if a stamp is 5 s old.

## 5. What you can do

| Sender | Remedy | Error then |
|---|---|---|
| other vehicle or station, messages may be seconds late | `late=15` | shared objects: wrong in 0 to 2 % of the scenes. None: that of the sender's clock |
| no shared objects, clock not to be trusted, delay constant and known | tell the hub this delay | 15 ms, tested up to 10 s |
| own sensor | measure its usual delay once and tell the hub | 3 ms, tested up to 3 s |

```python
from tuahub import Hub, Source

hub = Hub({
    "gyro": Source("reference"),
    "lidar": Source("reference"),
    "camera": Source("own", model=camera, reference="gyro", delay=(1.05, 0.02)),  # own sensor: usual delay, here 1.05 s
    "bus *": Source("remote", late=15.0),                                         # mobile network: up to 15 s late
    "traffic light *": Source("remote", delay=(2.05, 0.02)),                      # clock unknown, always the same delay: here 2.05 s
})
```

**When to use `late`:**

- **For mobile networks, brokers and clouds.** Choose it larger than the longest delay you expect. What is older counts as a wrong clock.
- **Not for direct radio.** There it costs a little: the mean error rises by 2 to 7 ms, and 1 to 4 % of the scenes are wrong instead of none.
- **Not if a sender shares no objects and its clock may jump.** The hub would not notice that any more (without the option it does).
- **The sender has to report the speed of its objects,** otherwise there is nothing to compare. In a CPM this field is optional ([structure of a perceived object](https://docs.ros.org/en/latest/api/etsi_its_cpm_ts_coding/html/structcpm__ts__PerceivedObject.html)).

**With or without the option:**

- **For direct radio, only change the belief, to `delay=(0.2, 0.2)`.** Objects need 0.2 to 0.3 s there (note I03), not 0.05 s as in the example of document 07. If messages come 0.3 s later than usual, the hub is already wrong in 10 % of the scenes with 0.05 s, and in none with 0.2 s (42 scenes). The price: a clock that is 0.3 s behind is missed in 7 %.
- **Do not brake or steer on old positions.** The age is your clock minus `answer.time`. After 1 s the error is more than twice the usual one.
- **Let old messages expire.** With MQTT 5 the sender can set a "message expiry interval", for example 2 s. Then the broker deletes what it could not deliver in time, and no flood of old messages follows a tunnel.
- **CAM: never later than 30 s.** Its stamp repeats every 65.5 s. A CAM that is 33 s old seems to come from the future, and one that is 70 s old looks like 4.5 s.

If your own car sees the object too, late messages do not help any more (0.35 m with and without them). With the wrong time they do harm: 2.5 m at 3 s, 3.7 m at 5 s.

## 6. How it was tested

| Part | Data | Scored |
|---|---|---|
| senders with objects | 138 town scenes, 21 drives (nuScenes, real movement) | second half of each 20 s scene |
| senders without objects | 17 pieces, 13 motorway drives (comma2k19, real movement) | 40 s from the event on |
| own camera, 60 ms wrong | 30 scenes, 19 drives, yaw rate from real images and real gyro | second half |
| what comes later | 24 simulated scenes of 80 s | first 10 s, and 25 to 35 s after the first late message |

The hub was told that the smallest delay is 50 ± 20 ms. With 50 ± 50 ms, as in the example of document 07, the results from 1 s on are practically the same.

Fifteen expectations were written down before the scoring ([list](../results/long_delay.md)): eleven before the first run, four more for the option. All fifteen came true. The simulated scenes were added after the first run, because the town scenes end before the hub changes its mind.

**The option came later.** The first run had scored a prototype of it on the same 138 scenes. It then went into the hub with three changes: the stamp is believed until objects have shown the clock, a delay may change by a little or by seconds, and one message as fast as usual counts as evidence for the clock. These changes were chosen on the six other drives. Compared with the prototype, the option is better if messages are 5 s late (wrong in 1 % instead of 4 %) or if the clock goes back (5 to 7 % instead of 7 to 11 %). It is worse if stamps are 120 ms ahead (4 % instead of 1 %). With the option off, the whole study of document 07 gave the same numbers as before (1,339 values).

## 7. Limits

- **Development data.** The held-out scenes are used up. The settings were chosen on six other drives, but the hub itself was developed on all of them.
- **Delays and clock errors are simulated,** and in most scenarios the sender's clock is right. So "trust the stamp" looks perfect here by construction. How often each scenario happens on the road is unknown.
- **The option needs its own study** with fresh data before anyone relies on it. Its prototype had been scored on the same scenes, so these numbers are no first look.
- **It knows only two readings.** If the clock is wrong by more than about half a second *and* the messages are slow, neither moment fits. The hub then believes the stamp and says so: `witness` is `"stamp"`, and `std` is large.
- **After a clock has gone back, `std` is too small.** 82 to 85 % of the errors lie within two standard deviations, it should be 95 %. In dense traffic the option can settle on a wrong object: in one of the scenes for choosing it stayed 0.3 s off and reported ± 0.04 s.
- **Not tested:** a real mobile network, several slow senders with objects on one network, senders that share objects only now and then, faster traffic with objects. At higher speed, the position errors grow.
