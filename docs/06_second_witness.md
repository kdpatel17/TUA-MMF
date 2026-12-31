# A second witness: was it the clock, the network or the position?

*2026-12-25. Code: [witness.py](../tuahub/remote/shared_objects.py), study: [run_witness.py](../evaluation/run_witness.py). All numbers: [results/witness.md](../results/witness.md), 182 held-out town scenes from 28 drives. Papers: [note H01](../logs/notes/H01_shared_objects_as_second_witness.md).*

## 1. The answer in short

[Document 05](05_remote_sources.md) ended with an open question: "the sender's clock went back" and "the network got slower" look the same in the arrival times. Objects that both vehicles see can settle it.

| Question | Result |
|---|---|
| Does it name the right cause? | In 77 to 98 % of the scenes, 3 s after the event. For a clock going back 77 %, at the end of the scene 87 % |
| Can its confidence be trusted? | Where it is at least 90 % sure, it is right in 98 % (clock back alone: 93 %) |
| Does it help the position of a hidden object? | If the clock goes back: 1.07 → 0.91 m. With a perfect clock it would be 0.85 m |
| Must the smallest delay still be known? | No. If the belief is wrong by 100 ms, the clock error is 10 ms instead of 116 ms |
| What does it cost if nothing is wrong? | 0.2 % more error, 0.4 ms per message (99 %: 0.7 ms) with six shared objects |

All ten rules written beforehand passed. The faults are simulated, so this shows that the method works, not how often it is needed on the road.

## 2. Why it works

If the sender's clock is wrong by θ and its position by p, then an object with velocity v is reported at `true place − v·θ + p`. That gives each cause its own fingerprint:

| What changed | Parked object | Moving object | Arrival time minus stamp |
|---|---|---|---|
| clock | stays | shifted along **its own** velocity | changes |
| position | shifted | shifted by the same amount | stays |
| network | stays | stays | changes |

Shared objects alone fail when everything drives alike: at 10 m/s, "clock 100 ms back" and "position 1 m ahead" give identical reports. Arrival times alone cannot tell clock from network. Together, any two causes differ in at least one column.

`SharedObjectClock` keeps up to 15 explanations of the past ("the clock changed 2 s ago", "nothing changed", …). Each has its own estimate of clock error, smallest delay, position and heading. Every message makes some of them more likely. The tracker gets the average and the full spread.

## 3. The test

Another vehicle V reports what it sees. One object is hidden from your car and gets scored. The others are the witness, if your car sees them too.

| Part | Real or simulated |
|---|---|
| movement of all vehicles, at the same place and time | real: annotated nuScenes town scenes that no other study here had used |
| which objects your LiDAR sees | real: at least 5 LiDAR points |
| noise (0.25 to 0.3 m), position error of V (0.5 m, slowly changing), heading error (0.5°) | simulated |
| delays, losses, clock of V | simulated, as in [document 05](05_remote_sources.md) |

The scenes were split by drive into a development and a held-out half. An event happens in the middle of each scene of about 18 s. The witness is told a smallest delay of "50 ± 50 ms"; the other methods get "50 ± 20 ms".

**The strongest simple rival** is not a weak one: the clock from arrival times first, then a position correction from the same shared objects, with the same code. "Trusted stamps + position" is the idea of [CoMET](https://arxiv.org/abs/2611.09121) (November 2026), rebuilt here in a simple form, not their code.

## 4. Results

![Clock error, and what the witness says has changed](figures/witness.png)

- **Both witnesses are needed.** After a clock going back, the clock error is 30 ms with both, 44 ms with objects only and 81 ms with arrival times only.
- **The smallest delay is learned.** This was the weakest point of document 05. The shared objects measure it, and it stays useful while nothing is shared.
- **The position correction matters more than the clock in town.** Shared objects alone, with trusted stamps, bring 1.27 → 0.86 m even if nothing is wrong with the clock. At a median of about 5 m/s, 100 ms are only half a metre.

RMSE of the hidden object when the clock goes back 100 ms (m), with the difference to the witness and its 95 % interval:

| Method | All objects shared | Only V itself shared | Nothing shared for 4 s |
|---|---|---|---|
| arrival times, then position | 1.07 | 1.13 | 1.04 |
| trusted stamps + position | 1.00 | 1.11 | 0.99 |
| `RemoteClock`, then position | 0.97 | 1.09 | 0.97 |
| **witness** | **0.91** | **1.04** | **0.93** |
| true clock, then position | 0.85 | 1.00 | 0.86 |
| witness minus `RemoteClock`, then position | −0.07 [−0.10, −0.05] | −0.05 [−0.07, −0.04] | −0.04 [−0.05, −0.03] |

I added the last row afterwards, with the same frozen code. My rules compared with the first two rows, but `RemoteClock` with a position correction turned out to be the hardest rival here. It is still beaten, by less.

In the other situations the witness is about as good as "arrival times, then position" (at most 0.02 m apart), except for a wrong smallest delay (0.95 against 1.28 m).

### Rules written before the held-out scenes were scored

| Rule | Result |
|---|---|
| 1. Blames nobody in at least 95 % of the scenes without an event | passed (98 to 99 %) |
| 2. Clock back: better than arrival times, then position | passed (by 0.10 to 0.15 m) |
| 3. Clock back: better than trusted stamps + position | passed (by 0.06 to 0.10 m) |
| 4. Clock back: less than half the clock error of the arrival times | passed (37 %) |
| 5. Right cause in at least 75 %, mean of four events | passed (86 %) |
| 6. Where 90 % sure, right in at least 95 % | passed (98 %) |
| 7. Learns the smallest delay: within 5 % of the true clock | passed (3 %) |
| 8. Costs less than 2 % if nothing is wrong | passed (0.2 %) |
| 9. Clock back: arrival times help the objects | passed (30 against 44 ms) |
| 10. At least 95 % inside the 95 % region | passed (98 to 99 %) |

Rule 7 first compared with the wrong row (true clock *and* true position). I corrected that after the development scenes and before the held-out ones, and left the limit of 5 % as it was.

## 5. Where it breaks

- **Nothing shared, nothing known.** If no object is shared for 4 s around the event, it names the right cause in 46 % of the scenes and a wrong one in 32 %. It is rarely sure then (7 %), and those few verdicts are mostly wrong. At the end of the scene it is right in 84 %.
- **Too many false alarms for a warning lamp.** It blames somebody wrongly in 1 to 2 % of the 4 s windows without an event. That is about one false verdict every four minutes. Use the spread it gives to the tracker, not the verdict.
- **It needs different movements.** In the third of the scenes in which the shared objects move most alike, a clock going back is recognised in 69 %, in the third with the most variety in 85 %.
- **A slower network** is found in 77 %, and the clock error is no better than with arrival times alone (21 ms each). With objects only it is 16 ms.
- **The regions are too large:** 98 to 99 % of the errors are inside the 95 % region. Part of this comes from the tracker, which shows the same with the true clock.
- **Simulated:** noise, position error, delays and clock of the sender. The hidden object is reported by V in every scene. Real V2X position errors may change faster than here.
- **Town speeds only.** On a motorway the same clock error costs more metres, but the traffic moves more alike. Not tested.

## 6. What I learned while building it

- **Position and velocity of the own tracks come from the same detections, so their errors are linked.** That looks like a clock error in every message. With objects moving alike, the estimate crept away by up to 190 ms while claiming 15 ms. My first explanation was wrong; error-free tracks showed the real one. The filter now takes this out on average.
- **No message arrives before it was measured.** Without this bound, the smallest delay drifted to impossible values when it was only vaguely known. With it, the clock error without any shared object fell from 46 to 8 ms in the test world.
- **A wrong pair stays wrong.** The car beside the sender is easily taken for the sender. So each explanation remembers which pairs it holds for wrong.

## 7. What this means for a paper

**Not new:** using shared objects to correct the position of a sender (CoMET), to find a time shift (FreeAlign; Schäfer et al., DLR; Li et al.), and the bound from the fastest message (Olson). In document 05 I called the shared objects a promising next step without knowing how close these papers are.

**Not found in a limited search:**

1. deciding *which part changed* (clock, network or position), with probabilities, from shared objects and arrival times together,
2. learning the smallest delay of a sender from shared objects.

That is a clearer contribution than `RemoteClock` alone. Two things are missing before a claim: reading CoMET, Schäfer et al. and Li et al. in full, and **a test on real V2X recordings** such as V2X-Seq, where the position error and the delays are real.

## 8. Use it

```python
from tuahub import EgoObjectTracks, SharedObjectClock

own = EgoObjectTracks()                                  # detections of your own car, with track numbers
source = SharedObjectClock(own)                       # one per sender

own.push(t, ids, xy)                               # every scan of your own sensors, world frame, metres
source.push(stamp, arrival, xy, origin=sender_xy)  # every message, in the order of receipt

now = source.now()                                 # now.offset, now.std, now.least_delay, now.pose
place, spread = source.place(hidden_xy, hidden_v)  # corrected position of an object only the sender sees
source.changed(since=arrival - 3.0)                # probabilities for "clock", "network" and "position"
```

Give the filter the sender itself as one of the objects if the message contains it. It is often the only one you share.
