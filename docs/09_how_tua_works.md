# How TUA works: one drive, every function

*Made by [explain.py](../evaluation/explain.py) and [explain_pages.py](../evaluation/explain_pages.py) from a run that was really recorded. The arrows are calls that happened, the numbers are what came back. Open [09_how_tua_works.html](09_how_tua_works.html) in a browser if your editor does not draw the charts. For a first look, start with the [interactive overview](../logs/archify/tua_dataflow.html).*

**Reading order.** Parts 1 to 3 explain the idea and need no code. Part 4 opens every step down to the last function. Part 5 says what is new and what is not.

- [1. The problem](#1-the-problem)
- [2. The whole way in one picture](#2-the-whole-way-in-one-picture)
- [3. An example drive, with the truth next to it](#3-an-example-drive-with-the-truth-next-to-it)
- [4. Every step, down to the last function](#4-every-step-down-to-the-last-function)
- [5. What is new, and what is not](#5-what-is-new-and-what-is-not)
- [6. What never ran](#6-what-never-ran)
- [7. Make this page again](#7-make-this-page-again)

## 1. The problem

A car combines its own sensors with messages from other vehicles. Every message says **when** it was measured, but that time stamp can be wrong: a clock runs ahead or jumps, or a message is late. At 50 km/h, an error of 100 ms puts an object 1.4 m in the wrong place.

TUA finds for every sender how far its clock is off (the **offset**: stamp minus true time), and how sure that is. It gives each message back on the clock of the car. It needs no special messages from the sender, and it answers every message at once.

**The idea:** a message carries evidence about its own time. TUA uses whatever the message contains.

| The message contains | Evidence for its time | Code |
|---|---|---|
| turn rate or speed | the same movement, seen by a sensor with right stamps | `AlignmentTracker` |
| a regular rhythm of stamps | a clock step breaks the rhythm, a slow message does not | `StampMonitor` |
| objects | driving objects lie in the wrong place if the clock is wrong | `SharedObjectClock` |
| only a stamp | nothing arrives before it was sent; other senders on the same network | `RemoteClock`, `NetworkPath` |

## 2. The whole way in one picture

**Chart 1.** From the raw message to the fused object, with the results of the example drive.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 16, "rankSpacing": 44, "padding": 8, "wrappingWidth": 400}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart LR
  raw["<b>Raw messages</b><br/>bytes + time of receipt"]:::io
  dec["<b>Decoder</b><br/>source, stamp,<br/>value or objects"]:::io
  hub["<b>Hub.push</b><br/>what does the message contain?"]:::hub
  ref["<b>Own reference</b><br/>gyro, radar, LiDAR, position:<br/>stamps are right"]:::map
  mot["<b>AlignmentTracker</b><br/>own camera<br/>truth +120 ms<br/>answer +119 ± 6 ms"]:::own
  obj["<b>SharedObjectClock</b><br/>station that sends objects<br/>truth −80 ms<br/>answer −84 ± 8 ms"]:::remote
  late["<b>LateMessageClock</b><br/>bus, 2.5 s late<br/>truth 0 ms<br/>answer −1 ± 6 ms"]:::remote
  arr["<b>RemoteClock</b><br/>car with a bare stamp<br/>truth +30 ms<br/>answer +5 ± 15 ms"]:::remote
  trk["<b>RemoteClock + motion</b><br/>truck that reports its speed<br/>truth +150 ms<br/>answer +154 ± 6 ms"]:::remote
  ali["<b>Aligned</b><br/>message on the clock of the car:<br/>offset, uncertainty, corrected objects"]:::hub
  fus["<b>ObjectFuser</b><br/>hidden object<br/>0.49 m wrong as sent<br/>0.23 m after fusion"]:::fusion
  raw --> dec --> hub
  hub -- right stamps --> ref
  hub -- turn rate --> mot
  hub -- objects --> obj
  hub -- objects, late --> late
  hub -- only a stamp --> arr
  hub -- speed --> trk
  ref -. compared with .-> mot
  mot -. checked objects are witnesses .-> obj
  mot --> ali
  obj --> ali
  late --> ali
  arr --> ali
  trk --> ali
  ali --> fus
  classDef io fill:#e9edf2,stroke:#5b6b7d,color:#1b1f24
  classDef hub fill:#ebe5fb,stroke:#6d4bc4,color:#1b1f24
  classDef own fill:#dff3e8,stroke:#1f8a5b,color:#1b1f24
  classDef remote fill:#fdeedc,stroke:#c26a12,color:#1b1f24
  classDef fusion fill:#fde5ea,stroke:#b83250,color:#1b1f24
  classDef map fill:#e4f0fd,stroke:#2a6fb8,color:#1b1f24
  classDef you fill:#ffffff,stroke:#1b1f24,color:#1b1f24
```

## 3. An example drive, with the truth next to it

The drive is simulated and lasts 30 s, so the truth is known. 6,405 raw messages went in, 1,905 were answered, and none was lost. At 20 s three clocks jump: the camera, station 7 and car 12.

| Sender | Answer rests on | True clock error, 5 to 20 s | Answer | True, 25 to 30 s | Answer |
|---|---|---|---|---|---|
| Own camera, turn rate | motion, rhythm of the stamps, arrival | +120 ms | +119 ± 6 ms | +200 ms | +200 ± 4 ms |
| Own camera, objects | same clock as its turn rate | +120 ms | +119 ± 6 ms | +200 ms | +200 ± 4 ms |
| Station 7, objects (V2X) | shared objects, arrival | −80 ms | −84 ± 8 ms | −180 ms | −186 ± 5 ms |
| Car 12, only a stamp | arrival | +30 ms | +5 ± 15 ms | −70 ms | −52 ± 38 ms |
| Car 13, only a stamp | arrival | −50 ms | −42 ± 28 ms | −50 ms | −43 ± 28 ms |
| Car 14, only a stamp | arrival | +70 ms | +63 ± 22 ms | +70 ms | +63 ± 22 ms |
| Truck 5, its speed | motion, arrival | +150 ms | +154 ± 6 ms | +150 ms | +149 ± 4 ms |
| Bus 3, objects, 2.5 s late | shared objects | 0 ms | −1 ± 6 ms | 0 ms | 0 ± 4 ms |

*Mean values. ± is the uncertainty that TUA reports itself (one standard deviation).* For every sender and period, at least 95 % of the answers lie within two reported standard deviations of the truth.

Three things to see here:

1. **More evidence, better answers.** With objects or motion the uncertainty is 4 to 8 ms, with a bare stamp 15 to 38 ms. TUA says so instead of hiding it.
2. **Late is not the same as wrong.** The messages of the bus are 2.5 s late, but its clock is right, and TUA finds that.
3. **It names the cause.** Two seconds after the jumps, the hub says for station 7: clock 100%. For car 12, with nothing but stamps, it is less sure: clock 77%, network 23%.

This one drive **explains** the method, it does not prove it. The tests with real movement are in documents [01](01_challenges_and_contribution.md) to [08](08_long_delays.md).

## 4. Every step, down to the last function

How to read the charts:

- A box is a function, and the line below its name is **what it returned** in the example.
- An arrow means "calls". Results go back the same way.
- "→ chart" means that the function is opened in another chart.
- Below each chart, a table says what every function does and links to its code.

Colours: receive and decode (grey), hub: chooses the method (purple), own sensors (green), other vehicles (orange), fusion (red), messages and own position (blue).

**Chart 2. All 40 classes**, each with a result from the example if it has one. A plain arrow means "holds". A thick arrow leads from a base class to its subclass.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 16, "rankSpacing": 44, "padding": 8, "wrappingWidth": 400}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart LR
  Frame["<b>Frame</b>"]:::io
  SteadyClock["<b>SteadyClock</b>"]:::io
  Collector["<b>Collector</b>"]:::io
  WebSocket["<b>WebSocket</b>"]:::io
  Mqtt["<b>Mqtt</b>"]:::io
  Kafka["<b>Kafka</b>"]:::io
  Recorder["<b>Recorder</b><br/>32 bytes written, received<br/>30.024 s"]:::io
  Replay["<b>Replay</b>"]:::io
  Fields["<b>Fields</b><br/>car 12: stamp 14.100 s, received<br/>14.124 s"]:::io
  LocalFrame["<b>LocalFrame</b><br/>(40.80, 19.61) m"]:::io
  EgoPoseHistory["<b>EgoPoseHistory</b><br/>4 objects on the map, first at<br/>(158.99, 8.35) m"]:::map
  _SourceClock["<b>_SourceClock</b>"]:::hub
  Hub["<b>Hub</b><br/>camera: offset +117.9 ± 5.6 ms, by<br/>motion"]:::hub
  Message["<b>Message</b>"]:::map
  Source["<b>Source</b>"]:::map
  Aligned["<b>Aligned</b><br/>14.036 s"]:::map
  _Event["<b>_Event</b>"]:::fusion
  DelayedFuser["<b>DelayedFuser</b><br/>inserted at 14.036 s"]:::fusion
  ObjectFuser["<b>ObjectFuser</b><br/>(array[4] [166.2, 11.44, 6.51,<br/>-1.798], array[4, 4] [0.08492,<br/>0.0005374, 0.2162, 0.004838, ...])"]:::fusion
  Alignment["<b>Alignment</b>"]:::own
  AlignmentTracker["<b>AlignmentTracker</b><br/>offset +117.9 ms ± 5.6 ms, jitter<br/>0.2 ms"]:::own
  PairModel["<b>PairModel</b><br/>80 ms"]:::own
  OffsetEstimate["<b>OffsetEstimate</b>"]:::own
  OffsetFilter["<b>OffsetFilter</b><br/>offset +116.8 ms ± 6.7 ms, mass<br/>1.00"]:::own
  SignalBuffer["<b>SignalBuffer</b><br/>703 samples, no copy"]:::own
  StampReport["<b>StampReport</b>"]:::own
  _Hypothesis["<b>_Hypothesis</b>"]:::own
  StampMonitor["<b>StampMonitor</b><br/>1 report, stories open: 1"]:::own
  SlipModel["<b>SlipModel</b>"]:::own
  SlipCorrector["<b>SlipCorrector</b><br/>1 ready, 27.45 m/s"]:::own
  ReferenceSpeed["<b>ReferenceSpeed</b><br/>1 ready, 27.13 m/s"]:::own
  ArrivalMonitor["<b>ArrivalMonitor</b><br/>1 report, best stamp - arrival<br/>-20.1 ms"]:::remote
  StampInterpretation["<b>StampInterpretation</b><br/>stamp 2.52 s old, clock behind:<br/>evidence -12.0"]:::remote
  LateMessageClock["<b>LateMessageClock</b><br/>offset -0.3 ms ± 4.2 ms, smallest<br/>delay 2.49 s"]:::remote
  NetworkPath["<b>NetworkPath</b><br/>it was the clock: 77%"]:::remote
  RemoteClock["<b>RemoteClock</b><br/>offset +5.6 ms ± 14.7 ms (right<br/>77%, ahead 23%)"]:::remote
  EgoObjectTracks["<b>EgoObjectTracks</b><br/>172 own detections held"]:::remote
  SharedObjectEstimate["<b>SharedObjectEstimate</b>"]:::remote
  SharedObjectClock["<b>SharedObjectClock</b><br/>offset -85.8 ms ± 6.7 ms, position<br/>error (0.74, -0.38) m, 4 shared<br/>objects"]:::remote
  Service["<b>Service</b><br/>1 message, answered"]:::io
  Service --> Hub
  Service --> SteadyClock
  Service --> Collector
  Hub --> _SourceClock
  Hub --> EgoPoseHistory
  Hub --> EgoObjectTracks
  Hub --> NetworkPath
  _SourceClock --> AlignmentTracker
  _SourceClock --> RemoteClock
  _SourceClock --> SharedObjectClock
  _SourceClock --> LateMessageClock
  _SourceClock --> StampInterpretation
  AlignmentTracker --> OffsetFilter
  AlignmentTracker --> StampMonitor
  StampMonitor --> _Hypothesis
  OffsetFilter --> SignalBuffer
  OffsetFilter --> PairModel
  RemoteClock --> ArrivalMonitor
  RemoteClock --> AlignmentTracker
  ReferenceSpeed --> SlipCorrector
  SlipCorrector --> SlipModel
  ReferenceSpeed --> SignalBuffer
  ObjectFuser --> DelayedFuser
  DelayedFuser --> _Event
  Collector -. returns .-> Frame
  Fields -. returns .-> Message
  Hub -. returns .-> Aligned
  AlignmentTracker -. returns .-> Alignment
  OffsetFilter -. returns .-> OffsetEstimate
  StampMonitor -. returns .-> StampReport
  SharedObjectClock -. returns .-> SharedObjectEstimate
  Collector == kind ==> Replay
  Collector == kind ==> Mqtt
  Collector == kind ==> WebSocket
  Collector == kind ==> Kafka
  SharedObjectClock == kind ==> LateMessageClock
  OffsetEstimate == kind ==> Alignment
  Hub -->|settings| Source
  Fields -.- LocalFrame
  Recorder -. writes .-> Frame
  classDef io fill:#e9edf2,stroke:#5b6b7d,color:#1b1f24
  classDef hub fill:#ebe5fb,stroke:#6d4bc4,color:#1b1f24
  classDef own fill:#dff3e8,stroke:#1f8a5b,color:#1b1f24
  classDef remote fill:#fdeedc,stroke:#c26a12,color:#1b1f24
  classDef fusion fill:#fde5ea,stroke:#b83250,color:#1b1f24
  classDef map fill:#e4f0fd,stroke:#2a6fb8,color:#1b1f24
  classDef you fill:#ffffff,stroke:#1b1f24,color:#1b1f24
```

<details>
<summary>All classes and what they are for</summary>

| Class | What it is |
|---|---|
| [`Frame`](../tuahub/collectors.py#L25) | One raw message. |
| [`SteadyClock`](../tuahub/collectors.py#L32) | Unix time that never jumps. |
| [`Collector`](../tuahub/collectors.py#L49) | Base class: a thread that hands over raw messages. |
| [`WebSocket`](../tuahub/collectors.py#L87) | Receives from WebSocket addresses. |
| [`Mqtt`](../tuahub/collectors.py#L138) | Receives from an MQTT broker. |
| [`Kafka`](../tuahub/collectors.py#L189) | Receives from Kafka. |
| [`Recorder`](../tuahub/collectors.py#L216) | Writes raw messages to a file. |
| [`Replay`](../tuahub/collectors.py#L231) | Plays a recording again and gives the same answers. |
| [`Fields`](../tuahub/decoders.py#L71) | Decoder for any JSON or MessagePack layout. |
| [`LocalFrame`](../tuahub/decoders.py#L106) | Turns latitude and longitude into metres around a point. |
| [`EgoPoseHistory`](../tuahub/ego_pose.py#L10) | Position and yaw angle of the car over the last seconds. |
| [`_SourceClock`](../tuahub/hub.py#L23) | Record of one device clock: its filter, time scale and last offset. |
| [`Hub`](../tuahub/hub.py#L39) | Knows all senders. |
| [`Message`](../tuahub/messages.py#L13) | One decoded message. |
| [`Source`](../tuahub/messages.py#L36) | What is known about a sender before its first message. |
| [`Aligned`](../tuahub/messages.py#L66) | The answer: the message on the clock of the car. |
| [`_Event`](../tuahub/object_fusion.py#L22) | One measurement in the memory of the fuser, with the state after it. |
| [`DelayedFuser`](../tuahub/object_fusion.py#L34) | Tracks one object. |
| [`ObjectFuser`](../tuahub/object_fusion.py#L128) | A `DelayedFuser` for senders that come and go. |
| [`Alignment`](../tuahub/onboard/alignment_tracker.py#L19) | Answer for one message. |
| [`AlignmentTracker`](../tuahub/onboard/alignment_tracker.py#L33) | Runs two `OffsetFilter`s side by side. |
| [`PairModel`](../tuahub/onboard/offset_filter.py#L29) | Noise settings of one sensor pair, for example camera against gyro. |
| [`OffsetEstimate`](../tuahub/onboard/offset_filter.py#L49) | Answer of the filter for one sample. |
| [`OffsetFilter`](../tuahub/onboard/offset_filter.py#L58) | Probability of every offset between −0.5 and +0.5 s, in cells of 40 ms, for three noise levels. |
| [`SignalBuffer`](../tuahub/onboard/signal_buffer.py#L9) | The last seconds of one signal, with its running integral. |
| [`StampReport`](../tuahub/onboard/stamp_monitor.py#L49) | Verdict on one message, normally given four messages later. |
| [`_Hypothesis`](../tuahub/onboard/stamp_monitor.py#L62) | One consistent story about the last messages, with its weight. |
| [`StampMonitor`](../tuahub/onboard/stamp_monitor.py#L78) | Keeps several stories open: regular, one bad stamp, clock step, new phase, slower transport. |
| [`SlipModel`](../tuahub/onboard/wheel_slip.py#L35) | One number per vehicle, κ, and how to use it. |
| [`SlipCorrector`](../tuahub/onboard/wheel_slip.py#L45) | The same correction, live. |
| [`ReferenceSpeed`](../tuahub/onboard/wheel_slip.py#L70) | A better reference speed: slow part from the corrected wheels, fast part from the accelerometer. |
| [`ArrivalMonitor`](../tuahub/remote/arrival_monitor.py#L76) | Learns how `d` is usually distributed and weighs every possible change against "nothing happened". |
| [`StampInterpretation`](../tuahub/remote/late_messages.py#L22) | Looks where the moving objects were at both possible times. |
| [`LateMessageClock`](../tuahub/remote/late_messages.py#L84) | For senders whose messages may be seconds late. |
| [`NetworkPath`](../tuahub/remote/network_path.py#L11) | All senders on one network path. |
| [`RemoteClock`](../tuahub/remote/remote_clock.py#L42) | Compares four explanations for every message: the clock is right, it is wrong or ahead, it went back, or the delay is unusual. |
| [`EgoObjectTracks`](../tuahub/remote/shared_objects.py#L29) | What the own sensors know about each object in the last seconds. |
| [`SharedObjectEstimate`](../tuahub/remote/shared_objects.py#L65) | Answer for one message. |
| [`SharedObjectClock`](../tuahub/remote/shared_objects.py#L78) | One filter for the clock error, the smallest delay and the position error of a sender. |
| [`Service`](../tuahub/service.py#L17) | Runs the hub in its own thread, feeds it from any number of collectors, and hands every answer to your function. |

</details>

### Chart 3. Bytes come in, answers go out

`Service` runs the hub in a thread of its own. Collectors put raw messages into its queue, and every answer goes to your function. Here the messages come from a recording. **The time of receipt is part of the raw message**: it is noted before anything is decoded, because it is a measurement.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 16, "rankSpacing": 44, "padding": 8, "wrappingWidth": 400}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart LR
  you(["your program"]):::you
  f0["<b>Recorder.__init__()</b><br/>new Recorder"]:::io
  f1["<b>Recorder.write()</b><br/>32 bytes written, received<br/>30.024 s"]:::io
  f2["<b>Recorder.close()</b><br/>file closed"]:::io
  f3["<b>Replay.__init__()</b><br/>new Replay"]:::io
  f4["<b>Replay._run()</b><br/>whole recording handed on"]:::io
  f5["<b>Collector.__init__()</b><br/>new Collector"]:::io
  f6["<b>Collector.start()</b><br/>receiving thread started"]:::io
  f7["<b>Collector._guard()</b><br/>thread has ended, no error"]:::io
  f8["<b>Collector.stop()</b><br/>thread told to end"]:::io
  f9["<b>Collector.join()</b><br/>waited until the thread ended"]:::io
  f10["<b>SteadyClock.__init__()</b><br/>zero point read once"]:::io
  f11["<b>Service.__init__()</b><br/>new Service"]:::io
  f12["<b>Service.start()</b><br/>hub thread and collectors started"]:::io
  f13["<b>Service._guard()</b><br/>queue is empty, thread has ended"]:::io
  f14["<b>Service._put()</b><br/>6138 waiting, 0 lost"]:::io
  f15["<b>Service._one()</b><br/>1 message, answered"]:::io
  f16["<b>Service.join()</b><br/>recording played to its end"]:::io
  f17["<b>Service.close()</b><br/>everything answered, threads ended"]:::io
  you --> f0
  you --> f1
  you --> f2
  you --> f3
  you --> f11
  you --> f12
  you --> f16
  f3 --> f5
  f4 --> f14
  f6 -. thread .-> f7
  f7 --> f4
  f8 --> f9
  f11 --> f10
  f12 --> f6
  f12 -. thread .-> f13
  f13 --> f15
  f15 --> f1
  f16 --> f9
  f16 --> f17
  f17 --> f2
  f17 --> f8
  classDef io fill:#e9edf2,stroke:#5b6b7d,color:#1b1f24
  classDef hub fill:#ebe5fb,stroke:#6d4bc4,color:#1b1f24
  classDef own fill:#dff3e8,stroke:#1f8a5b,color:#1b1f24
  classDef remote fill:#fdeedc,stroke:#c26a12,color:#1b1f24
  classDef fusion fill:#fde5ea,stroke:#b83250,color:#1b1f24
  classDef map fill:#e4f0fd,stroke:#2a6fb8,color:#1b1f24
  classDef you fill:#ffffff,stroke:#1b1f24,color:#1b1f24
```

<details>
<summary>The 18 functions of this chart</summary>

| Function | What it does | Result in the example |
|---|---|---|
| [`Recorder.__init__`](../tuahub/collectors.py#L219) | Opens a new file. Never overwrites one. | new Recorder |
| [`Recorder.write`](../tuahub/collectors.py#L222) | Adds a message. | 32 bytes written, received 30.024 s |
| [`Recorder.close`](../tuahub/collectors.py#L227) | Closes the file. | file closed |
| [`Replay.__init__`](../tuahub/collectors.py#L236) | Takes the file and the speed. | new Replay |
| [`Replay._run`](../tuahub/collectors.py#L240) | Hands over all messages in the old order. | whole recording handed on |
| [`Collector.__init__`](../tuahub/collectors.py#L54) | Takes one decoder per stream. | new Collector |
| [`Collector.start`](../tuahub/collectors.py#L62) | Starts the thread. | receiving thread started |
| [`Collector._guard`](../tuahub/collectors.py#L76) | Notes an error, so that the service can report it. | thread has ended, no error |
| [`Collector.stop`](../tuahub/collectors.py#L68) | Stops it. | thread told to end |
| [`Collector.join`](../tuahub/collectors.py#L72) | Waits until it has ended. | waited until the thread ended |
| [`SteadyClock.__init__`](../tuahub/collectors.py#L39) | Reads the time once. | zero point read once |
| [`Service.__init__`](../tuahub/service.py#L30) | Takes the hub, the collectors and the function for the answers. | new Service |
| [`Service.start`](../tuahub/service.py#L37) | Starts all threads. | hub thread and collectors started |
| [`Service._guard`](../tuahub/service.py#L92) | Loop of the hub thread. | queue is empty, thread has ended |
| [`Service._put`](../tuahub/service.py#L82) | Puts a message in the queue. If it is full, the oldest is dropped and counted. | 6138 waiting, 0 lost |
| [`Service._one`](../tuahub/service.py#L109) | Decodes, checks, records and corrects one message. | 1 message, answered |
| [`Service.join`](../tuahub/service.py#L43) | Waits until all recordings are played. | recording played to its end |
| [`Service.close`](../tuahub/service.py#L50) | Stops everything and reports the first error. | everything answered, threads ended |

</details>

### Chart 4. One decoder per kind of message

Each stream has one decoder. They all return the same `Message`: who sent it, its stamp, the time of receipt, and a value or a list of objects. `validate` refuses numbers that cannot be right.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 16, "rankSpacing": 44, "padding": 8, "wrappingWidth": 400}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart LR
  you(["your program"]):::you
  f0["<b>cpm_json.decode()</b><br/>station 7: stamp 13.950 s,<br/>received 14.083 s, 5 objects"]:::io
  f1["<b>find_value()</b><br/>#123;latitude: 487666763, longitude:<br/>114263550#125;"]:::io
  f2["<b>_place()</b><br/>48.76668°, 11.42635°, integers of<br/>the standard: True"]:::io
  f3["<b>LocalFrame.__call__()</b><br/>(40.80, 19.61) m"]:::io
  f4["<b>_station()</b><br/>station 7"]:::io
  f5["<b>validate()</b><br/>station 7: stamp 13.950 s,<br/>received 14.083 s, 5 objects"]:::io
  f6["<b>Fields.__call__()</b><br/>car 12: stamp 14.100 s, received<br/>14.124 s"]:::io
  f7["<b>read_path()</b><br/>12"]:::io
  f8["<b>unpack()</b><br/>gyro: stamp 14.000 s, received<br/>14.000 s, value -0.2861"]:::io
  f9["<b>Fields.__init__()</b><br/>new Fields"]:::io
  f10["<b>LocalFrame.__init__()</b><br/>new LocalFrame"]:::io
  f11["<b>cpm_json()</b><br/>decoder for V2X objects"]:::io
  f12["<b>cam_json()</b><br/>decoder for V2X vehicles"]:::io
  f13["<b>cam_json.decode()</b><br/>station 21: stamp 8 ms before<br/>receipt, value 12.5, 1 objects"]:::io
  f14["<b>unwrap_cam_time()</b><br/>full unix time from the last 65 s"]:::io
  f15["<b>pack()</b><br/>62 bytes"]:::io
  you --> f9
  you --> f10
  you --> f11
  you --> f12
  f0 --> f1
  f0 --> f2
  f0 --> f3
  f0 --> f4
  f4 --> f1
  f6 --> f7
  f13 --> f1
  f13 --> f2
  f13 --> f3
  f13 --> f4
  f13 --> f14
  classDef io fill:#e9edf2,stroke:#5b6b7d,color:#1b1f24
  classDef hub fill:#ebe5fb,stroke:#6d4bc4,color:#1b1f24
  classDef own fill:#dff3e8,stroke:#1f8a5b,color:#1b1f24
  classDef remote fill:#fdeedc,stroke:#c26a12,color:#1b1f24
  classDef fusion fill:#fde5ea,stroke:#b83250,color:#1b1f24
  classDef map fill:#e4f0fd,stroke:#2a6fb8,color:#1b1f24
  classDef you fill:#ffffff,stroke:#1b1f24,color:#1b1f24
```

<details>
<summary>The 16 functions of this chart</summary>

| Function | What it does | Result in the example |
|---|---|---|
| [`cpm_json.decode`](../tuahub/decoders.py#L163) | Reads one V2X object message (CPM). | station 7: stamp 13.950 s, received 14.083 s, 5 objects |
| [`find_value`](../tuahub/decoders.py#L56) | Finds a field, however deep it is wrapped. | {latitude: 487666763, longitude: 114263550} |
| [`_place`](../tuahub/decoders.py#L119) | Reads latitude and longitude, in both common notations. | 48.76668°, 11.42635°, integers of the standard: True |
| [`LocalFrame.__call__`](../tuahub/decoders.py#L115) | Metres east and north. | (40.80, 19.61) m |
| [`_station`](../tuahub/decoders.py#L130) | Name of the sending station. | station 7 |
| [`validate`](../tuahub/decoders.py#L206) | Refuses messages with values that would spoil a filter. | station 7: stamp 13.950 s, received 14.083 s, 5 objects |
| [`Fields.__call__`](../tuahub/decoders.py#L87) | Reads one message. | car 12: stamp 14.100 s, received 14.124 s |
| [`read_path`](../tuahub/decoders.py#L49) | Follows a path such as "header.stamp". | 12 |
| [`unpack`](../tuahub/decoders.py#L198) | Reads what `pack` has written. | gyro: stamp 14.000 s, received 14.000 s, value -0.2861 |
| [`Fields.__init__`](../tuahub/decoders.py#L80) | Takes the paths for stamp, value, objects and so on. | new Fields |
| [`LocalFrame.__init__`](../tuahub/decoders.py#L109) | Sets the point. | new LocalFrame |
| [`cpm_json`](../tuahub/decoders.py#L156) | Makes a decoder for messages with detected objects (CPM). | decoder for V2X objects |
| [`cam_json`](../tuahub/decoders.py#L135) | Makes a decoder for awareness messages of other vehicles (CAM). | decoder for V2X vehicles |
| [`cam_json.decode`](../tuahub/decoders.py#L141) | Reads one V2X vehicle message (CAM). | station 21: stamp 8 ms before receipt, value 12.5, 1 objects |
| [`unwrap_cam_time`](../tuahub/decoders.py#L43) | Full time of a CAM, which only holds the last 65.5 s. | full unix time from the last 65 s |
| [`pack`](../tuahub/decoders.py#L188) | Writes a message in the format of this package. | 62 bytes |

</details>

### Chart 5. The hub chooses the method

The **content** of a message decides which evidence it carries: a speed or turn rate goes to `_by_motion`, objects go to `_by_objects`, and a bare stamp goes to `_by_arrival`. The **source** decides how far that is trusted. The three branches continue in charts 7, 10 and 11.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 16, "rankSpacing": 44, "padding": 8, "wrappingWidth": 400}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart LR
  you(["your program"]):::you
  f0["<b>Hub.push()</b><br/>station 7: offset -85.8 ± 6.7 ms,<br/>by objects"]:::hub
  f1["<b>Hub.spec()</b><br/>kind remote, delay 50 ms"]:::hub
  f2["<b>Hub._clock()</b><br/>clock of 'station 7', filter<br/>SharedObjectClock"]:::hub
  f3["<b>Hub._to_time_scale()</b><br/>13.950 s, time scale shift 0 s"]:::hub
  f4["<b>Hub._by_objects()</b><br/>station 7: offset -85.8 ± 6.7 ms,<br/>by objects<br/><i>→ chart 10</i>"]:::hub
  f5["<b>Hub._by_motion()</b><br/>camera/objects: offset<br/>+117.8 ± 5.6 ms, by motion<br/><i>→ chart 7</i>"]:::hub
  f6["<b>Hub._by_arrival()</b><br/>car 12: offset +5.6 ± 14.7 ms, by<br/>arrival"]:::hub
  f7["<b>Hub.__init__()</b><br/>new Hub"]:::hub
  f8["<b>Source.__post_init__()</b><br/>settings make sense"]:::map
  f9["<b>_SourceClock.__init__()</b><br/>new _SourceClock"]:::hub
  f10["<b>Hub._start()</b><br/>new RemoteClock"]:::hub
  f11["<b>Hub._reference()</b><br/>compared with 'gyro'"]:::hub
  f12["<b>Hub._remove_inactive()</b><br/>6 clocks kept"]:::hub
  f13["<b>warm_up()</b><br/>compiled parts are loaded"]:::hub
  you --> f7
  you --> f8
  you --> f12
  you --> f13
  f0 --> f1
  f0 --> f2
  f0 --> f3
  f0 --> f4
  f0 --> f5
  f0 --> f6
  f0 --> f12
  f2 --> f9
  f2 --> f10
  f6 --> f10
  f7 --> f2
  f10 --> f11
  f13 --> f0
  f13 --> f7
  f13 --> f8
  classDef io fill:#e9edf2,stroke:#5b6b7d,color:#1b1f24
  classDef hub fill:#ebe5fb,stroke:#6d4bc4,color:#1b1f24
  classDef own fill:#dff3e8,stroke:#1f8a5b,color:#1b1f24
  classDef remote fill:#fdeedc,stroke:#c26a12,color:#1b1f24
  classDef fusion fill:#fde5ea,stroke:#b83250,color:#1b1f24
  classDef map fill:#e4f0fd,stroke:#2a6fb8,color:#1b1f24
  classDef you fill:#ffffff,stroke:#1b1f24,color:#1b1f24
```

<details>
<summary>The 12 functions of this chart</summary>

| Function | What it does | Result in the example |
|---|---|---|
| [`Hub.push`](../tuahub/hub.py#L77) | One message in, the corrected message out. | station 7: offset -85.8 ± 6.7 ms, by objects |
| [`Hub.spec`](../tuahub/hub.py#L161) | Settings of a source. Names may be patterns such as "bus *". | kind remote, delay 50 ms |
| [`Hub._clock`](../tuahub/hub.py#L182) | The clock record of a sender. Made at its first message. | clock of 'station 7', filter SharedObjectClock |
| [`Hub._to_time_scale`](../tuahub/hub.py#L213) | Finds out if a device counts on another time scale, for example from its start. | 13.950 s, time scale shift 0 s |
| [`Hub._by_arrival`](../tuahub/hub.py#L149) | Only a stamp, or motion of a remote sender: asks `RemoteClock` and, if there is one, the `NetworkPath`. | car 12: offset +5.6 ± 14.7 ms, by arrival |
| [`Hub.__init__`](../tuahub/hub.py#L63) | Takes the known sources by name. Everybody else counts as a remote sender. | new Hub |
| [`Source.__post_init__`](../tuahub/messages.py#L58) | Refuses settings that make no sense. | settings make sense |
| [`_SourceClock.__init__`](../tuahub/hub.py#L26) | Starts without a filter. | new _SourceClock |
| [`Hub._start`](../tuahub/hub.py#L192) | Creates the filter that fits the sender. | new RemoteClock |
| [`Hub._reference`](../tuahub/hub.py#L204) | Which stream is the reference of this sender? | compared with 'gyro' |
| [`Hub._remove_inactive`](../tuahub/hub.py#L278) | Removes senders that have been silent for long. | 6 clocks kept |
| [`warm_up`](../tuahub/hub.py#L290) | Loads the compiled parts before the first real message. | compiled parts are loaded |

</details>

### Chart 6. Own position and own objects: the witnesses

Everything the own sensors see goes on one map. These objects later decide whether another vehicle's clock is right. Own sensors are checked **first**; otherwise their error would be blamed on everybody else.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 16, "rankSpacing": 44, "padding": 8, "wrappingWidth": 400}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart LR
  f0["<b>EgoPoseHistory.push()</b><br/>449 poses held"]:::map
  f1["<b>Hub._to_world()</b><br/>4 objects, first at (158.99,<br/>8.35) m"]:::hub
  f2["<b>EgoPoseHistory.world()</b><br/>4 objects on the map, first at<br/>(158.99, 8.35) m"]:::map
  f3["<b>EgoPoseHistory.at()</b><br/>at (105.97, 35.13) m, yaw 0.22 rad"]:::map
  f4["<b>Hub._store_objects()</b><br/>4 own objects are witnesses now"]:::hub
  f5["<b>EgoObjectTracks.push()</b><br/>172 own detections held"]:::remote
  f6["<b>EgoPoseHistory.__init__()</b><br/>new EgoPoseHistory"]:::map
  f7["<b>EgoObjectTracks.__init__()</b><br/>new EgoObjectTracks"]:::remote
  f1 --> f2
  f2 --> f3
  f4 --> f5
  classDef io fill:#e9edf2,stroke:#5b6b7d,color:#1b1f24
  classDef hub fill:#ebe5fb,stroke:#6d4bc4,color:#1b1f24
  classDef own fill:#dff3e8,stroke:#1f8a5b,color:#1b1f24
  classDef remote fill:#fdeedc,stroke:#c26a12,color:#1b1f24
  classDef fusion fill:#fde5ea,stroke:#b83250,color:#1b1f24
  classDef map fill:#e4f0fd,stroke:#2a6fb8,color:#1b1f24
  classDef you fill:#ffffff,stroke:#1b1f24,color:#1b1f24
```

<details>
<summary>The 8 functions of this chart</summary>

| Function | What it does | Result in the example |
|---|---|---|
| [`EgoPoseHistory.push`](../tuahub/ego_pose.py#L18) | Adds a pose. | 449 poses held |
| [`Hub._to_world`](../tuahub/hub.py#L251) | Objects in world coordinates. | 4 objects, first at (158.99, 8.35) m |
| [`EgoPoseHistory.world`](../tuahub/ego_pose.py#L38) | Turns objects seen from the car into world coordinates. | 4 objects on the map, first at (158.99, 8.35) m |
| [`EgoPoseHistory.at`](../tuahub/ego_pose.py#L29) | Position, yaw angle and their rates at a given time. | at (105.97, 35.13) m, yaw 0.22 rad |
| [`Hub._store_objects`](../tuahub/hub.py#L260) | Stores objects of own sensors as witnesses, once their time is known well. | 4 own objects are witnesses now |
| [`EgoObjectTracks.push`](../tuahub/remote/shared_objects.py#L41) | Adds a scan at the right place in time. Scans may come late. | 172 own detections held |
| [`EgoPoseHistory.__init__`](../tuahub/ego_pose.py#L13) | Sets how long poses are kept, and how far from a pose a time may lie. | new EgoPoseHistory |
| [`EgoObjectTracks.__init__`](../tuahub/remote/shared_objects.py#L36) | Sets the noise of the own detections and the time spans for position and speed. | new EgoObjectTracks |

</details>

### Chart 7. Own camera, a normal message

Two kinds of evidence. The **rhythm** of the stamps (`StampMonitor`) says whether the clock jumped since the last message. The **motion** (`AlignmentTracker`) says how far it is off in total. `now()` joins both. The camera clock is 120 ms ahead, the answer is +119 ± 6 ms.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 16, "rankSpacing": 44, "padding": 8, "wrappingWidth": 400}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart LR
  you(["your program"]):::you
  f0["<b>Hub._by_motion()</b><br/>camera: offset +117.9 ± 5.6 ms, by<br/>motion"]:::hub
  f1["<b>AlignmentTracker.push_remote()</b><br/>new estimates: 0, waiting for a<br/>report: 4"]:::own
  f2["<b>StampMonitor.push()</b><br/>1 report, stories open: 1"]:::own
  f3["<b>StampMonitor._plain()</b><br/>fits the rhythm"]:::own
  f4["<b>StampMonitor._extend()</b><br/>grid at 14.120 s, period 80.0 ms"]:::own
  f5["<b>StampMonitor._adapt()</b><br/>jitter 0.20 ms learned"]:::own
  f6["<b>StampMonitor._release()</b><br/>time 13.800 s, steps none"]:::own
  f7["<b>StampMonitor.regular()</b><br/>True"]:::own
  f8["<b>StampMonitor.ready()</b><br/>True"]:::own
  f9["<b>StampMonitor.jitter_std()</b><br/>0.20 ms"]:::own
  f10["<b>StampMonitor.period_s()</b><br/>80.0 ms"]:::own
  f11["<b>AlignmentTracker._correct()</b><br/>time 13.800 s, open steps 0,<br/>accepted +0.0 ms"]:::own
  f12["<b>OffsetFilter.push_remote()</b><br/>blocks waiting for the reference:<br/>3<br/><i>→ chart 8</i>"]:::own
  f13["<b>AlignmentTracker._pair()</b><br/>steady filter believed, log<br/>R = 4.7"]:::own
  f14["<b>AlignmentTracker.now()</b><br/>offset +117.9 ms ± 5.6 ms, jitter<br/>0.2 ms"]:::own
  f15["<b>StampMonitor.newest()</b><br/>14.120 s on the old grid, doubt<br/>0.0 ms"]:::own
  f16["<b>StampMonitor.wander_std()</b><br/>0.0 ms"]:::own
  f17["<b>StampMonitor.open_step_prob()</b><br/>0%"]:::own
  f18["<b>AlignmentTracker._base()</b><br/>accepted steps +0.0 ms"]:::own
  f19["<b>AlignmentTracker._with_delay()</b><br/>+117.9 ms ± 5.6 ms"]:::own
  f20["<b>StampMonitor.delay()</b><br/>arrival minus stamp -70.4 ms"]:::own
  f21["<b>blend()</b><br/>+117.9 ms ± 5.6 ms"]:::own
  f22["<b>Hub.spec()</b><br/>kind own, delay 50 ms"]:::hub
  f23["<b>Hub._to_world()</b><br/>no objects<br/><i>→ chart 6</i>"]:::hub
  f24["<b>AlignmentTracker.__init__()</b><br/>new AlignmentTracker"]:::own
  f25["<b>StampMonitor.__init__()</b><br/>new StampMonitor"]:::own
  f26["<b>StampMonitor._learn()</b><br/>2 messages seen, no rhythm yet"]:::own
  f27["<b>StampMonitor._explain()</b><br/>period 50 ms explains 100%"]:::own
  you --> f24
  you --> f25
  f0 --> f1
  f0 --> f14
  f0 --> f22
  f0 --> f23
  f1 --> f2
  f1 --> f11
  f1 --> f12
  f1 --> f13
  f2 --> f3
  f2 --> f6
  f2 --> f7
  f2 --> f26
  f3 --> f4
  f3 --> f5
  f7 --> f8
  f7 --> f9
  f7 --> f10
  f14 --> f8
  f14 --> f15
  f14 --> f16
  f14 --> f17
  f14 --> f18
  f14 --> f19
  f19 --> f20
  f19 --> f21
  f26 --> f6
  f26 --> f27
  classDef io fill:#e9edf2,stroke:#5b6b7d,color:#1b1f24
  classDef hub fill:#ebe5fb,stroke:#6d4bc4,color:#1b1f24
  classDef own fill:#dff3e8,stroke:#1f8a5b,color:#1b1f24
  classDef remote fill:#fdeedc,stroke:#c26a12,color:#1b1f24
  classDef fusion fill:#fde5ea,stroke:#b83250,color:#1b1f24
  classDef map fill:#e4f0fd,stroke:#2a6fb8,color:#1b1f24
  classDef you fill:#ffffff,stroke:#1b1f24,color:#1b1f24
```

<details>
<summary>The 25 functions of this chart</summary>

| Function | What it does | Result in the example |
|---|---|---|
| [`Hub._by_motion`](../tuahub/hub.py#L105) | Own sensor with a motion signal: asks `AlignmentTracker`. | camera: offset +117.9 ± 5.6 ms, by motion |
| [`AlignmentTracker.push_remote`](../tuahub/onboard/alignment_tracker.py#L90) | Adds a message: stamp and value, and if known the arrival time and a trigger counter. | new estimates: 0, waiting for a report: 4 |
| [`StampMonitor.push`](../tuahub/onboard/stamp_monitor.py#L168) | Adds a message and returns the verdicts that are final. | 1 report, stories open: 1 |
| [`StampMonitor._plain`](../tuahub/onboard/stamp_monitor.py#L294) | Shortcut if there is one story and the message fits it. | fits the rhythm |
| [`StampMonitor._extend`](../tuahub/onboard/stamp_monitor.py#L384) | One story after one more message. | grid at 14.120 s, period 80.0 ms |
| [`StampMonitor._adapt`](../tuahub/onboard/stamp_monitor.py#L404) | Learns noise, loss rate and phase changes from the best story. | jitter 0.20 ms learned |
| [`StampMonitor._release`](../tuahub/onboard/stamp_monitor.py#L424) | Final verdict on the oldest waiting message. | time 13.800 s, steps none |
| [`StampMonitor.regular`](../tuahub/onboard/stamp_monitor.py#L132) | False if there is no usable rhythm. Stamps then pass unchanged. | True |
| [`StampMonitor.ready`](../tuahub/onboard/stamp_monitor.py#L114) | True once the rhythm is known. | True |
| [`StampMonitor.jitter_std`](../tuahub/onboard/stamp_monitor.py#L122) | How much the stamps scatter around the rhythm. | 0.20 ms |
| [`StampMonitor.period_s`](../tuahub/onboard/stamp_monitor.py#L118) | Learned time between two messages. | 80.0 ms |
| [`AlignmentTracker._correct`](../tuahub/onboard/alignment_tracker.py#L153) | Takes off the clock steps believed so far and lists the open alternatives. | time 13.800 s, open steps 0, accepted +0.0 ms |
| [`AlignmentTracker._pair`](../tuahub/onboard/alignment_tracker.py#L173) | Compares both filters, raises the alarm and blends their answers. Rule: `R ← (1 + R) · L^0.25`. | steady filter believed, log R = 4.7 |
| [`AlignmentTracker.now`](../tuahub/onboard/alignment_tracker.py#L115) | What is known about the newest message right now: offset, shared error, own error. Call it just before fusing. | offset +117.9 ms ± 5.6 ms, jitter 0.2 ms |
| [`StampMonitor.newest`](../tuahub/onboard/stamp_monitor.py#L141) | Time of the newest message, the doubt about it, and its jitter. | 14.120 s on the old grid, doubt 0.0 ms |
| [`StampMonitor.wander_std`](../tuahub/onboard/stamp_monitor.py#L127) | Slow changes of the delay that stay in the result if the stamp is the arrival time. | 0.0 ms |
| [`StampMonitor.open_step_prob`](../tuahub/onboard/stamp_monitor.py#L137) | Probability of a clock step among the messages not reported yet. | 0% |
| [`AlignmentTracker._base`](../tuahub/onboard/alignment_tracker.py#L166) | Sum of the accepted steps at a given time. | accepted steps +0.0 ms |
| [`AlignmentTracker._with_delay`](../tuahub/onboard/alignment_tracker.py#L141) | Uses the usual transport delay as one more witness, unless it contradicts the motion. | +117.9 ms ± 5.6 ms |
| [`StampMonitor.delay`](../tuahub/onboard/stamp_monitor.py#L153) | Usual transport delay minus clock offset, with its std. | arrival minus stamp -70.4 ms |
| [`blend`](../tuahub/onboard/_kernels.py#L266) | Mean and std of a mixture of two answers. | +117.9 ms ± 5.6 ms |
| [`AlignmentTracker.__init__`](../tuahub/onboard/alignment_tracker.py#L63) | Builds both filters with one shared memory. Takes the pair model and, if wanted, a `StampMonitor` and the usual delay. | new AlignmentTracker |
| [`StampMonitor.__init__`](../tuahub/onboard/stamp_monitor.py#L95) | Sets how often steps, bad stamps and losses are expected, and how long to wait for a verdict. | new StampMonitor |
| [`StampMonitor._learn`](../tuahub/onboard/stamp_monitor.py#L205) | Finds the period from the first messages. | 2 messages seen, no rhythm yet |
| [`StampMonitor._explain`](../tuahub/onboard/stamp_monitor.py#L252) | How well do the intervals fit as multiples of a period? | period 50 ms explains 100% |

</details>

### Chart 8. The clock filter: how far is the clock off?

`OffsetFilter` keeps a probability for every possible clock error, in cells of 40 ms. A gyro message completes a block of camera samples, and `bayes_step` asks in every cell: if the clock were off by this much, would the camera's turn rate fit the gyro's? There is no window and no correlation.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 16, "rankSpacing": 44, "padding": 8, "wrappingWidth": 400}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart LR
  you(["your program"]):::you
  f0["<b>AlignmentTracker.push_reference()</b><br/>new estimates: 1"]:::own
  f1["<b>AlignmentTracker.reference()</b><br/>702 samples held"]:::own
  f2["<b>SignalBuffer.push()</b><br/>kept: True"]:::own
  f3["<b>SignalBuffer.newest()</b><br/>14.020 s"]:::own
  f4["<b>OffsetFilter._drain()</b><br/>blocks worked off: 1, waiting: 2"]:::own
  f5["<b>PairModel.width_s()</b><br/>80 ms"]:::own
  f6["<b>SignalBuffer.oldest()</b><br/>0.000 s"]:::own
  f7["<b>OffsetFilter.update()</b><br/>offset +116.8 ms ± 6.7 ms, mass<br/>1.00"]:::own
  f8["<b>SignalBuffer.view()</b><br/>703 samples, no copy"]:::own
  f9["<b>truncate_below()</b><br/>offsets below +65.8 ms are ruled<br/>out"]:::own
  f10["<b>bayes_step()</b><br/>log likelihood 4.30, outlier 0.5%"]:::own
  f11["<b>box()</b><br/>mean -0.275, slope -0.119"]:::own
  f12["<b>_lookup()</b><br/>value -0.270, integral 0.313"]:::own
  f13["<b>OffsetFilter.estimate()</b><br/>offset +116.8 ms ± 6.7 ms, mass<br/>1.00"]:::own
  f14["<b>summarise()</b><br/>+116.8 ms ± 6.7 ms, mass 1.00"]:::own
  f15["<b>reopen_cells()</b><br/>0.13% of the weight may be<br/>anywhere"]:::own
  f16["<b>AlignmentTracker._pair()</b><br/>steady filter believed, log<br/>R = 4.7, offset +116.8 ms ± 6.7 ms"]:::own
  f17["<b>blend()</b><br/>+116.8 ms ± 6.7 ms"]:::own
  f18["<b>AlignmentTracker._base()</b><br/>accepted steps +0.0 ms"]:::own
  f19["<b>OffsetFilter.push_remote()</b><br/>blocks waiting for the reference:<br/>3"]:::own
  f20["<b>OffsetFilter.__init__()</b><br/>new OffsetFilter"]:::own
  f21["<b>OffsetFilter.reset()</b><br/>78 cells, all equally likely"]:::own
  f22["<b>OffsetFilter._lock()</b><br/>gain and bias start from this<br/>sample"]:::own
  f23["<b>init_cells()</b><br/>78 cells set"]:::own
  f24["<b>shift_cells()</b><br/>steps of -80.0 ms with p = 8.2e-05"]:::own
  f25["<b>SignalBuffer.__init__()</b><br/>new SignalBuffer"]:::own
  you --> f20
  f0 --> f1
  f0 --> f2
  f0 --> f4
  f0 --> f16
  f2 --> f3
  f4 --> f3
  f4 --> f5
  f4 --> f6
  f4 --> f7
  f7 --> f5
  f7 --> f8
  f7 --> f9
  f7 --> f10
  f7 --> f13
  f7 --> f22
  f7 --> f24
  f10 --> f11
  f10 --> f15
  f11 --> f12
  f13 --> f14
  f16 --> f17
  f16 --> f18
  f19 --> f4
  f20 --> f21
  f20 --> f25
  f22 --> f5
  f22 --> f23
  f23 --> f11
  classDef io fill:#e9edf2,stroke:#5b6b7d,color:#1b1f24
  classDef hub fill:#ebe5fb,stroke:#6d4bc4,color:#1b1f24
  classDef own fill:#dff3e8,stroke:#1f8a5b,color:#1b1f24
  classDef remote fill:#fdeedc,stroke:#c26a12,color:#1b1f24
  classDef fusion fill:#fde5ea,stroke:#b83250,color:#1b1f24
  classDef map fill:#e4f0fd,stroke:#2a6fb8,color:#1b1f24
  classDef you fill:#ffffff,stroke:#1b1f24,color:#1b1f24
```

<details>
<summary>The 26 functions of this chart</summary>

| Function | What it does | Result in the example |
|---|---|---|
| [`AlignmentTracker.push_reference`](../tuahub/onboard/alignment_tracker.py#L86) | Adds a sample of the car's own motion. | new estimates: 1 |
| [`AlignmentTracker.reference`](../tuahub/onboard/alignment_tracker.py#L82) | The shared memory with the car's own motion. | 702 samples held |
| [`SignalBuffer.push`](../tuahub/onboard/signal_buffer.py#L40) | Adds one sample. Values that are not finite, repeated or out of order are dropped and counted. | kept: True |
| [`SignalBuffer.newest`](../tuahub/onboard/signal_buffer.py#L33) | Time of the newest sample. | 14.020 s |
| [`OffsetFilter._drain`](../tuahub/onboard/offset_filter.py#L129) | Works off waiting samples as soon as the car's own motion reaches far enough. | blocks worked off: 1, waiting: 2 |
| [`PairModel.width_s`](../tuahub/onboard/offset_filter.py#L43) | Time that one averaged sample covers: `support_s + block_s`. | 80 ms |
| [`SignalBuffer.oldest`](../tuahub/onboard/signal_buffer.py#L37) | Time of the oldest sample. | 0.000 s |
| [`OffsetFilter.update`](../tuahub/onboard/offset_filter.py#L139) | One step of the filter: move by possible clock steps, cut off impossible offsets, then weigh all cells with the new sample. | offset +116.8 ms ± 6.7 ms, mass 1.00 |
| [`SignalBuffer.view`](../tuahub/onboard/signal_buffer.py#L70) | Gives time, value and running integral of everything held, without copying. | 703 samples, no copy |
| [`truncate_below`](../tuahub/onboard/_kernels.py#L146) | Removes offsets that are impossible, because nothing arrives before it was measured. | offsets below +65.8 ms are ruled out |
| [`bayes_step`](../tuahub/onboard/_kernels.py#L162) | Weighs every offset with one new sample. Outliers count little. | log likelihood 4.30, outlier 0.5% |
| [`box`](../tuahub/onboard/_kernels.py#L46) | Mean of a signal over a time span, and its slope. The slope is what makes a delay visible. | mean -0.275, slope -0.119 |
| [`_lookup`](../tuahub/onboard/_kernels.py#L26) | Value and running integral of a signal at one moment. | value -0.270, integral 0.313 |
| [`OffsetFilter.estimate`](../tuahub/onboard/offset_filter.py#L177) | Mean, std and mass over all cells. | offset +116.8 ms ± 6.7 ms, mass 1.00 |
| [`summarise`](../tuahub/onboard/_kernels.py#L226) | Mean, std and mass from all cells. | +116.8 ms ± 6.7 ms, mass 1.00 |
| [`reopen_cells`](../tuahub/onboard/_kernels.py#L73) | A clock step to any offset may have happened. Spreads a little probability over all cells. | 0.13% of the weight may be anywhere |
| [`AlignmentTracker._pair`](../tuahub/onboard/alignment_tracker.py#L173) | Compares both filters, raises the alarm and blends their answers. Rule: `R ← (1 + R) · L^0.25`. | steady filter believed, log R = 4.7, offset +116.8 ms ± 6.7 ms |
| [`blend`](../tuahub/onboard/_kernels.py#L266) | Mean and std of a mixture of two answers. | +116.8 ms ± 6.7 ms |
| [`AlignmentTracker._base`](../tuahub/onboard/alignment_tracker.py#L166) | Sum of the accepted steps at a given time. | accepted steps +0.0 ms |
| [`OffsetFilter.push_remote`](../tuahub/onboard/offset_filter.py#L109) | Adds a sample of the other sensor. Also takes its jitter, possible clock steps and the smallest possible offset. | blocks waiting for the reference: 3 |
| [`OffsetFilter.__init__`](../tuahub/onboard/offset_filter.py#L61) | Builds the cells. Sets how often clock steps, drift and outliers are expected. | new OffsetFilter |
| [`OffsetFilter.reset`](../tuahub/onboard/offset_filter.py#L88) | Forgets everything: all offsets are equally likely again. | 78 cells, all equally likely |
| [`OffsetFilter._lock`](../tuahub/onboard/offset_filter.py#L165) | Starts gain and bias again from one sample. The offset can be kept. | gain and bias start from this sample |
| [`init_cells`](../tuahub/onboard/_kernels.py#L54) | First values for gain, bias and drift from one sample. | 78 cells set |
| [`shift_cells`](../tuahub/onboard/_kernels.py#L108) | A clock step of a known size may have happened. Moves part of the probability by that size. | steps of -80.0 ms with p = 8.2e-05 |
| [`SignalBuffer.__init__`](../tuahub/onboard/signal_buffer.py#L23) | Sets how many seconds are kept, and the first size of the memory. | new SignalBuffer |

</details>

### Chart 9. The camera clock jumps: the first message after it

At 20 s the camera clock jumps by another 80 ms. The stamp says 20.200 s, the rhythm expected 20.120 s, and the message arrived on time. `_branch` therefore keeps several stories open. One message cannot tell a single bad stamp from a clock step, but in both stories this stamp is 80 ms too far ahead. So **this very message** is already answered with +198.5 ± 6.2 ms; the truth is +200 ms. The next messages decide which story is true.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 16, "rankSpacing": 44, "padding": 8, "wrappingWidth": 400}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart LR
  f0["<b>StampMonitor.push()</b><br/>1 report, stories open: 5"]:::own
  f1["<b>StampMonitor._plain()</b><br/>does not fit: ask _branch"]:::own
  f2["<b>StampMonitor._branch()</b><br/>15 explanations tried, 5 kept,<br/>best p = 0.98, kind bad stamp"]:::own
  f3["<b>StampMonitor._tick_prior()</b><br/>2 periods passed: p = 0.00058"]:::own
  f4["<b>StampMonitor._late_density()</b><br/>-89.2 ms later than usual: density<br/>0.0018"]:::own
  f5["<b>_cauchy()</b><br/>density with long tails"]:::own
  f6["<b>StampMonitor._extend()</b><br/>grid at 20.120 s, period 80.0 ms"]:::own
  f7["<b>StampMonitor._adapt()</b><br/>jitter 0.20 ms learned"]:::own
  f8["<b>StampMonitor._release()</b><br/>time 19.800 s, steps none"]:::own
  f9["<b>StampMonitor.jitter_std()</b><br/>0.20 ms"]:::own
  f10["<b>StampMonitor.regular()</b><br/>True"]:::own
  f11["<b>StampMonitor.ready()</b><br/>True"]:::own
  f12["<b>StampMonitor.period_s()</b><br/>80.0 ms"]:::own
  f13["<b>AlignmentTracker.now()</b><br/>offset +198.5 ms ± 6.2 ms, jitter<br/>0.2 ms"]:::own
  f14["<b>StampMonitor.newest()</b><br/>20.120 s on the old grid, doubt<br/>5.4 ms"]:::own
  f15["<b>StampMonitor.wander_std()</b><br/>0.0 ms"]:::own
  f16["<b>StampMonitor.open_step_prob()</b><br/>1%"]:::own
  f17["<b>AlignmentTracker._base()</b><br/>accepted steps +0.0 ms"]:::own
  f18["<b>AlignmentTracker._with_delay()</b><br/>+118.9 ms ± 6.2 ms"]:::own
  f19["<b>StampMonitor.delay()</b><br/>arrival minus stamp -69.4 ms"]:::own
  f20["<b>blend()</b><br/>+118.9 ms ± 6.2 ms"]:::own
  f0 --> f1
  f0 --> f2
  f0 --> f8
  f0 --> f10
  f2 --> f3
  f2 --> f4
  f2 --> f5
  f2 --> f6
  f2 --> f7
  f4 --> f5
  f8 --> f9
  f10 --> f9
  f10 --> f11
  f10 --> f12
  f13 --> f11
  f13 --> f14
  f13 --> f15
  f13 --> f16
  f13 --> f17
  f13 --> f18
  f18 --> f19
  f18 --> f20
  classDef io fill:#e9edf2,stroke:#5b6b7d,color:#1b1f24
  classDef hub fill:#ebe5fb,stroke:#6d4bc4,color:#1b1f24
  classDef own fill:#dff3e8,stroke:#1f8a5b,color:#1b1f24
  classDef remote fill:#fdeedc,stroke:#c26a12,color:#1b1f24
  classDef fusion fill:#fde5ea,stroke:#b83250,color:#1b1f24
  classDef map fill:#e4f0fd,stroke:#2a6fb8,color:#1b1f24
  classDef you fill:#ffffff,stroke:#1b1f24,color:#1b1f24
```

<details>
<summary>The 21 functions of this chart</summary>

| Function | What it does | Result in the example |
|---|---|---|
| [`StampMonitor.push`](../tuahub/onboard/stamp_monitor.py#L168) | Adds a message and returns the verdicts that are final. | 1 report, stories open: 5 |
| [`StampMonitor._plain`](../tuahub/onboard/stamp_monitor.py#L294) | Shortcut if there is one story and the message fits it. | does not fit: ask _branch |
| [`StampMonitor._branch`](../tuahub/onboard/stamp_monitor.py#L315) | Splits every story into all possible explanations of the new message. | 15 explanations tried, 5 kept, best p = 0.98, kind bad stamp |
| [`StampMonitor._tick_prior`](../tuahub/onboard/stamp_monitor.py#L268) | How usual is it that so many periods pass between two messages? | 2 periods passed: p = 0.00058 |
| [`StampMonitor._late_density`](../tuahub/onboard/stamp_monitor.py#L281) | How likely is this transport delay: on time, late, or odd? | -89.2 ms later than usual: density 0.0018 |
| [`_cauchy`](../tuahub/onboard/stamp_monitor.py#L44) | Density with heavy tails, for the size of a change. | density with long tails |
| [`StampMonitor._extend`](../tuahub/onboard/stamp_monitor.py#L384) | One story after one more message. | grid at 20.120 s, period 80.0 ms |
| [`StampMonitor._adapt`](../tuahub/onboard/stamp_monitor.py#L404) | Learns noise, loss rate and phase changes from the best story. | jitter 0.20 ms learned |
| [`StampMonitor._release`](../tuahub/onboard/stamp_monitor.py#L424) | Final verdict on the oldest waiting message. | time 19.800 s, steps none |
| [`StampMonitor.jitter_std`](../tuahub/onboard/stamp_monitor.py#L122) | How much the stamps scatter around the rhythm. | 0.20 ms |
| [`StampMonitor.regular`](../tuahub/onboard/stamp_monitor.py#L132) | False if there is no usable rhythm. Stamps then pass unchanged. | True |
| [`StampMonitor.ready`](../tuahub/onboard/stamp_monitor.py#L114) | True once the rhythm is known. | True |
| [`StampMonitor.period_s`](../tuahub/onboard/stamp_monitor.py#L118) | Learned time between two messages. | 80.0 ms |
| [`AlignmentTracker.now`](../tuahub/onboard/alignment_tracker.py#L115) | What is known about the newest message right now: offset, shared error, own error. Call it just before fusing. | offset +198.5 ms ± 6.2 ms, jitter 0.2 ms |
| [`StampMonitor.newest`](../tuahub/onboard/stamp_monitor.py#L141) | Time of the newest message, the doubt about it, and its jitter. | 20.120 s on the old grid, doubt 5.4 ms |
| [`StampMonitor.wander_std`](../tuahub/onboard/stamp_monitor.py#L127) | Slow changes of the delay that stay in the result if the stamp is the arrival time. | 0.0 ms |
| [`StampMonitor.open_step_prob`](../tuahub/onboard/stamp_monitor.py#L137) | Probability of a clock step among the messages not reported yet. | 1% |
| [`AlignmentTracker._base`](../tuahub/onboard/alignment_tracker.py#L166) | Sum of the accepted steps at a given time. | accepted steps +0.0 ms |
| [`AlignmentTracker._with_delay`](../tuahub/onboard/alignment_tracker.py#L141) | Uses the usual transport delay as one more witness, unless it contradicts the motion. | +118.9 ms ± 6.2 ms |
| [`StampMonitor.delay`](../tuahub/onboard/stamp_monitor.py#L153) | Usual transport delay minus clock offset, with its std. | arrival minus stamp -69.4 ms |
| [`blend`](../tuahub/onboard/_kernels.py#L266) | Mean and std of a mixture of two answers. | +118.9 ms ± 6.2 ms |

</details>

### Chart 10. Another vehicle or a roadside unit that sends objects

The station and the own car see the same objects. If they lie in a different place, there are three possible reasons: the clock, the network or the position of the station. `SharedObjectClock` keeps an explanation for each. A clock error moves only what is driving, a position error moves everything. The clock is −80 ms, the answer is −84 ± 8 ms.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 16, "rankSpacing": 44, "padding": 8, "wrappingWidth": 400}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart LR
  f0["<b>Hub._by_objects()</b><br/>station 7: offset -85.8 ± 6.7 ms,<br/>by objects"]:::hub
  f1["<b>Hub._to_world()</b><br/>5 objects, first at (158.26,<br/>8.04) m<br/><i>→ chart 6</i>"]:::hub
  f2["<b>SharedObjectClock.push()</b><br/>offset -85.8 ms ± 6.7 ms, position<br/>error (0.74, -0.38) m"]:::remote
  f3["<b>SharedObjectClock._branch()</b><br/>13 explanations"]:::remote
  f4["<b>SharedObjectClock._known()</b><br/>10 explanations, delay &gt;= 0"]:::remote
  f5["<b>enforce_causality()</b><br/>smallest delay kept above 0"]:::remote
  f6["<b>_log_cdf()</b><br/>-0.000"]:::remote
  f7["<b>SharedObjectClock._update_from_arrival()</b><br/>13 explanations weighed with the<br/>arrival time"]:::remote
  f8["<b>update_from_arrival()</b><br/>stamp - arrival -133.3 ms weighed"]:::remote
  f9["<b>SharedObjectClock._update_from_objects()</b><br/>4 shared objects found"]:::remote
  f10["<b>SharedObjectClock._answer()</b><br/>best explanation 100%"]:::remote
  f11["<b>fit_tracks()</b><br/>4 own objects at that moment"]:::remote
  f12["<b>match_objects()</b><br/>4 pairs"]:::remote
  f13["<b>SharedObjectClock._columns()</b><br/>8 own tracks remembered"]:::remote
  f14["<b>update_from_objects()</b><br/>13 explanations updated with 4<br/>objects"]:::remote
  f15["<b>_solve()</b><br/>log determinant 17.62"]:::remote
  f16["<b>SharedObjectClock._prune()</b><br/>10 explanations kept"]:::remote
  f17["<b>SharedObjectClock.now()</b><br/>offset -85.8 ms ± 6.7 ms, position<br/>error (0.74, -0.38) m, 4 shared<br/>objects"]:::remote
  f18["<b>Hub._observe_path()</b><br/>no common network"]:::hub
  f19["<b>SharedObjectClock.correct_positions()</b><br/>5 objects moved, first to (157.52,<br/>8.43) m"]:::remote
  f20["<b>Hub.cause()</b><br/>clock 100%, network 0%, position<br/>0%"]:::hub
  f21["<b>Hub.spec()</b><br/>kind remote, delay 50 ms"]:::hub
  f22["<b>SharedObjectClock.change_probabilities()</b><br/>clock 100%, network 0%, position<br/>0%"]:::remote
  f23["<b>SharedObjectClock.weights()</b><br/>best explanation 100%"]:::remote
  f24["<b>SharedObjectClock.__init__()</b><br/>new SharedObjectClock"]:::remote
  f0 --> f1
  f0 --> f2
  f0 --> f18
  f0 --> f19
  f0 --> f24
  f2 --> f3
  f2 --> f7
  f2 --> f9
  f2 --> f16
  f2 --> f17
  f3 --> f4
  f4 --> f5
  f5 --> f6
  f7 --> f4
  f7 --> f8
  f8 --> f6
  f9 --> f10
  f9 --> f11
  f9 --> f12
  f9 --> f13
  f9 --> f14
  f10 --> f4
  f14 --> f15
  f16 --> f4
  f17 --> f10
  f19 --> f10
  f20 --> f21
  f20 --> f22
  f22 --> f23
  f23 --> f10
  classDef io fill:#e9edf2,stroke:#5b6b7d,color:#1b1f24
  classDef hub fill:#ebe5fb,stroke:#6d4bc4,color:#1b1f24
  classDef own fill:#dff3e8,stroke:#1f8a5b,color:#1b1f24
  classDef remote fill:#fdeedc,stroke:#c26a12,color:#1b1f24
  classDef fusion fill:#fde5ea,stroke:#b83250,color:#1b1f24
  classDef map fill:#e4f0fd,stroke:#2a6fb8,color:#1b1f24
  classDef you fill:#ffffff,stroke:#1b1f24,color:#1b1f24
```

<details>
<summary>The 24 functions of this chart</summary>

| Function | What it does | Result in the example |
|---|---|---|
| [`Hub._by_objects`](../tuahub/hub.py#L121) | Message with objects: asks `SharedObjectClock` or `LateMessageClock` and corrects the objects. | station 7: offset -85.8 ± 6.7 ms, by objects |
| [`SharedObjectClock.push`](../tuahub/remote/shared_objects.py#L117) | Adds a message with its objects and returns the answer. | offset -85.8 ms ± 6.7 ms, position error (0.74, -0.38) m |
| [`SharedObjectClock._branch`](../tuahub/remote/shared_objects.py#L139) | Each explanation may also have changed since the last message: clock, network or position. | 13 explanations |
| [`SharedObjectClock._known`](../tuahub/remote/shared_objects.py#L208) | States and weights, given that the smallest delay cannot be negative. | 10 explanations, delay >= 0 |
| [`enforce_causality`](../tuahub/remote/_kernels.py#L128) | Takes into account that the smallest delay cannot be below zero. | smallest delay kept above 0 |
| [`_log_cdf`](../tuahub/remote/_kernels.py#L93) | Logarithm of the normal distribution function, also far out. | -0.000 |
| [`SharedObjectClock._update_from_arrival`](../tuahub/remote/shared_objects.py#L157) | Uses the arrival time. | 13 explanations weighed with the arrival time |
| [`update_from_arrival`](../tuahub/remote/_kernels.py#L101) | How well does each explanation fit the arrival time? | stamp - arrival -133.3 ms weighed |
| [`SharedObjectClock._update_from_objects`](../tuahub/remote/shared_objects.py#L176) | Pairs reported with own objects and uses the difference. | 4 shared objects found |
| [`SharedObjectClock._answer`](../tuahub/remote/shared_objects.py#L212) | Weights, states and errors of all explanations. | best explanation 100% |
| [`fit_tracks`](../tuahub/remote/_kernels.py#L17) | Position and speed of every own object at a given time, from its detections. | 4 own objects at that moment |
| [`match_objects`](../tuahub/remote/_kernels.py#L72) | Finds which reported and own objects are the same: nearest to each other and close enough. | 4 pairs |
| [`SharedObjectClock._columns`](../tuahub/remote/shared_objects.py#L165) | Finds the memory of wrong pairs for given objects. | 8 own tracks remembered |
| [`update_from_objects`](../tuahub/remote/_kernels.py#L176) | How well does each explanation fit the shared objects, and which pairs are wrong? | 13 explanations updated with 4 objects |
| [`_solve`](../tuahub/remote/_kernels.py#L147) | Solves a small set of linear equations. | log determinant 17.62 |
| [`SharedObjectClock._prune`](../tuahub/remote/shared_objects.py#L193) | Keeps only the likely explanations. | 10 explanations kept |
| [`SharedObjectClock.now`](../tuahub/remote/shared_objects.py#L221) | Mixes all explanations into one answer. | offset -85.8 ms ± 6.7 ms, position error (0.74, -0.38) m, 4 shared objects |
| [`Hub._observe_path`](../tuahub/hub.py#L271) | Tells the network path about this message. | no common network |
| [`SharedObjectClock.correct_positions`](../tuahub/remote/shared_objects.py#L250) | Corrected positions of many objects, with covariance. | 5 objects moved, first to (157.52, 8.43) m |
| [`Hub.cause`](../tuahub/hub.py#L168) | Probability that the clock, the network or the position of a source changed in the last seconds. | clock 100%, network 0%, position 0% |
| [`Hub.spec`](../tuahub/hub.py#L161) | Settings of a source. Names may be patterns such as "bus *". | kind remote, delay 50 ms |
| [`SharedObjectClock.change_probabilities`](../tuahub/remote/shared_objects.py#L228) | Probability that the clock, the network or the position has changed recently. | clock 100%, network 0%, position 0% |
| [`SharedObjectClock.weights`](../tuahub/remote/shared_objects.py#L218) | Probability of each explanation. | best explanation 100% |
| [`SharedObjectClock.__init__`](../tuahub/remote/shared_objects.py#L91) | Takes the own tracks and first beliefs. Arrival times, objects or clock can be switched off for comparison. | new SharedObjectClock |

</details>

### Chart 11. A sender with a bare time stamp

Here only the times are left. No message arrives before it was sent, so the fastest message so far limits the clock error (`causal_offset`). After a jump the open question is: did the clock go back, or did the network get slower? `NetworkPath` asks the other senders on the same network. The clock is −70 ms after its jump, the answer is −52 ± 38 ms: right, but far less exact than with objects.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 16, "rankSpacing": 44, "padding": 8, "wrappingWidth": 400}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart LR
  you(["your program"]):::you
  f0["<b>Hub._by_arrival()</b><br/>car 12: offset -53.4 ± 39.3 ms, by<br/>arrival"]:::hub
  f1["<b>RemoteClock.push_remote()</b><br/>fastest message: stamp - arrival<br/>-20.6 ms"]:::remote
  f2["<b>ArrivalMonitor.push()</b><br/>1 report, best stamp - arrival<br/>-20.5 ms"]:::remote
  f3["<b>ArrivalMonitor._weigh()</b><br/>open change: 0%"]:::remote
  f4["<b>ArrivalMonitor._is_clock()</b><br/>a fall is the clock: 25%"]:::remote
  f5["<b>ArrivalMonitor._slow()</b><br/>99 ms"]:::remote
  f6["<b>_posterior()</b><br/>something changed: 0%"]:::remote
  f7["<b>ArrivalMonitor._release()</b><br/>steps none"]:::remote
  f8["<b>ArrivalMonitor._settle()</b><br/>80 delays known"]:::remote
  f9["<b>ArrivalMonitor._fit()</b><br/>spread 17 ms learned"]:::remote
  f10["<b>_density()</b><br/>table with 2000 steps of 2 ms"]:::remote
  f11["<b>Hub._observe_path()</b><br/>3 senders on this network"]:::hub
  f12["<b>NetworkPath.__init__()</b><br/>new network path"]:::remote
  f13["<b>NetworkPath.observe()</b><br/>124 ms slower than its fastest"]:::remote
  f14["<b>RemoteClock.fallen()</b><br/>98 ms slower than usual"]:::remote
  f15["<b>NetworkPath.clock_step_probability()</b><br/>it was the clock: 77%"]:::remote
  f16["<b>RemoteClock.now()</b><br/>offset -53.4 ms ± 39.3 ms (right<br/>31%, ahead 9%, back 60%)"]:::remote
  f17["<b>_log_normal()</b><br/>1.92"]:::remote
  f18["<b>RemoteClock.now.seen()</b><br/>no motion to compare"]:::remote
  f19["<b>RemoteClock.now.joined()</b><br/>+29.4 ms ± 20.0 ms"]:::remote
  f20["<b>causal_offset()</b><br/>-53.4 ms ± 39.3 ms, bound<br/>-144.9 ms"]:::remote
  f21["<b>RemoteClock.__init__()</b><br/>new RemoteClock"]:::remote
  f22["<b>ArrivalMonitor.__init__()</b><br/>new ArrivalMonitor"]:::remote
  f23["<b>NetworkPath.forget()</b><br/>sender removed"]:::remote
  you --> f22
  f0 --> f1
  f0 --> f11
  f0 --> f14
  f0 --> f15
  f0 --> f16
  f1 --> f2
  f2 --> f3
  f2 --> f7
  f3 --> f4
  f3 --> f6
  f4 --> f5
  f7 --> f8
  f7 --> f9
  f9 --> f10
  f11 --> f12
  f11 --> f13
  f16 --> f14
  f16 --> f17
  f16 --> f18
  f16 --> f19
  f16 --> f20
  f21 --> f22
  classDef io fill:#e9edf2,stroke:#5b6b7d,color:#1b1f24
  classDef hub fill:#ebe5fb,stroke:#6d4bc4,color:#1b1f24
  classDef own fill:#dff3e8,stroke:#1f8a5b,color:#1b1f24
  classDef remote fill:#fdeedc,stroke:#c26a12,color:#1b1f24
  classDef fusion fill:#fde5ea,stroke:#b83250,color:#1b1f24
  classDef map fill:#e4f0fd,stroke:#2a6fb8,color:#1b1f24
  classDef you fill:#ffffff,stroke:#1b1f24,color:#1b1f24
```

<details>
<summary>The 24 functions of this chart</summary>

| Function | What it does | Result in the example |
|---|---|---|
| [`Hub._by_arrival`](../tuahub/hub.py#L149) | Only a stamp, or motion of a remote sender: asks `RemoteClock` and, if there is one, the `NetworkPath`. | car 12: offset -53.4 ± 39.3 ms, by arrival |
| [`RemoteClock.push_remote`](../tuahub/remote/remote_clock.py#L80) | Adds a message in the order of receipt. | fastest message: stamp - arrival -20.6 ms |
| [`ArrivalMonitor.push`](../tuahub/remote/arrival_monitor.py#L132) | Adds a message and returns the verdicts that are final. | 1 report, best stamp - arrival -20.5 ms |
| [`ArrivalMonitor._weigh`](../tuahub/remote/arrival_monitor.py#L170) | Probability of every change for the open messages. | open change: 0% |
| [`ArrivalMonitor._is_clock`](../tuahub/remote/arrival_monitor.py#L155) | For every size of a change: probability that it is the clock and not the network. | a fall is the clock: 25% |
| [`ArrivalMonitor._slow`](../tuahub/remote/arrival_monitor.py#L128) | How far the last messages stay behind the fastest one. | 99 ms |
| [`_posterior`](../tuahub/remote/arrival_monitor.py#L59) | Weighs every pair "first message affected, size of the change". | something changed: 0% |
| [`ArrivalMonitor._release`](../tuahub/remote/arrival_monitor.py#L175) | Final verdict on the oldest open message. | steps none |
| [`ArrivalMonitor._settle`](../tuahub/remote/arrival_monitor.py#L150) | Adds a finished message to what is "usual". | 80 delays known |
| [`ArrivalMonitor._fit`](../tuahub/remote/arrival_monitor.py#L161) | Learns the usual distribution of `d`. | spread 17 ms learned |
| [`_density`](../tuahub/remote/arrival_monitor.py#L42) | Usual distribution of `d`: past values, a long tail for late messages, almost nothing for early ones. | table with 2000 steps of 2 ms |
| [`Hub._observe_path`](../tuahub/hub.py#L271) | Tells the network path about this message. | 3 senders on this network |
| [`NetworkPath.__init__`](../tuahub/remote/network_path.py#L24) | Sets how often clocks step and networks slow down, and how many senders are asked. | new network path |
| [`NetworkPath.observe`](../tuahub/remote/network_path.py#L31) | Adds a message of any sender. | 124 ms slower than its fastest |
| [`RemoteClock.fallen`](../tuahub/remote/remote_clock.py#L97) | Seconds by which the last messages are slower than usual. | 98 ms slower than usual |
| [`NetworkPath.clock_step_probability`](../tuahub/remote/network_path.py#L39) | Probability that the clock of one sender went back. | it was the clock: 77% |
| [`RemoteClock.now`](../tuahub/remote/remote_clock.py#L101) | Offset and errors for the newest message. | offset -53.4 ms ± 39.3 ms (right 31%, ahead 9%, back 60%) |
| [`_log_normal`](../tuahub/remote/remote_clock.py#L13) | Log density of a normal distribution. | 1.92 |
| [`RemoteClock.now.seen`](../tuahub/remote/remote_clock.py#L114) | Does an explanation agree with the motion? | no motion to compare |
| [`RemoteClock.now.joined`](../tuahub/remote/remote_clock.py#L119) | Joins an explanation with the motion estimate. | +29.4 ms ± 20.0 ms |
| [`causal_offset`](../tuahub/remote/remote_clock.py#L17) | Corrects an offset so that the message was captured before it arrived. The cheapest protection against stamps from the future. | -53.4 ms ± 39.3 ms, bound -144.9 ms |
| [`RemoteClock.__init__`](../tuahub/remote/remote_clock.py#L62) | Takes the smallest delay as (mean, std) and, if there is one, a motion model. An error in the smallest delay goes straight into the offset. | new RemoteClock |
| [`ArrivalMonitor.__init__`](../tuahub/remote/arrival_monitor.py#L84) | Sets the length of the memory and how often clocks step and networks slow down. | new ArrivalMonitor |
| [`NetworkPath.forget`](../tuahub/remote/network_path.py#L64) | Removes a sender. | sender removed |

</details>

### Chart 12. A sender that also reports its speed

The own radar measures the speed of the truck, and the truck reports its speed itself. Both curves have the same shape, shifted by the clock error. `RemoteClock` weighs this motion estimate against the arrival times. The clock is +150 ms, the answer is +154 ± 6 ms.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 16, "rankSpacing": 44, "padding": 8, "wrappingWidth": 400}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart LR
  f0["<b>Hub._by_arrival()</b><br/>truck 5: offset +154.4 ± 5.3 ms,<br/>by arrival"]:::hub
  f1["<b>RemoteClock.push_remote()</b><br/>fastest message: stamp - arrival<br/>+99.5 ms"]:::remote
  f2["<b>AlignmentTracker.push_remote()</b><br/>new estimates: 1, waiting for a<br/>report: 6"]:::own
  f3["<b>ArrivalMonitor.push()</b><br/>1 report, best stamp - arrival<br/>+99.5 ms<br/><i>→ chart 11</i>"]:::remote
  f4["<b>AlignmentTracker._correct()</b><br/>time 13.520 s, open steps 0,<br/>accepted +0.0 ms"]:::own
  f5["<b>OffsetFilter.push_remote()</b><br/>blocks waiting for the reference:<br/>0<br/><i>→ chart 8</i>"]:::own
  f6["<b>AlignmentTracker._pair()</b><br/>steady filter believed, log<br/>R = 4.4, offset +155.0 ms ± 5.5 ms<br/><i>→ chart 8</i>"]:::own
  f7["<b>Hub._observe_path()</b><br/>no common network<br/><i>→ chart 11</i>"]:::hub
  f8["<b>RemoteClock.now()</b><br/>offset +154.4 ms ± 5.3 ms (right<br/>0%, ahead 100%, unusual 0%)"]:::remote
  f9["<b>AlignmentTracker.now()</b><br/>offset +155.0 ms ± 5.5 ms, jitter<br/>2.0 ms"]:::own
  f10["<b>ArrivalMonitor.ready()</b><br/>True"]:::remote
  f11["<b>ArrivalMonitor.newest()</b><br/>14.120 s, doubt 0.2 ms"]:::remote
  f12["<b>ArrivalMonitor._is_clock()</b><br/>a fall is the clock: 25%"]:::remote
  f13["<b>ArrivalMonitor._slow()</b><br/>0 ms"]:::remote
  f14["<b>ArrivalMonitor.wander_std()</b><br/>0"]:::remote
  f15["<b>ArrivalMonitor.open_step_prob()</b><br/>0%"]:::remote
  f16["<b>AlignmentTracker._base()</b><br/>accepted steps +0.0 ms"]:::own
  f17["<b>RemoteClock.fallen()</b><br/>1 ms slower than usual"]:::remote
  f18["<b>_log_normal()</b><br/>-24.33"]:::remote
  f19["<b>RemoteClock.now.seen()</b><br/>motion agrees: -2.30"]:::remote
  f20["<b>RemoteClock.now.joined()</b><br/>+154.7 ms ± 5.3 ms"]:::remote
  f21["<b>causal_offset()</b><br/>+154.4 ms ± 5.3 ms, bound +65.9 ms"]:::remote
  f22["<b>RemoteClock.push_reference()</b><br/>handed to the motion filter"]:::remote
  f23["<b>AlignmentTracker.push_reference()</b><br/>new estimates: 0<br/><i>→ chart 8</i>"]:::own
  f0 --> f1
  f0 --> f7
  f0 --> f8
  f1 --> f2
  f2 --> f3
  f2 --> f4
  f2 --> f5
  f2 --> f6
  f8 --> f9
  f8 --> f17
  f8 --> f18
  f8 --> f19
  f8 --> f20
  f8 --> f21
  f9 --> f10
  f9 --> f11
  f9 --> f14
  f9 --> f15
  f9 --> f16
  f11 --> f12
  f12 --> f13
  f15 --> f12
  f19 --> f18
  f22 --> f23
  classDef io fill:#e9edf2,stroke:#5b6b7d,color:#1b1f24
  classDef hub fill:#ebe5fb,stroke:#6d4bc4,color:#1b1f24
  classDef own fill:#dff3e8,stroke:#1f8a5b,color:#1b1f24
  classDef remote fill:#fdeedc,stroke:#c26a12,color:#1b1f24
  classDef fusion fill:#fde5ea,stroke:#b83250,color:#1b1f24
  classDef map fill:#e4f0fd,stroke:#2a6fb8,color:#1b1f24
  classDef you fill:#ffffff,stroke:#1b1f24,color:#1b1f24
```

<details>
<summary>The 18 functions of this chart</summary>

| Function | What it does | Result in the example |
|---|---|---|
| [`Hub._by_arrival`](../tuahub/hub.py#L149) | Only a stamp, or motion of a remote sender: asks `RemoteClock` and, if there is one, the `NetworkPath`. | truck 5: offset +154.4 ± 5.3 ms, by arrival |
| [`RemoteClock.push_remote`](../tuahub/remote/remote_clock.py#L80) | Adds a message in the order of receipt. | fastest message: stamp - arrival +99.5 ms |
| [`AlignmentTracker.push_remote`](../tuahub/onboard/alignment_tracker.py#L90) | Adds a message: stamp and value, and if known the arrival time and a trigger counter. | new estimates: 1, waiting for a report: 6 |
| [`AlignmentTracker._correct`](../tuahub/onboard/alignment_tracker.py#L153) | Takes off the clock steps believed so far and lists the open alternatives. | time 13.520 s, open steps 0, accepted +0.0 ms |
| [`RemoteClock.now`](../tuahub/remote/remote_clock.py#L101) | Offset and errors for the newest message. | offset +154.4 ms ± 5.3 ms (right 0%, ahead 100%, unusual 0%) |
| [`AlignmentTracker.now`](../tuahub/onboard/alignment_tracker.py#L115) | What is known about the newest message right now: offset, shared error, own error. Call it just before fusing. | offset +155.0 ms ± 5.5 ms, jitter 2.0 ms |
| [`ArrivalMonitor.ready`](../tuahub/remote/arrival_monitor.py#L98) | True once enough messages were seen. | True |
| [`ArrivalMonitor.newest`](../tuahub/remote/arrival_monitor.py#L109) | Time of the newest message on the clock before the open steps, the doubt about it, its jitter. | 14.120 s, doubt 0.2 ms |
| [`ArrivalMonitor._is_clock`](../tuahub/remote/arrival_monitor.py#L155) | For every size of a change: probability that it is the clock and not the network. | a fall is the clock: 25% |
| [`ArrivalMonitor._slow`](../tuahub/remote/arrival_monitor.py#L128) | How far the last messages stay behind the fastest one. | 0 ms |
| [`ArrivalMonitor.wander_std`](../tuahub/remote/arrival_monitor.py#L102) | Always 0. It is there to match `StampMonitor`. | 0 |
| [`ArrivalMonitor.open_step_prob`](../tuahub/remote/arrival_monitor.py#L106) | Probability of a clock step among the messages not reported yet. | 0% |
| [`AlignmentTracker._base`](../tuahub/onboard/alignment_tracker.py#L166) | Sum of the accepted steps at a given time. | accepted steps +0.0 ms |
| [`RemoteClock.fallen`](../tuahub/remote/remote_clock.py#L97) | Seconds by which the last messages are slower than usual. | 1 ms slower than usual |
| [`_log_normal`](../tuahub/remote/remote_clock.py#L13) | Log density of a normal distribution. | -24.33 |
| [`RemoteClock.now.seen`](../tuahub/remote/remote_clock.py#L114) | Does an explanation agree with the motion? | motion agrees: -2.30 |
| [`RemoteClock.now.joined`](../tuahub/remote/remote_clock.py#L119) | Joins an explanation with the motion estimate. | +154.7 ms ± 5.3 ms |
| [`RemoteClock.push_reference`](../tuahub/remote/remote_clock.py#L75) | Adds the shared motion as the own car sees it, for example the radar speed of the sender. | handed to the motion filter |

</details>

### Chart 13. Messages that are seconds late

The stamp of the bus is 2.5 s old. Either the message was slow, or the clock is behind. `StampInterpretation` looks where the moving objects were at both times. They fit the older time, so the message was slow and the clock is right. The answer is −1 ± 6 ms, the truth is 0 ms. This option (`late`) is off unless you set it.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 16, "rankSpacing": 44, "padding": 8, "wrappingWidth": 400}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart LR
  f0["<b>Hub._to_time_scale()</b><br/>11.550 s, time scale shift 0 s"]:::hub
  f1["<b>Hub._interpret_stamp()</b><br/>clock is behind: 0.0%"]:::hub
  f2["<b>StampInterpretation.update()</b><br/>stamp 2.52 s old, clock behind:<br/>evidence -12.0"]:::remote
  f3["<b>Hub._to_world()</b><br/>4 objects, first at (133.13,<br/>7.81) m<br/><i>→ chart 6</i>"]:::hub
  f4["<b>StampInterpretation._fit()</b><br/>log likelihood -6.7"]:::remote
  f5["<b>EgoObjectTracks.at()</b><br/>8 own objects at 11.550 s"]:::remote
  f6["<b>Hub._by_objects()</b><br/>bus 3: offset -0.3 ± 4.6 ms, by<br/>objects"]:::hub
  f7["<b>LateMessageClock.push()</b><br/>offset -0.3 ms ± 4.2 ms, smallest<br/>delay 2.49 s"]:::remote
  f8["<b>LateMessageClock._new_delay()</b><br/>after a change: 2.49 ± 0.20 s"]:::remote
  f9["<b>SharedObjectClock.push()</b><br/>offset -0.3 ms ± 4.2 ms, position<br/>error (0.07, 0.05) m"]:::remote
  f10["<b>SharedObjectClock._branch()</b><br/>23 explanations<br/><i>→ chart 10</i>"]:::remote
  f11["<b>LateMessageClock._update_from_arrival()</b><br/>arrival time counts"]:::remote
  f12["<b>SharedObjectClock._update_from_arrival()</b><br/>23 explanations weighed with the<br/>arrival time"]:::remote
  f13["<b>update_from_arrival()</b><br/>stamp - arrival -2522.8 ms weighed"]:::remote
  f14["<b>_log_cdf()</b><br/>-0.000"]:::remote
  f15["<b>SharedObjectClock._known()</b><br/>23 explanations, delay &gt;= 0<br/><i>→ chart 10</i>"]:::remote
  f16["<b>SharedObjectClock._update_from_objects()</b><br/>4 shared objects found<br/><i>→ chart 10</i>"]:::remote
  f17["<b>SharedObjectClock._prune()</b><br/>11 explanations kept<br/><i>→ chart 10</i>"]:::remote
  f18["<b>SharedObjectClock.now()</b><br/>offset -0.3 ms ± 4.2 ms, position<br/>error (0.07, 0.05) m, 4 shared<br/>objects<br/><i>→ chart 10</i>"]:::remote
  f19["<b>Hub._observe_path()</b><br/>no common network"]:::hub
  f20["<b>StampInterpretation.extra_variance()</b><br/>adds 1.9 ms"]:::remote
  f21["<b>StampInterpretation.behind()</b><br/>0.00%"]:::remote
  f22["<b>SharedObjectClock.correct_positions()</b><br/>4 objects moved, first to (133.05,<br/>7.93) m<br/><i>→ chart 10</i>"]:::remote
  f23["<b>LateMessageClock.__init__()</b><br/>new LateMessageClock"]:::remote
  f24["<b>StampInterpretation.__init__()</b><br/>new StampInterpretation"]:::remote
  f0 --> f1
  f1 --> f2
  f2 --> f3
  f2 --> f4
  f4 --> f5
  f6 --> f3
  f6 --> f7
  f6 --> f19
  f6 --> f20
  f6 --> f22
  f6 --> f23
  f7 --> f8
  f7 --> f9
  f9 --> f10
  f9 --> f11
  f9 --> f16
  f9 --> f17
  f9 --> f18
  f11 --> f12
  f12 --> f13
  f12 --> f15
  f13 --> f14
  f20 --> f21
  f23 --> f8
  classDef io fill:#e9edf2,stroke:#5b6b7d,color:#1b1f24
  classDef hub fill:#ebe5fb,stroke:#6d4bc4,color:#1b1f24
  classDef own fill:#dff3e8,stroke:#1f8a5b,color:#1b1f24
  classDef remote fill:#fdeedc,stroke:#c26a12,color:#1b1f24
  classDef fusion fill:#fde5ea,stroke:#b83250,color:#1b1f24
  classDef map fill:#e4f0fd,stroke:#2a6fb8,color:#1b1f24
  classDef you fill:#ffffff,stroke:#1b1f24,color:#1b1f24
```

<details>
<summary>The 17 functions of this chart</summary>

| Function | What it does | Result in the example |
|---|---|---|
| [`Hub._to_time_scale`](../tuahub/hub.py#L213) | Finds out if a device counts on another time scale, for example from its start. | 11.550 s, time scale shift 0 s |
| [`Hub._interpret_stamp`](../tuahub/hub.py#L241) | For `late` senders: slow message, or clock behind? | clock is behind: 0.0% |
| [`StampInterpretation.update`](../tuahub/remote/late_messages.py#L35) | Adds a message and returns how far the clock is off by the present reading. | stamp 2.52 s old, clock behind: evidence -12.0 |
| [`StampInterpretation._fit`](../tuahub/remote/late_messages.py#L68) | How well do the reported moving objects fit the own ones at a given time? | log likelihood -6.7 |
| [`Hub._by_objects`](../tuahub/hub.py#L121) | Message with objects: asks `SharedObjectClock` or `LateMessageClock` and corrects the objects. | bus 3: offset -0.3 ± 4.6 ms, by objects |
| [`LateMessageClock.push`](../tuahub/remote/late_messages.py#L95) | Adds a message. Decides if the delay changed a little or by seconds. | offset -0.3 ms ± 4.2 ms, smallest delay 2.49 s |
| [`LateMessageClock._new_delay`](../tuahub/remote/late_messages.py#L104) | Sets what the smallest delay may be after a change. | after a change: 2.49 ± 0.20 s |
| [`SharedObjectClock.push`](../tuahub/remote/shared_objects.py#L117) | Adds a message with its objects and returns the answer. | offset -0.3 ms ± 4.2 ms, position error (0.07, 0.05) m |
| [`LateMessageClock._update_from_arrival`](../tuahub/remote/late_messages.py#L109) | Uses the arrival time only once the clock is known. | arrival time counts |
| [`SharedObjectClock._update_from_arrival`](../tuahub/remote/shared_objects.py#L157) | Uses the arrival time. | 23 explanations weighed with the arrival time |
| [`update_from_arrival`](../tuahub/remote/_kernels.py#L101) | How well does each explanation fit the arrival time? | stamp - arrival -2522.8 ms weighed |
| [`_log_cdf`](../tuahub/remote/_kernels.py#L93) | Logarithm of the normal distribution function, also far out. | -0.000 |
| [`Hub._observe_path`](../tuahub/hub.py#L271) | Tells the network path about this message. | no common network |
| [`StampInterpretation.extra_variance`](../tuahub/remote/late_messages.py#L64) | How much the other reading adds to the uncertainty. | adds 1.9 ms |
| [`StampInterpretation.behind`](../tuahub/remote/late_messages.py#L60) | Probability that the clock is behind. | 0.00% |
| [`LateMessageClock.__init__`](../tuahub/remote/late_messages.py#L90) | Starts with a very vague belief about the delay. | new LateMessageClock |
| [`StampInterpretation.__init__`](../tuahub/remote/late_messages.py#L30) | Takes the own tracks and the longest delay that is possible. | new StampInterpretation |

</details>

### Chart 14. Fusing one object, late messages included

The hub does not fuse. Your program hands its answers to `ObjectFuser`, which puts each measurement in at its corrected capture time and calculates everything after it again. The clock error counts as **one common error per sender**, not as fresh noise in every message. The object in this example is seen only by the station: 0.49 m wrong as sent, 0.23 m after correction and fusion.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 16, "rankSpacing": 44, "padding": 8, "wrappingWidth": 400}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart LR
  you(["your program"]):::you
  f0["<b>ObjectFuser.add()</b><br/>used: True"]:::fusion
  f1["<b>ObjectFuser._slot_for()</b><br/>slot 5"]:::fusion
  f2["<b>Aligned.time()</b><br/>14.036 s"]:::map
  f3["<b>DelayedFuser.add()</b><br/>inserted at 14.036 s"]:::fusion
  f4["<b>DelayedFuser._replay()</b><br/>1 events replayed"]:::fusion
  f5["<b>DelayedFuser._apply()</b><br/>object at (165.89, 11.52) m"]:::fusion
  f6["<b>DelayedFuser._propagate()</b><br/>moved to 14.036 s"]:::fusion
  f7["<b>cv_predict()</b><br/>moved by 0.200 s to (165.67,<br/>11.58) m"]:::own
  f8["<b>cv_update()</b><br/>object at (165.89, 11.52) m"]:::own
  f9["<b>DelayedFuser._trim()</b><br/>15 events kept"]:::fusion
  f10["<b>ObjectFuser.predict()</b><br/>(array[4] [166.2, 11.44, 6.51,<br/>-1.798], array[4, 4] [0.08492,<br/>0.0005374, 0.2162, 0.004838, ...])"]:::fusion
  f11["<b>DelayedFuser.predict()</b><br/>(array[4] [166.2, 11.44, 6.51,<br/>-1.798], array[4, 4] [0.08492,<br/>0.0005374, 0.2162, 0.004838, ...])"]:::fusion
  f12["<b>ObjectFuser.ready()</b><br/>True"]:::fusion
  f13["<b>DelayedFuser.ready()</b><br/>True"]:::fusion
  f14["<b>ObjectFuser.__init__()</b><br/>new ObjectFuser"]:::fusion
  f15["<b>DelayedFuser.__init__()</b><br/>new DelayedFuser"]:::fusion
  you --> f14
  f0 --> f1
  f0 --> f2
  f0 --> f3
  f3 --> f4
  f3 --> f9
  f4 --> f5
  f5 --> f6
  f5 --> f8
  f6 --> f7
  f10 --> f11
  f11 --> f6
  f12 --> f13
  f14 --> f15
  classDef io fill:#e9edf2,stroke:#5b6b7d,color:#1b1f24
  classDef hub fill:#ebe5fb,stroke:#6d4bc4,color:#1b1f24
  classDef own fill:#dff3e8,stroke:#1f8a5b,color:#1b1f24
  classDef remote fill:#fdeedc,stroke:#c26a12,color:#1b1f24
  classDef fusion fill:#fde5ea,stroke:#b83250,color:#1b1f24
  classDef map fill:#e4f0fd,stroke:#2a6fb8,color:#1b1f24
  classDef you fill:#ffffff,stroke:#1b1f24,color:#1b1f24
```

<details>
<summary>The 16 functions of this chart</summary>

| Function | What it does | Result in the example |
|---|---|---|
| [`ObjectFuser.add`](../tuahub/object_fusion.py#L146) | Adds object number `i` of a corrected message. | used: True |
| [`ObjectFuser._slot_for`](../tuahub/object_fusion.py#L172) | Gives a new sender a slot. If all are taken, the sender that has been silent longest has to go. | slot 5 |
| [`Aligned.time`](../tuahub/messages.py#L86) | Best estimate of the capture time: stamp minus offset. | 14.036 s |
| [`DelayedFuser.add`](../tuahub/object_fusion.py#L60) | Adds a position with its offset, shared error and own error. False if it is too old. | inserted at 14.036 s |
| [`DelayedFuser._replay`](../tuahub/object_fusion.py#L115) | Computes everything again from a given event on. | 1 events replayed |
| [`DelayedFuser._apply`](../tuahub/object_fusion.py#L100) | Adds one measurement to a state, or starts a track with it. | object at (165.89, 11.52) m |
| [`DelayedFuser._propagate`](../tuahub/object_fusion.py#L96) | Moves the state to another time. | moved to 14.036 s |
| [`cv_predict`](../tuahub/onboard/_kernels.py#L332) | Moves an object in time at constant speed. | moved by 0.200 s to (165.67, 11.58) m |
| [`cv_update`](../tuahub/onboard/_kernels.py#L353) | Adds one position whose capture time is uncertain. | object at (165.89, 11.52) m |
| [`DelayedFuser._trim`](../tuahub/object_fusion.py#L120) | Forgets events that are too old. | 15 events kept |
| [`ObjectFuser.predict`](../tuahub/object_fusion.py#L164) | Position, speed and covariance at any time. | (array[4] [166.2, 11.44, 6.51, -1.798], array[4, 4] [0.08492, 0.0005374, 0.2162, 0.004838, ...]) |
| [`DelayedFuser.predict`](../tuahub/object_fusion.py#L86) | Position, speed and covariance of the object at any time. | (array[4] [166.2, 11.44, 6.51, -1.798], array[4, 4] [0.08492, 0.0005374, 0.2162, 0.004838, ...]) |
| [`ObjectFuser.ready`](../tuahub/object_fusion.py#L169) | True after the first measurement. | True |
| [`DelayedFuser.ready`](../tuahub/object_fusion.py#L92) | True after the first measurement. | True |
| [`ObjectFuser.__init__`](../tuahub/object_fusion.py#L138) | Sets the number of slots for senders, at most 7. | new ObjectFuser |
| [`DelayedFuser.__init__`](../tuahub/object_fusion.py#L50) | Sets the number of sources, how hard objects accelerate, and how long the past is kept. | new DelayedFuser |

</details>

### Chart 15. Real sockets: MQTT, WebSocket and Kafka

The same hub behind real connections on one computer, with small test servers. One message each: station 21: offset +66.7 ± 64.9 ms, by arrival; cloud 8: offset +22.7 ± 20.7 ms, by arrival. Kafka: wheel 2: offset -2.2 ± 20.6 ms, by arrival. With one message, only its time of receipt is known, so the uncertainty is large. These numbers change a little from run to run.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 16, "rankSpacing": 44, "padding": 8, "wrappingWidth": 400}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart LR
  you(["your program"]):::you
  f0["<b>Kafka.__init__()</b><br/>new Kafka"]:::io
  f1["<b>Kafka._run()</b><br/>every message handed on"]:::io
  f2["<b>Mqtt.__init__()</b><br/>new Mqtt"]:::io
  f3["<b>Mqtt._connected()</b><br/>streams ordered from the broker"]:::io
  f4["<b>Mqtt._disconnected()</b><br/>end of the connection noticed"]:::io
  f5["<b>Mqtt._got()</b><br/>message handed on with its time of<br/>receipt"]:::io
  f6["<b>Mqtt.start()</b><br/>client started"]:::io
  f7["<b>Mqtt.stop()</b><br/>client stopped"]:::io
  f8["<b>SteadyClock.__call__()</b><br/>time of receipt, unix s"]:::io
  f9["<b>SteadyClock.of()</b><br/>the socket's own time, as unix s"]:::io
  f10["<b>WebSocket.__init__()</b><br/>new WebSocket"]:::io
  f11["<b>WebSocket._all()</b><br/>one task per address, all ended"]:::io
  f12["<b>WebSocket._one()</b><br/>messages handed on with their time<br/>of receipt"]:::io
  f13["<b>WebSocket._run()</b><br/>all addresses served"]:::io
  f14["<b>WebSocket.name()</b><br/>address without login and token"]:::io
  f15["<b>WebSocket.stop()</b><br/>tasks cancelled"]:::io
  f16["<b>Service.__enter__()</b><br/>service started"]:::io
  f17["<b>Service.__exit__()</b><br/>service closed"]:::io
  f18["<b>Service.push()</b><br/>own message put into the queue"]:::io
  f19["<b>Collector._guard()</b><br/>thread has ended, no error"]:::io
  f20["<b>Collector.start()</b><br/>receiving thread started"]:::io
  f21["<b>Service._put()</b><br/>6138 waiting, 0 lost"]:::io
  f22["<b>Service._one()</b><br/>1 message, answered"]:::io
  f23["<b>Service.close()</b><br/>everything answered, threads ended"]:::io
  you --> f0
  you --> f2
  you --> f8
  you --> f10
  you --> f16
  you --> f17
  you --> f18
  f1 --> f8
  f1 --> f21
  f5 --> f9
  f5 --> f21
  f6 -. thread .-> f3
  f6 -. thread .-> f4
  f6 -. thread .-> f5
  f10 --> f14
  f12 --> f8
  f12 --> f21
  f13 --> f11
  f13 --> f12
  f17 --> f23
  f18 --> f21
  f19 --> f1
  f19 --> f13
  f20 -. thread .-> f19
  f23 --> f7
  f23 --> f15
  classDef io fill:#e9edf2,stroke:#5b6b7d,color:#1b1f24
  classDef hub fill:#ebe5fb,stroke:#6d4bc4,color:#1b1f24
  classDef own fill:#dff3e8,stroke:#1f8a5b,color:#1b1f24
  classDef remote fill:#fdeedc,stroke:#c26a12,color:#1b1f24
  classDef fusion fill:#fde5ea,stroke:#b83250,color:#1b1f24
  classDef map fill:#e4f0fd,stroke:#2a6fb8,color:#1b1f24
  classDef you fill:#ffffff,stroke:#1b1f24,color:#1b1f24
```

<details>
<summary>The 24 functions of this chart</summary>

| Function | What it does | Result in the example |
|---|---|---|
| [`Kafka.__init__`](../tuahub/collectors.py#L196) | Takes servers and topics. | new Kafka |
| [`Kafka._run`](../tuahub/collectors.py#L200) | Fetches messages until it is stopped. | every message handed on |
| [`Mqtt.__init__`](../tuahub/collectors.py#L144) | Takes host, topics and login. | new Mqtt |
| [`Mqtt._connected`](../tuahub/collectors.py#L166) | Subscribes, also after a break. | streams ordered from the broker |
| [`Mqtt._disconnected`](../tuahub/collectors.py#L172) | Writes a warning. | end of the connection noticed |
| [`Mqtt._got`](../tuahub/collectors.py#L176) | Hands over a message with its time of receipt. Skips messages the broker had kept from before. | message handed on with its time of receipt |
| [`Mqtt.start`](../tuahub/collectors.py#L150) | Connects and starts receiving. | client started |
| [`Mqtt.stop`](../tuahub/collectors.py#L180) | Disconnects. | client stopped |
| [`SteadyClock.__call__`](../tuahub/collectors.py#L42) | Time now. | time of receipt, unix s |
| [`SteadyClock.of`](../tuahub/collectors.py#L45) | Turns a reading of the monotonic clock into this time. | the socket's own time, as unix s |
| [`WebSocket.__init__`](../tuahub/collectors.py#L94) | Takes addresses, decoders and a first message to send. | new WebSocket |
| [`WebSocket._all`](../tuahub/collectors.py#L107) | Keeps all connections open until it is stopped. | one task per address, all ended |
| [`WebSocket._one`](../tuahub/collectors.py#L117) | One connection: receive, note the time, hand over. | messages handed on with their time of receipt |
| [`WebSocket._run`](../tuahub/collectors.py#L104) | Starts all connections. | all addresses served |
| [`WebSocket.name`](../tuahub/collectors.py#L100) | Address without user and query, because those may hold secrets. | address without login and token |
| [`WebSocket.stop`](../tuahub/collectors.py#L131) | Ends all connections. | tasks cancelled |
| [`Service.__enter__`](../tuahub/service.py#L66) | Start, for use with `with`. | service started |
| [`Service.__exit__`](../tuahub/service.py#L69) | Close, for use with `with`. | service closed |
| [`Service.push`](../tuahub/service.py#L78) | Adds a message of an own program. | own message put into the queue |
| [`Collector._guard`](../tuahub/collectors.py#L76) | Notes an error, so that the service can report it. | thread has ended, no error |
| [`Collector.start`](../tuahub/collectors.py#L62) | Starts the thread. | receiving thread started |
| [`Service._put`](../tuahub/service.py#L82) | Puts a message in the queue. If it is full, the oldest is dropped and counted. | 6138 waiting, 0 lost |
| [`Service._one`](../tuahub/service.py#L109) | Decodes, checks, records and corrects one message. | 1 message, answered |
| [`Service.close`](../tuahub/service.py#L50) | Stops everything and reports the first error. | everything answered, threads ended |

</details>

### Chart 16. What you call yourself: tyre slip and calibration

The hub does not call these. `fit_slip` in `evaluation/calibration.py` learns one number per car, κ. `ReferenceSpeed` then makes a reference speed from the wheels and the accelerometer: the wheel speed is wrong by up to 0.16 m/s, the anchor by at most 0.001 m/s. `fit_pair` and `calibrate_std` in the same file set up a new pair of sensors from a recording.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 16, "rankSpacing": 44, "padding": 8, "wrappingWidth": 400}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart LR
  you(["your program"]):::you
  f0["<b>run_filter()</b><br/>736 samples"]:::own
  f1["<b>run_filter_pair()</b><br/>736 samples"]:::own
  f2["<b>AlignmentTracker.run()</b><br/>736 answers, last<br/>+99.5 ms ± 1.7 ms"]:::own
  f3["<b>OffsetFilter.run()</b><br/>736 estimates, last +100.0 ms"]:::own
  f4["<b>_blocks()</b><br/>749 blocks"]:::own
  f5["<b>SignalBuffer._compact()</b><br/>101 samples kept"]:::own
  f6["<b>SignalBuffer.mean_and_slope()</b><br/>mean 26.79, slope -1.04"]:::own
  f7["<b>integral()</b><br/>3000 samples with running integral"]:::own
  f8["<b>ReferenceSpeed.__init__()</b><br/>new ReferenceSpeed"]:::own
  f9["<b>ReferenceSpeed._drain()</b><br/>1 ready, 27.82 m/s"]:::own
  f10["<b>ReferenceSpeed.push_accel()</b><br/>1 ready, 27.13 m/s"]:::own
  f11["<b>ReferenceSpeed.push_wheel()</b><br/>0 ready"]:::own
  f12["<b>SlipCorrector.__init__()</b><br/>new SlipCorrector"]:::own
  f13["<b>SlipCorrector._drain()</b><br/>1 ready, 25.51 m/s"]:::own
  f14["<b>SlipCorrector.push_accel()</b><br/>1 ready, 27.45 m/s"]:::own
  f15["<b>SlipCorrector.push_wheel()</b><br/>0 ready"]:::own
  f16["<b>box_mean()</b><br/>2960 means"]:::own
  you --> f2
  you --> f3
  you --> f8
  you --> f10
  you --> f11
  you --> f16
  f2 --> f1
  f2 --> f4
  f2 --> f7
  f3 --> f0
  f3 --> f4
  f3 --> f7
  f8 --> f12
  f9 --> f6
  f10 --> f9
  f10 --> f14
  f11 --> f9
  f11 --> f15
  f13 --> f6
  f14 --> f13
  f15 --> f13
  f16 --> f7
  classDef io fill:#e9edf2,stroke:#5b6b7d,color:#1b1f24
  classDef hub fill:#ebe5fb,stroke:#6d4bc4,color:#1b1f24
  classDef own fill:#dff3e8,stroke:#1f8a5b,color:#1b1f24
  classDef remote fill:#fdeedc,stroke:#c26a12,color:#1b1f24
  classDef fusion fill:#fde5ea,stroke:#b83250,color:#1b1f24
  classDef map fill:#e4f0fd,stroke:#2a6fb8,color:#1b1f24
  classDef you fill:#ffffff,stroke:#1b1f24,color:#1b1f24
```

<details>
<summary>The 17 functions of this chart</summary>

| Function | What it does | Result in the example |
|---|---|---|
| [`run_filter`](../tuahub/onboard/_kernels.py#L240) | One filter over a whole recording. | 736 samples |
| [`run_filter_pair`](../tuahub/onboard/_kernels.py#L274) | Both filters and the alarm over a whole recording. | 736 samples |
| [`AlignmentTracker.run`](../tuahub/onboard/alignment_tracker.py#L203) | A whole recording at once. | 736 answers, last +99.5 ms ± 1.7 ms |
| [`OffsetFilter.run`](../tuahub/onboard/offset_filter.py#L187) | A whole recording at once. | 736 estimates, last +100.0 ms |
| [`_blocks`](../tuahub/onboard/offset_filter.py#L205) | Averages samples into blocks, the same way as the live form. | 749 blocks |
| [`SignalBuffer._compact`](../tuahub/onboard/signal_buffer.py#L56) | Throws away what is too old. If the signal is faster than expected, it doubles the memory. | 101 samples kept |
| [`SignalBuffer.mean_and_slope`](../tuahub/onboard/signal_buffer.py#L75) | Mean of the signal over a time span around a moment, and its slope. | mean 26.79, slope -1.04 |
| [`integral`](../tuahub/onboard/signal_buffer.py#L80) | Cleans a recorded signal and adds its running integral. | 3000 samples with running integral |
| [`ReferenceSpeed.__init__`](../tuahub/onboard/wheel_slip.py#L82) | Takes the slip model and the time that separates slow from fast (3 s). | new ReferenceSpeed |
| [`ReferenceSpeed._drain`](../tuahub/onboard/wheel_slip.py#L112) | Gives out finished reference speeds. | 1 ready, 27.82 m/s |
| [`ReferenceSpeed.push_accel`](../tuahub/onboard/wheel_slip.py#L100) | Adds a sample of the forward acceleration. | 1 ready, 27.13 m/s |
| [`ReferenceSpeed.push_wheel`](../tuahub/onboard/wheel_slip.py#L95) | Adds a sample of the wheel speed. | 0 ready |
| [`SlipCorrector.__init__`](../tuahub/onboard/wheel_slip.py#L48) | Takes the slip model. | new SlipCorrector |
| [`SlipCorrector._drain`](../tuahub/onboard/wheel_slip.py#L61) | Gives out corrected speeds once the acceleration around them is known. | 1 ready, 25.51 m/s |
| [`SlipCorrector.push_accel`](../tuahub/onboard/wheel_slip.py#L53) | Adds a sample of the forward acceleration. | 1 ready, 27.45 m/s |
| [`SlipCorrector.push_wheel`](../tuahub/onboard/wheel_slip.py#L57) | Adds a sample of the wheel speed. | 0 ready |
| [`box_mean`](../tuahub/onboard/wheel_slip.py#L27) | Mean of a recorded signal around given times. | 2960 means |

</details>

### Chart 17. Only for whole recordings, studies and tests

No live message needs these.

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 16, "rankSpacing": 44, "padding": 8, "wrappingWidth": 400}, "themeVariables": {"fontSize": "14px"}}}%%
flowchart LR
  you(["your program"]):::you
  f0["<b>OffsetFilter.noise_scale()</b><br/>1.3"]:::own
  f1["<b>OffsetFilter.push_reference()</b><br/>0 estimates"]:::own
  f2["<b>StampMonitor.flush()</b><br/>4 reports"]:::own
  f3["<b>StampMonitor.run()</b><br/>750 reports"]:::own
  f4["<b>ReferenceSpeed.delay_s()</b><br/>1.65 s behind"]:::own
  f5["<b>ReferenceSpeed.run()</b><br/>2842 reference speeds"]:::own
  f6["<b>SlipModel.correct()</b><br/>3000 speeds without slip"]:::own
  f7["<b>ArrivalMonitor.delay()</b><br/>+50.0 ms ± 3.0 ms"]:::remote
  f8["<b>SharedObjectClock.correct_position()</b><br/>moved to (59.22, 10.35) m"]:::remote
  f9["<b>AlignmentTracker.run()</b><br/>736 answers, last<br/>+99.5 ms ± 1.7 ms"]:::own
  f10["<b>RemoteClock.__init__()</b><br/>new RemoteClock"]:::remote
  f11["<b>ArrivalMonitor.push()</b><br/>1 report, best stamp - arrival<br/>-20.5 ms"]:::remote
  f12["<b>OffsetFilter.push_remote()</b><br/>blocks waiting for the reference:<br/>3"]:::own
  you --> f0
  you --> f1
  you --> f4
  you --> f5
  you --> f7
  you --> f8
  you --> f9
  you --> f11
  f3 --> f2
  f5 --> f6
  f9 --> f3
  classDef io fill:#e9edf2,stroke:#5b6b7d,color:#1b1f24
  classDef hub fill:#ebe5fb,stroke:#6d4bc4,color:#1b1f24
  classDef own fill:#dff3e8,stroke:#1f8a5b,color:#1b1f24
  classDef remote fill:#fdeedc,stroke:#c26a12,color:#1b1f24
  classDef fusion fill:#fde5ea,stroke:#b83250,color:#1b1f24
  classDef map fill:#e4f0fd,stroke:#2a6fb8,color:#1b1f24
  classDef you fill:#ffffff,stroke:#1b1f24,color:#1b1f24
```

<details>
<summary>The 13 functions of this chart</summary>

| Function | What it does | Result in the example |
|---|---|---|
| [`OffsetFilter.noise_scale`](../tuahub/onboard/offset_filter.py#L182) | How noisy this recording is, compared with the model. | 1.3 |
| [`OffsetFilter.push_reference`](../tuahub/onboard/offset_filter.py#L104) | Adds a sample of the car's own motion. In live use `AlignmentTracker` writes to the shared buffer instead. | 0 estimates |
| [`StampMonitor.flush`](../tuahub/onboard/stamp_monitor.py#L192) | Gives out all verdicts still held back. | 4 reports |
| [`StampMonitor.run`](../tuahub/onboard/stamp_monitor.py#L196) | A whole recording at once. | 750 reports |
| [`ReferenceSpeed.delay_s`](../tuahub/onboard/wheel_slip.py#L91) | How far its output stays behind. That delays the offset estimate, not the fused data. | 1.65 s behind |
| [`ReferenceSpeed.run`](../tuahub/onboard/wheel_slip.py#L123) | A whole recording at once. | 2842 reference speeds |
| [`SlipModel.correct`](../tuahub/onboard/wheel_slip.py#L39) | Road speed from recorded wheel speed and acceleration. | 3000 speeds without slip |
| [`ArrivalMonitor.delay`](../tuahub/remote/arrival_monitor.py#L115) | Smallest arrival minus stamp. Used only if `AlignmentTracker` gets this monitor *and* a delay, as in `tests/test_remote.py`. | +50.0 ms ± 3.0 ms |
| [`SharedObjectClock.correct_position`](../tuahub/remote/shared_objects.py#L233) | Corrected position of an object that only the sender sees. The hub uses the form for many objects, `SharedObjectClock.correct_positions`. | moved to (59.22, 10.35) m |
| [`AlignmentTracker.run`](../tuahub/onboard/alignment_tracker.py#L203) | A whole recording at once. | 736 answers, last +99.5 ms ± 1.7 ms |
| [`RemoteClock.__init__`](../tuahub/remote/remote_clock.py#L62) | Takes the smallest delay as (mean, std) and, if there is one, a motion model. An error in the smallest delay goes straight into the offset. | new RemoteClock |
| [`ArrivalMonitor.push`](../tuahub/remote/arrival_monitor.py#L132) | Adds a message and returns the verdicts that are final. | 1 report, best stamp - arrival -20.5 ms |
| [`OffsetFilter.push_remote`](../tuahub/onboard/offset_filter.py#L109) | Adds a sample of the other sensor. Also takes its jitter, possible clock steps and the smallest possible offset. | blocks waiting for the reference: 3 |

</details>

## 5. What is new, and what is not

This is the short form. Evidence, weak points and the search for earlier work are in the linked documents. That search was limited, and the closest papers were read only as abstracts, so read them in full before you submit anything.

| Contribution | In the code | Evidence so far | Weak point |
|---|---|---|---|
| **Tyre slip looks like a clock error** that grows with speed (κ·v, about 70 ms on the motorway). One number per car and an accelerometer remove most of it ([01](01_challenges_and_contribution.md)) | `SlipModel`, `ReferenceSpeed` | Error of a window search 57.0 → 16.4 ms, only by correcting the reference. Same size on two cars | The first control test failed on the second car; the better tests were designed afterwards |
| **Stamps, arrival times and motion in one filter.** Doubtful events stay open as probabilities ([03](03_timing_uncertainty.md)) | `StampMonitor`, `AlignmentTracker` | Camera error after a 100 ms step: 28 ms with the motion alone, 4.6 ms with all three | The faults are simulated, the signals are real |
| **Shared objects separate clock, network and position**, together with arrival times ([06](06_second_witness.md)) | `SharedObjectClock`, `LateMessageClock` | All 10 rules that were fixed beforehand passed | No real V2X data yet |
| **The content decides the evidence, the source decides the trust.** Own sensors are corrected first ([07](07_hub.md)) | `Hub`, `NetworkPath` | Own clock 60 ms off: error of *others* 41 ms if unchecked, 4.6 ms if checked | More a design rule with numbers than a new method |

**Do not claim as new:** Kalman filters on a grid of delays, e-detectors, filters that carry a common error along, or estimating clock *and* position from shared targets (Bu, Kirubarajan and Zhou 2021 and 2023). **Not shown:** less computing time than windows, a gain on LiDAR or radar, or a clear gain in metres for hidden objects (2 to 4 cm in the real scenes).

**Where it breaks:** if only one sender gets a slow network, `NetworkPath` blames its clock (53 → 88 ms). After an event, the hub is too sure of itself: 62 to 66 % of the errors lie within two standard deviations instead of 95 %.

## 6. What never ran

234 functions are in the package, 228 of them ran and are in the charts. These 6 did not:

| Function | Why |
|---|---|
| [`Collector._run`](../tuahub/collectors.py#L83) | empty in the base class; every collector has its own |
| [`Mqtt.join`](../tuahub/collectors.py#L185) | empty, the MQTT library ends its own thread |
| [`_iso_to_unix`](../tuahub/decoders.py#L25) | only for stamps written as text (ISO 8601) |
| [`njit`](../tuahub/onboard/_kernels.py#L17) | stand-in if `numba` is not installed |
| [`OffsetFilter.copy_state`](../tuahub/onboard/offset_filter.py#L170) | only if the motion alone raises an alarm; here the stamps were faster |
| [`StampMonitor._raw`](../tuahub/onboard/stamp_monitor.py#L264) | only for senders without a rhythm |

## 7. Make this page again

The first command traces the drive (some minutes), the second writes this page. It stops if a function that ran is in no chart.

```powershell
python -m evaluation.explain
```

```powershell
python -m evaluation.explain_pages
```
