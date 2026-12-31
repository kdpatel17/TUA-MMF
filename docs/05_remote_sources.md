# Messages from another vehicle: late, early, and at a changing rate

*2026-12-25. Code: [tuahub/remote/](../tuahub/remote/), study: [run_remote.py](../evaluation/run_remote.py). All numbers: [results/remote.md](../results/remote.md), 46 held-out drives. Papers: [index H00](../logs/notes/H00_INDEX_remote_asynchronous_sources.md).*

## 1. Your three questions, answered

**1. How does TUA perform?**
Its tracker copes well with late data, its clock estimate does not. With the true capture times, late and out-of-order messages cost TUA's tracker 0.06 m (0.47 → 0.53 m). With TUA's own clock estimate the error is 2.6 to 3.9 m, in every situation. When the sender's clock is right, simply trusting the stamps gives 0.5 to 0.6 m. TUA also moves 3 to 32 % of the messages to a capture time *after* their arrival, which is impossible.

**2. Which papers deal with this?**
Each part exists by itself: late data (Bar-Shalom), clock from arrival times (Olson; Zhang et al.), silence as information (Sijs et al.; Suh et al.). Two patents correct or judge the clock of a V2X sender. → [index H00](../logs/notes/H00_INDEX_remote_asynchronous_sources.md)

**3. Which modules are worth using?**

| Module | Idea | Result | Use it? |
|---|---|---|---|
| A exact replay (`DelayedFuser`) | insert late data at the time of capture | 0.50 against 0.53 m for TUA's own handling | small gain |
| **smallest delay as a bound** (Olson 2010) | the fastest message shows the clock | **2.96 → 0.81 m** on average over 11 situations | **yes, first** |
| B `ArrivalMonitor` | detects clock steps at any sending rate | finds 93 to 100 % of the jumps ahead, but the tracking gets no better from it alone (2.70 → 2.70 m) | as an alarm |
| C `causal_offset` | nothing arrives before it was captured | TUA 2.96 → 2.27 m | cheap guard, not a cure |
| E `RemoteClock` | weighs "clock right", "wrong or ahead", "went back", "delay unusual" | 0.83 m on average, worst situation 1.29 m (Olson: 0.81 and 1.79 m) | if the clock may be right, or may go back |
| D `use_silence` | no message means no large change | below 0.1 % | no |

**If you change only one thing in TUA:** replace its clock estimate by "fastest message + known smallest delay". That needs one measurement: how long the fastest message takes from capture to arrival. (The 0.81 m were measured with module A as tracker. TUA's own tracker was tested with `RemoteClock` only: 0.85 m.) Everything depends on it, see [section 4](#4-where-it-breaks).

## 2. The test

Vehicle V reports an object that your car cannot see. The movement of both is real (comma2k19, 180 s per drive). V sends by the ETSI rules: after 4 m, 0.5 m/s, 4° or 1 s. That gives 4.2 messages per second, at irregular times.

| Part | Real or simulated |
|---|---|
| movement of V and the object | real, from two different drives |
| steady delays | their variation is measured on a real GNSS receiver |
| long delays, jams, losses (5 %) | simulated: smallest delay 20 to 80 ms, on top a random part with a median of 80 ms |
| clock of V | simulated: jitter 2 ms, drift 100 ppm (up to 18 ms in a drive), plus the fault of each situation |
| measurement noise | simulated: 0.3 m, 0.3 m/s |

The methods are told that the smallest delay is "50 ± 20 ms". They also get the speed of V twice: as V reports it, and as your radar measures it. TUA finds the clock by comparing the two.

## 3. Results

![Position error in ten situations](figures/remote.png)

- **Late is cheap, wrong time is expensive.** With known capture times, lateness raises the error from 0.44 to 0.50 m (+14 %). A clock 120 ms ahead raises it to 3.54 m if the stamps are trusted.
- **"Early" can be solved.** A message that seems to arrive before its capture proves that the clock is ahead. Error 0.7 to 0.9 m instead of 3.0 to 3.5 m.
- **"Clock went back" and "network got slower" look the same.** Both only make the messages seem older. `RemoteClock` keeps both open, so it is never very wrong (1.20 and 1.29 m). Olson's bound always says "network": much better if that is true (0.81 m), worse if not (1.79 m).
- **The motion hardly helps here.** Without it, `RemoteClock` is just as good (0.82 against 0.83 m). On these mostly steady drives the speed gives the clock only to about 65 ms. This explains TUA's error too: `tempalign`, also based on motion, has the same problem (2.70 m).

### The simple method is as good on average

Difference in RMSE, `RemoteClock` minus Olson's bound, both told the same smallest delay (m, 95 % interval):

| Situation | Difference |
|---|---|
| clock right (4 situations) | −0.06 to −0.07, all intervals below zero |
| clock goes back | **−0.53** [−0.67, −0.41] |
| clock 120 ms ahead / behind | +0.06 [+0.04, +0.09] / +0.10 [+0.07, +0.13] |
| clock jumps ahead (3 situations) | +0.11 to +0.16, all above zero |
| network slower for good | **+0.48** [+0.41, +0.56] |

So the choice depends on what you expect to happen, not on which method is "better". I had not written a rule for this comparison beforehand.

### Rules written before the held-out drives were scored

| Rule | Result |
|---|---|
| 1. Lateness alone costs less than 25 % | passed (14 %) |
| 2. `RemoteClock` beats TUA in all 11 situations with a known smallest delay | passed (by 0.9 to 2.3 m) |
| 3. A right clock is not made worse by more than 10 % | passed (at most 0.1 %) |
| 4. At least 90 % of jumps ahead found, fewer than 0.1 false alarms per drive | **failed**: 93 to 100 % found, but 0.109 false alarms at a steady 10 Hz (5 in 46 drives) |
| 5. Better than Olson if the clock goes back | passed |
| 6. Silence brings less than 1 % | passed |
| 7. A wrong smallest delay at least doubles the error | passed (4.5 times) |

Rule 4 had already failed on the development drives (0.12). I left the rule and the settings as they were. After writing the rules I corrected one error in `RemoteClock`: it forgot a lasting fall after 100 to 150 messages. That was found by a unit test, before any held-out drive was scored.

## 4. Where it breaks

- **The smallest delay must be known.** If it is 100 ms longer than believed, the error is 3.1 m, worse than doing nothing (0.69 m) and worse than TUA (2.59 m). The arrival times cannot show this mistake.
- **Too sure after an event.** The 95 % region of `RemoteClock` holds 94 to 95 % of the cases while nothing happens, but only 77 to 86 % after a clock step or a slower network.
- **Small errors are taken for zero.** An offset of about 30 ms is hard to tell from a right clock.
- **No real V2X recording.** Clock faults and long delays are simulated. How often they happen on the road is not answered here.
- **Mostly steady driving.** In town, with more braking, the motion should say more. That is not tested.
- The held-out recordings had already served other questions in documents 02 and 03. For this package they were scored once and not used for its design.

**Processing time:** `RemoteClock` takes 0.5 ms per message (99 %: 0.9 ms) with motion, 0.3 ms (0.7 ms) without. Olson's bound is one comparison.

## 5. What this means for a paper

**Not new:** each single module, and correcting V2X stamps per sender ([patent US 11866058](https://patents.google.com/patent/US11866058B2/en)).

**Possibly new, with a limited search:** keeping "clock went back" and "network got slower" open as probabilities for messages without a fixed rate, and handing the spread to the tracker. Its measured gain is limited to the case "clock goes back", so on its own it is a thin contribution.

**The next step is done:** a second witness that settles exactly this question, from objects that both vehicles see. It also removes the need to know the smallest delay. → [document 06](06_second_witness.md)

## 6. Use it

```python
from tuahub import DelayedFuser, RemoteClock

clock = RemoteClock(least_delay=(0.05, 0.02))         # fastest message: 50 ms from capture to arrival, +- 20 ms
fuser = DelayedFuser(sources=1)
for stamp, arrival, z, R in messages:                 # in the order of receipt
    clock.push_remote(stamp, float("nan"), arrival)   # nan: no shared motion
    c = clock.now()
    fuser.add(stamp, z=z, R=R, offset=c.offset, offset_std=c.std, jitter_std=c.jitter_std)
```

`clock.weights` shows how likely each explanation is. If the clock is certainly right, leave all this out and trust the stamps.
