"""Turns the traced drive into flow charts: every function that ran, what it does and what it returned.

    python -m evaluation.explain            first: traces the drive
    python -m evaluation.explain_pages      then: writes docs/09_how_tua_works.md and .html, a few seconds

The arrows are the calls that were really seen. The definitions come from ``logs/describe_modules/01_modules.md``. The script stops with an
error if a function that ran is missing in the charts, so the charts cannot fall behind the code without notice.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
import json
from pathlib import Path
import re

HOME = Path(__file__).resolve().parents[1]
DOC = HOME / "docs" / "09_how_tua_works"
TRACE = json.loads((HOME / "logs" / "archify" / "trace.json").read_text(encoding="utf-8"))
RAN, STEPS = TRACE["functions"], TRACE["steps"]
TRUTH = {(r["source"], r["when"]): r for r in TRACE["truth"]}
JUMP = "camera, first message after its clock jumped"

INNER = {  # functions inside of other functions: 01_modules.md does not list them
    "decoders:cam_json.decode": "Reads one V2X vehicle message (CAM).", "decoders:cpm_json.decode": "Reads one V2X object message (CPM).",
    "remote/remote_clock:RemoteClock.now.seen": "Does an explanation agree with the motion?", "remote/remote_clock:RemoteClock.now.joined": "Joins an explanation with the motion estimate.",
}
LAYERS = {  # colour of a box: fill, border
    "io": ("Receive and decode", "#e9edf2", "#5b6b7d"), "hub": ("Hub: chooses the method", "#ebe5fb", "#6d4bc4"), "own": ("Own sensors", "#dff3e8", "#1f8a5b"),
    "remote": ("Other vehicles", "#fdeedc", "#c26a12"), "fusion": ("Fusion", "#fde5ea", "#b83250"), "map": ("Messages and own position", "#e4f0fd", "#2a6fb8"),
}


def layer(name):
    m = name.split(":")[0]
    return "own" if m.startswith("onboard/") else "remote" if m.startswith("remote/") else {"hub": "hub", "object_fusion": "fusion", "ego_pose": "map", "messages": "map"}.get(m, "io")


def n(short):
    """Full name of a function, from its class and name."""
    hits = [k for k in RAN if k.split(":")[1] == short]
    if len(hits) != 1:
        raise KeyError(f"{short}: {hits}")
    return hits[0]


# ---- the charts ------------------------------------------------------------------------------------------------------
@dataclass
class Chart:
    key: str
    title: str
    text: str
    walks: list = field(default_factory=list)  # (followed message, functions to start at, functions not to open)
    also: list = field(default_factory=list)  # functions outside of the followed messages, joined by who called them
    direction: str = "LR"


of = lambda part, *without: [k.split(":")[1] for k, f in RAN.items() if f["part"] == part and k.split(":")[1] not in without]
OFFSET_FILTER = ["OffsetFilter.push_remote"]
CHARTS = [
    Chart("in", "Bytes come in, answers go out",
          "`Service` runs the hub in a thread of its own. Collectors put raw messages into its queue, and every answer goes to your function. Here the messages come from a recording. "
          "**The time of receipt is part of the raw message**: it is noted before anything is decoded, because it is a measurement.",
          also=["Recorder.__init__", "Recorder.write", "Recorder.close", "Replay.__init__", "Replay._run", "Collector.__init__", "Collector.start", "Collector._guard", "Collector.stop", "Collector.join",
                "SteadyClock.__init__", "Service.__init__", "Service.start", "Service._guard", "Service._put", "Service._one", "Service.join", "Service.close"]),
    Chart("decode", "One decoder per kind of message",
          "Each stream has one decoder. They all return the same `Message`: who sent it, its stamp, the time of receipt, and a value or a list of objects. `validate` refuses numbers that cannot be right.",
          [("station", ["cpm_json.decode", "validate"], []), ("car", ["Fields.__call__"], []), ("gyro", ["unpack"], [])],
          ["Fields.__init__", "LocalFrame.__init__", "cpm_json", "cam_json", "cam_json.decode", "unwrap_cam_time", "pack"]),
    Chart("hub", "The hub chooses the method",
          "The **content** of a message decides which evidence it carries: a speed or turn rate goes to `_by_motion`, objects go to `_by_objects`, and a bare stamp goes to `_by_arrival`. "
          "The **source** decides how far that is trusted. The three branches continue in charts {camera}, {station} and {car}.",
          [("station", ["Hub.push"], ["Hub._by_objects", "Hub._to_world"]), ("camera/objects", ["Hub.push"], ["Hub._by_motion", "Hub._to_world"]), ("car", ["Hub.push"], ["Hub._by_arrival"])],
          ["Hub.__init__", "Source.__post_init__", "_SourceClock.__init__", "Hub._start", "Hub._reference", "Hub._remove_inactive", "warm_up"]),
    Chart("objects", "Own position and own objects: the witnesses",
          "Everything the own sensors see goes on one map. These objects later decide whether another vehicle's clock is right. Own sensors are checked **first**; otherwise their error would be blamed on everybody else.",
          [("pose", ["EgoPoseHistory.push"], []), ("camera/objects", ["Hub._to_world", "Hub._store_objects"], [])], ["EgoPoseHistory.__init__", "EgoObjectTracks.__init__"]),
    Chart("camera", "Own camera, a normal message",
          "Two kinds of evidence. The **rhythm** of the stamps (`StampMonitor`) says whether the clock jumped since the last message. The **motion** (`AlignmentTracker`) says how far it is off in total. "
          "`now()` joins both. The camera clock is {camera_true}, the answer is {camera_said}.",
          [("camera", ["Hub._by_motion"], OFFSET_FILTER + ["Hub.spec", "Hub._to_world"])], ["AlignmentTracker.__init__", "StampMonitor.__init__", "StampMonitor._learn", "StampMonitor._explain"]),
    Chart("filter", "The clock filter: how far is the clock off?",
          "`OffsetFilter` keeps a probability for every possible clock error, in cells of 40 ms. A gyro message completes a block of camera samples, and `bayes_step` asks in every cell: "
          "if the clock were off by this much, would the camera's turn rate fit the gyro's? There is no window and no correlation.",
          [("gyro, completes a camera block", ["AlignmentTracker.push_reference"], []), ("camera", ["OffsetFilter.push_remote"], [])],
          ["OffsetFilter.__init__", "OffsetFilter.reset", "OffsetFilter._lock", "init_cells", "shift_cells", "SignalBuffer.__init__"]),
    Chart("jump", "The camera clock jumps: the first message after it",
          "At 20 s the camera clock jumps by another 80 ms. The stamp says 20.200 s, the rhythm expected 20.120 s, and the message arrived on time. `_branch` therefore keeps several stories open. "
          "One message cannot tell a single bad stamp from a clock step, but in both stories this stamp is 80 ms too far ahead. So **this very message** is already answered with {jump_said}; the truth is {jump_true}. The next messages decide which story is true.",
          [(JUMP, ["StampMonitor.push", "AlignmentTracker.now"], [])]),
    Chart("station", "Another vehicle or a roadside unit that sends objects",
          "The station and the own car see the same objects. If they lie in a different place, there are three possible reasons: the clock, the network or the position of the station. `SharedObjectClock` keeps an explanation for each. "
          "A clock error moves only what is driving, a position error moves everything. The clock is {station_true}, the answer is {station_said}.",
          [("station", ["Hub._by_objects"], ["Hub._to_world"]), ("station after its clock jumped", ["Hub.cause"], [])], ["SharedObjectClock.__init__"]),
    Chart("car", "A sender with a bare time stamp",
          "Here only the times are left. No message arrives before it was sent, so the fastest message so far limits the clock error (`causal_offset`). After a jump the open question is: did the clock go back, or did the network get slower? "
          "`NetworkPath` asks the other senders on the same network. The clock is {car_true} after its jump, the answer is {car_said}: right, but far less exact than with objects.",
          [("car after its clock jumped", ["Hub._by_arrival"], [])], ["RemoteClock.__init__", "ArrivalMonitor.__init__", "NetworkPath.forget"]),
    Chart("truck", "A sender that also reports its speed",
          "The own radar measures the speed of the truck, and the truck reports its speed itself. Both curves have the same shape, shifted by the clock error. `RemoteClock` weighs this motion estimate against the arrival times. "
          "The clock is {truck_true}, the answer is {truck_said}.",
          [("truck", ["Hub._by_arrival"], ["ArrivalMonitor.push", "OffsetFilter.push_remote", "Hub._observe_path", "causal_offset", "AlignmentTracker._pair"]), ("radar", ["RemoteClock.push_reference"], ["AlignmentTracker.push_reference"])]),
    Chart("bus", "Messages that are seconds late",
          "The stamp of the bus is 2.5 s old. Either the message was slow, or the clock is behind. `StampInterpretation` looks where the moving objects were at both times. They fit the older time, so the message was slow and the clock is right. "
          "The answer is {bus_said}, the truth is {bus_true}. This option (`late`) is off unless you set it.",
          [("bus", ["Hub._to_time_scale", "Hub._by_objects"], ["Hub._to_world", "SharedObjectClock._branch", "SharedObjectClock._update_from_objects", "SharedObjectClock._prune", "SharedObjectClock.now", "SharedObjectClock.correct_positions", "SharedObjectClock._known", "EgoObjectTracks.at"])],
          ["LateMessageClock.__init__", "StampInterpretation.__init__"]),
    Chart("fusion", "Fusing one object, late messages included",
          "The hub does not fuse. Your program hands its answers to `ObjectFuser`, which puts each measurement in at its corrected capture time and calculates everything after it again. The clock error counts as **one common error per sender**, "
          "not as fresh noise in every message. The object in this example is seen only by the station: {hidden_raw} m wrong as sent, {hidden} m after correction and fusion.",
          [("station", ["ObjectFuser.add", "ObjectFuser.predict", "ObjectFuser.ready"], [])], ["ObjectFuser.__init__", "DelayedFuser.__init__"]),
    Chart("sockets", "Real sockets: MQTT, WebSocket and Kafka",
          "The same hub behind real connections on one computer, with small test servers. One message each: {mqtt}; {websocket}. Kafka: {kafka}. "
          "With one message, only its time of receipt is known, so the uncertainty is large. These numbers change a little from run to run.",
          also=[*of("sockets", "cam_json", "cam_json.decode", "pack", "unwrap_cam_time"), "Collector._guard", "Collector.start", "Service._put", "Service._one", "Service.close"]),
    Chart("hand", "What you call yourself: tyre slip and calibration",
          "The hub does not call these. `fit_slip` in `evaluation/calibration.py` learns one number per car, κ. `ReferenceSpeed` then makes a reference speed from the wheels and the accelerometer: the wheel speed is wrong by up to {wheel} m/s, the anchor by at most {anchor} m/s. "
          "`fit_pair` and `calibrate_std` in the same file set up a new pair of sensors from a recording.",
          also=of("you")),
    Chart("rest", "Only for whole recordings, studies and tests", "No live message needs these.", also=[*of("recordings"), "AlignmentTracker.run", "RemoteClock.__init__", "ArrivalMonitor.push", "OffsetFilter.push_remote"]),
]


OUTSIDE = {  # started by a thread or by a library, not by your program
    "collectors:Collector._guard": "collectors:Collector.start", "service:Service._guard": "service:Service.start", **{f"collectors:Mqtt.{f}": "collectors:Mqtt.start" for f in ("_connected", "_disconnected", "_got")},
}
LATER = set(OUTSIDE.items())


def graph(c):
    """Boxes and arrows of a chart: {function: result}, {(from, to)}, functions that are opened in another chart."""
    boxes, arrows, closed = {}, set(), set()
    for message, roots, stop in c.walks:
        roots, stop = {n(r) for r in roots}, {n(s) for s in stop}
        path = []
        for depth, name, result in STEPS[message]:
            while path and path[-1][0] >= depth:
                path.pop()
            parent = path[-1] if path else (0, "", False, False)  # depth, name, shown, closed
            shown = name in roots or (parent[2] and not parent[3])
            path.append((depth, name, shown, name in stop))
            if shown:
                boxes.setdefault(name, result)
                if name in stop:
                    closed.add(name)
                if parent[2]:
                    arrows.add((parent[1], name))
    walked = set(boxes)
    also = [n(a) for a in c.also]
    for a in also:
        boxes.setdefault(a, RAN[a]["result"])
    for b in boxes:
        for caller in RAN[b]["callers"]:
            if caller in boxes and (b not in walked or caller not in walked) and caller != b:
                arrows.add((caller, b))
            elif caller == "(you)" and b not in walked:  # called from outside of the package
                arrows.add((OUTSIDE.get(b, "(you)"), b))
    return boxes, arrows, closed - {a for a, _ in arrows}


def label(text, width=34):
    text = re.sub(r"(?<=[\d)]) (?=(m|s|ms|m/s|rad|bytes)\b)|(?<=±) | (?=±)|(?<==) | (?==)", "\u00a0", text)  # numbers stay with their unit
    words, lines = text.split(" "), [""]
    for w in words:
        if lines[-1] and len(lines[-1]) + len(w) + 1 > width:
            lines.append(w)
        else:
            lines[-1] = f"{lines[-1]} {w}".strip()
    if len(lines) > 3:
        lines = lines[:3]
        lines[-1] += " …"
    esc = lambda s: s.replace("&", "&amp;").replace('"', "#quot;").replace("<", "&lt;").replace(">", "&gt;").replace("{", "#123;").replace("}", "#125;")
    return "<br/>".join(esc(x) for x in lines)


INIT = '%%{init: {"flowchart": {"nodeSpacing": 16, "rankSpacing": 44, "padding": 8, "wrappingWidth": 400}, "themeVariables": {"fontSize": "14px"}}}%%'
styles = lambda: [f"  classDef {k} fill:{fill},stroke:{line},color:#1b1f24" for k, (_, fill, line) in LAYERS.items()] + ["  classDef you fill:#ffffff,stroke:#1b1f24,color:#1b1f24"]


def mermaid(c):
    boxes, arrows, closed = graph(c)
    key, home = {b: f"f{i}" for i, b in enumerate(boxes)}, where_opened()
    rows = [INIT, f"flowchart {c.direction}"]
    if any(a == "(you)" for a, _ in arrows):
        rows.append('  you(["your program"]):::you')
    for i, (b, result) in enumerate(boxes.items(), 1):
        more = f"<br/><i>→ chart {home[b]}</i>" if b in closed and home.get(b) and home[b] != number(c) else ""
        rows.append(f'  {key[b]}["<b>{b.split(":")[1]}()</b><br/>{label(result or "")}{more}"]:::{layer(b)}')
    for a, b in sorted(arrows, key=lambda x: (list(boxes).index(x[0]) if x[0] in boxes else -1, list(boxes).index(x[1]))):
        rows.append(f"  {key.get(a, 'you')} {'-. thread .->' if (b, a) in LATER else '-->'} {key[b]}")
    return "\n".join(rows + styles())


number = lambda c: CHARTS.index(c) + FIRST
FIRST = 3  # charts 1 and 2 are the overview and the classes


def where_opened():
    """The chart in which a function is shown with what it calls."""
    home = {}
    for c in CHARTS:
        boxes, arrows, closed = graph(c)
        for b in boxes:
            if b not in closed and any(a == b for a, _ in arrows):
                home.setdefault(b, number(c))
    return home


# ---- definitions and code --------------------------------------------------------------------------------------------
def definitions():
    """What each function and class does, in one line, from the notes on the modules."""
    text, out, classes, f, cls = (HOME / "logs/describe_modules/01_modules.md").read_text(encoding="utf-8"), dict(INNER), {}, None, ""
    for row in text.split("\n"):
        if m := re.match(r"### `tuahub/([\w/]+)\.py`", row):
            f, cls = m[1], ""
        elif row.startswith("## "):
            f = None
        elif f and (m := re.match(r"\*\*Class `(\w+)`\*\*.*?\(\[line \d+\]\([^)]*\)\)\. (.*)", row)):
            cls, classes[m[1]] = m[1] + ".", (f, m[2])
        elif f and row.startswith("**Functions"):
            cls = ""
        elif f and (m := re.match(r"\| `(\w+)` \| (.*?) \| \w+ \| \[", row)):
            out[f"{f}:{cls}{m[1]}"] = m[2]
    return out, classes


def functions_in_code():
    """Every function of the package with its line, and every class."""
    out, classes = {}, {}
    for p in sorted((HOME / "tuahub").rglob("*.py")):
        m = p.relative_to(HOME / "tuahub").with_suffix("").as_posix()

        def walk(node, before):
            for c in getattr(node, "body", []) + getattr(node, "handlers", []):
                if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    (classes if isinstance(c, ast.ClassDef) else out)[f"{m}:{before}{c.name}"] = c.lineno
                    walk(c, f"{before}{c.name}.")
                elif isinstance(c, (ast.Try, ast.ExceptHandler)):
                    walk(c, before)

        walk(ast.parse(p.read_text(encoding="utf-8")), "")
    return out, classes


WHAT, CLASSES = definitions()
CODE, CODE_CLASSES = functions_in_code()
link = lambda name: f"[`{name.split(':')[1]}`](../tuahub/{name.split(':')[0]}.py#L{(CODE | CODE_CLASSES)[name]})"
cell = lambda s: str(s).replace("|", "\\|").replace("<", "&lt;")


def table(c):
    boxes, _, closed = graph(c)
    rows = ["| Function | What it does | Result in the example |", "|---|---|---|"]
    return "\n".join(rows + [f"| {link(b)} | {cell(WHAT[b])} | {cell(r)} |" for b, r in boxes.items() if b not in closed])


# ---- overview, classes and text --------------------------------------------------------------------------------------
signed = lambda x: "0" if abs(x) < 0.5 else f"{x:+.0f}".replace("-", "−")
sign = lambda x: f"{signed(x)} ms"
said = lambda s, w="5 to 20 s": f"{signed(TRUTH[s, w]['answer_ms'])} ± {TRUTH[s, w]['std_ms']:.0f} ms"
true = lambda s, w="5 to 20 s": sign(TRUTH[s, w]["truth_ms"])


def overview():
    b = lambda k, title, text, style: f'  {k}["<b>{title}</b><br/>{text}"]:::{style}'
    rows = [INIT, "flowchart LR",
            b("raw", "Raw messages", "bytes + time of receipt", "io"), b("dec", "Decoder", "source, stamp,<br/>value or objects", "io"), b("hub", "Hub.push", "what does the message contain?", "hub"),
            b("ref", "Own reference", "gyro, radar, LiDAR, position:<br/>stamps are right", "map"),
            b("mot", "AlignmentTracker", f"own camera<br/>truth {true('camera')}<br/>answer {said('camera')}", "own"),
            b("obj", "SharedObjectClock", f"station that sends objects<br/>truth {true('station 7')}<br/>answer {said('station 7')}", "remote"),
            b("late", "LateMessageClock", f"bus, 2.5 s late<br/>truth {sign(0)}<br/>answer {said('bus 3')}", "remote"),
            b("arr", "RemoteClock", f"car with a bare stamp<br/>truth {true('car 12')}<br/>answer {said('car 12')}", "remote"),
            b("trk", "RemoteClock + motion", f"truck that reports its speed<br/>truth {true('truck 5')}<br/>answer {said('truck 5')}", "remote"),
            b("ali", "Aligned", "message on the clock of the car:<br/>offset, uncertainty, corrected objects", "hub"),
            b("fus", "ObjectFuser", f"hidden object<br/>{TRACE['hidden_object']['as_sent_m']:.2f} m wrong as sent<br/>{TRACE['hidden_object']['aligned_m']:.2f} m after fusion", "fusion"),
            "  raw --> dec --> hub", "  hub -- right stamps --> ref", "  hub -- turn rate --> mot", "  hub -- objects --> obj", "  hub -- objects, late --> late", "  hub -- only a stamp --> arr", "  hub -- speed --> trk",
            "  ref -. compared with .-> mot", "  mot -. checked objects are witnesses .-> obj", "  mot --> ali", "  obj --> ali", "  late --> ali", "  arr --> ali", "  trk --> ali", "  ali --> fus"]
    return "\n".join(rows + styles())


HOLDS = [("Service", "Hub"), ("Service", "SteadyClock"), ("Service", "Collector"), ("Hub", "_SourceClock"), ("Hub", "EgoPoseHistory"), ("Hub", "EgoObjectTracks"), ("Hub", "NetworkPath"), ("_SourceClock", "AlignmentTracker"), ("_SourceClock", "RemoteClock"), ("_SourceClock", "SharedObjectClock"),
         ("_SourceClock", "LateMessageClock"), ("_SourceClock", "StampInterpretation"), ("AlignmentTracker", "OffsetFilter"), ("AlignmentTracker", "StampMonitor"), ("StampMonitor", "_Hypothesis"), ("OffsetFilter", "SignalBuffer"), ("OffsetFilter", "PairModel"),
         ("RemoteClock", "ArrivalMonitor"), ("RemoteClock", "AlignmentTracker"), ("ReferenceSpeed", "SlipCorrector"), ("SlipCorrector", "SlipModel"), ("ReferenceSpeed", "SignalBuffer"), ("ObjectFuser", "DelayedFuser"), ("DelayedFuser", "_Event")]
GIVES = [("Collector", "Frame"), ("Fields", "Message"), ("Hub", "Aligned"), ("AlignmentTracker", "Alignment"), ("OffsetFilter", "OffsetEstimate"), ("StampMonitor", "StampReport"), ("SharedObjectClock", "SharedObjectEstimate")]
IS = [("Replay", "Collector"), ("Mqtt", "Collector"), ("WebSocket", "Collector"), ("Kafka", "Collector"), ("LateMessageClock", "SharedObjectClock"), ("Alignment", "OffsetEstimate")]
SHOWS = {"Service": "Service._one", "Hub": "Hub.push", "AlignmentTracker": "AlignmentTracker.now", "OffsetFilter": "OffsetFilter.estimate", "StampMonitor": "StampMonitor.push", "ArrivalMonitor": "ArrivalMonitor.push", "RemoteClock": "RemoteClock.now",
         "SharedObjectClock": "SharedObjectClock.now", "LateMessageClock": "LateMessageClock.push", "StampInterpretation": "StampInterpretation.update", "NetworkPath": "NetworkPath.clock_step_probability", "EgoObjectTracks": "EgoObjectTracks.push", "EgoPoseHistory": "EgoPoseHistory.world", "ObjectFuser": "ObjectFuser.predict", "DelayedFuser": "DelayedFuser.add",
         "Fields": "Fields.__call__", "LocalFrame": "LocalFrame.__call__", "ReferenceSpeed": "ReferenceSpeed.push_accel", "SlipCorrector": "SlipCorrector.push_accel", "SignalBuffer": "SignalBuffer.view", "PairModel": "PairModel.width_s",
         "Recorder": "Recorder.write", "Aligned": "Aligned.time"}


def result_at_14_s(name):
    """From the messages in the middle of the drive, like the results in the overview."""
    return next((r for m in ("camera", "gyro, completes a camera block", "station", "camera/objects", "car", "truck", "bus") for _, f, r in STEPS[m] if f == name), RAN[name]["result"])


def class_chart():
    names = {k.split(":")[1]: k for k in CODE_CLASSES}
    missing = set(names) - {x for pair in HOLDS + GIVES + IS for x in pair} - {"Source", "LocalFrame", "Recorder"}
    assert not missing, f"classes without a place in the chart: {missing}"
    rows = [INIT, "flowchart LR"]
    for c, k in names.items():
        rows.append(f'  {c}["<b>{c}</b>' + (f'<br/>{label(result_at_14_s(n(SHOWS[c])))}' if c in SHOWS else "") + f'"]:::{layer(k)}')
    rows += [f"  {a} --> {b}" for a, b in HOLDS] + [f"  {a} -. returns .-> {b}" for a, b in GIVES] + [f"  {b} == kind ==> {a}" for a, b in IS]
    rows += ["  Hub -->|settings| Source", "  Fields -.- LocalFrame", "  Recorder -. writes .-> Frame"]
    return "\n".join(rows + styles())


def values():
    after, hand = "25 to 30 s", TRACE["by_hand"]
    first = next(r for d, name, r in STEPS[JUMP] if name == n("Hub.push"))
    return dict(camera_true=f"{TRUTH['camera', '5 to 20 s']['truth_ms']:.0f} ms ahead", camera_said=said("camera"), jump_true=true("camera", after), jump_said=re.search(r"offset (.*? ms)", first)[1].replace("-", "−"),
                station_true=true("station 7"), station_said=said("station 7"), car_true=true("car 12", after), car_said=said("car 12", after), truck_true=true("truck 5"), truck_said=said("truck 5"),
                bus_true="0 ms", bus_said=said("bus 3"), hidden=f"{TRACE['hidden_object']['aligned_m']:.2f}", hidden_raw=f"{TRACE['hidden_object']['as_sent_m']:.2f}", mqtt=TRACE["sockets"]["mqtt"], websocket=TRACE["sockets"]["websocket"], kafka=TRACE["sockets"]["kafka"],
                wheel=f"{hand['wheel_error']:.2f}", anchor=f"{hand['anchor_error']:.3f}", **{c.key: number(c) for c in CHARTS if c.key in ("camera", "station", "car")})


LABEL = {  # sender: what it sends, what its answer rests on
    "camera": ("Own camera, turn rate", "motion, rhythm of the stamps, arrival"), "camera/objects": ("Own camera, objects", "same clock as its turn rate"), "station 7": ("Station 7, objects (V2X)", "shared objects, arrival"),
    "car 12": ("Car 12, only a stamp", "arrival"), "car 13": ("Car 13, only a stamp", "arrival"), "car 14": ("Car 14, only a stamp", "arrival"), "truck 5": ("Truck 5, its speed", "motion, arrival"), "bus 3": ("Bus 3, objects, 2.5 s late", "shared objects"),
}


def results():
    rows = ["| Sender | Answer rests on | True clock error, 5 to 20 s | Answer | True, 25 to 30 s | Answer |", "|---|---|---|---|---|---|"]
    a, b = "5 to 20 s", "25 to 30 s"
    return "\n".join(rows + [f"| {what} | {why} | {true(s, a)} | {said(s, a)} | {true(s, b)} | {said(s, b)} |" for s, (what, why) in LABEL.items()])


def page():
    ran, never = set(RAN), sorted(set(CODE) - set(RAN))
    shown = set().union(*(graph(c)[0] for c in CHARTS))
    assert ran == shown, f"not in any chart: {sorted(ran - shown)}"
    assert not ran - set(WHAT), f"no definition: {sorted(ran - set(WHAT))}"
    why = {"collectors:Collector._run": "empty in the base class; every collector has its own", "collectors:Mqtt.join": "empty, the MQTT library ends its own thread", "decoders:_iso_to_unix": "only for stamps written as text (ISO 8601)",
           "onboard/_kernels:njit": "stand-in if `numba` is not installed", "onboard/offset_filter:OffsetFilter.copy_state": "only if the motion alone raises an alarm; here the stamps were faster", "onboard/stamp_monitor:StampMonitor._raw": "only for senders without a rhythm"}
    assert set(never) == set(why), f"never ran: {never}"
    v, count = values(), sum(TRACE["messages"].values())
    _after, _truth = "25 to 30 s", TRUTH
    good = sum(1 for r in TRACE["truth"] if r["within_2_std"] >= 0.95)
    parts = ["""# How TUA works: one drive, every function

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
""", ("mermaid", overview()), f"""
## 3. An example drive, with the truth next to it

The drive is simulated and lasts 30 s, so the truth is known. {count:,} raw messages went in, {TRACE['answers']:,} were answered, and none was lost. At 20 s three clocks jump: the camera, station 7 and car 12.

{results()}

*Mean values. ± is the uncertainty that TUA reports itself (one standard deviation).* For {"every sender and period" if good == len(TRACE['truth']) else f"{good} of {len(TRACE['truth'])} senders and periods"}, at least 95 % of the answers lie within two reported standard deviations of the truth.

Three things to see here:

1. **More evidence, better answers.** With objects or motion the uncertainty is {min(r['std_ms'] for r in TRACE['truth']):.0f} to {max(r['std_ms'] for r in TRACE['truth'] if r['witness'] != 'arrival' or r['source'] == 'truck 5'):.0f} ms, with a bare stamp {min(r['std_ms'] for r in TRACE['truth'] if r['source'].startswith('car')):.0f} to {max(r['std_ms'] for r in TRACE['truth'] if r['source'].startswith('car')):.0f} ms. TUA says so instead of hiding it.
2. **Late is not the same as wrong.** The messages of the bus are 2.5 s late, but its clock is right, and TUA finds that.
3. **It names the cause.** Two seconds after the jumps, the hub says for station 7: clock {TRACE['causes']['station 7']['clock']:.0%}. For car 12, with nothing but stamps, it is less sure: clock {TRACE['causes']['car 12']['clock']:.0%}, network {TRACE['causes']['car 12']['network']:.0%}.

This one drive **explains** the method, it does not prove it. The tests with real movement are in documents [01](01_challenges_and_contribution.md) to [08](08_long_delays.md).

## 4. Every step, down to the last function

How to read the charts:

- A box is a function, and the line below its name is **what it returned** in the example.
- An arrow means "calls". Results go back the same way.
- "→ chart" means that the function is opened in another chart.
- Below each chart, a table says what every function does and links to its code.

Colours: {", ".join(f"{t.lower()} ({c})" for t, c in zip([v[0] for v in LAYERS.values()], ("grey", "purple", "green", "orange", "red", "blue")))}.

**Chart 2. All {len(CODE_CLASSES)} classes**, each with a result from the example if it has one. A plain arrow means "holds". A thick arrow leads from a base class to its subclass.
""", ("mermaid", class_chart()), ("details", "All classes and what they are for", "\n".join(["| Class | What it is |", "|---|---|"] + [f"| {link(k)} | {cell(CLASSES[k.split(':')[1]][1].split('. ')[0].rstrip('.'))}. |" for k in CODE_CLASSES]))]
    for c in CHARTS:
        parts += [f"\n### Chart {number(c)}. {c.title}\n\n{c.text.format(**v)}\n", ("mermaid", mermaid(c)), ("details", f"The {len(graph(c)[0]) - len(graph(c)[2])} functions of this chart", table(c))]
    parts.append(f"""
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

{len(CODE)} functions are in the package, {len(ran)} of them ran and are in the charts. These {len(never)} did not:

| Function | Why |
|---|---|
""" + "\n".join(f"| {link(f)} | {why[f]} |" for f in never) + """

## 7. Make this page again

The first command traces the drive (some minutes), the second writes this page. It stops if a function that ran is in no chart.

```powershell
python -m evaluation.explain
```

```powershell
python -m evaluation.explain_pages
```
""")
    return parts


def as_markdown(parts):
    out = []
    for p in parts:
        if isinstance(p, str):
            out.append(p)
        elif p[0] == "mermaid":
            out.append(f"\n```mermaid\n{p[1]}\n```\n")
        else:
            out.append(f"\n<details>\n<summary>{p[1]}</summary>\n\n{p[2]}\n\n</details>\n")
    return re.sub(r"\n{3,}", "\n\n", "".join(out))


STYLE = """
:root { color-scheme: light; --ink: #1b1f24; --soft: #5b6b7d; --line: #d8dee6; --paper: #fff; --shade: #f5f7f9; --mark: #5a3fb0; }
* { box-sizing: border-box; }
body { margin: 0; background: var(--paper); color: var(--ink); font: 16px/1.6 "Segoe UI", system-ui, sans-serif; }
main { max-width: 1180px; margin: 0 auto; padding: 40px 28px 96px; }
main > p, main > ul, main > ol { max-width: 78ch; }
h1 { font-size: 34px; line-height: 1.2; margin: 0 0 12px; } h2 { font-size: 25px; margin: 56px 0 12px; } h3 { font-size: 19px; margin: 44px 0 8px; }
a { color: var(--mark); } code { font: 0.9em Consolas, monospace; background: var(--shade); padding: 1px 4px; border-radius: 3px; }
td code { white-space: nowrap; } pre code { display: block; padding: 12px 14px; }
table { border-collapse: collapse; width: 100%; margin: 14px 0; font-size: 14.5px; } th, td { text-align: left; vertical-align: top; padding: 7px 10px; border-bottom: 1px solid var(--line); overflow-wrap: anywhere; } th { background: var(--shade); }
.chart { width: min(94vw, 1900px); margin-left: calc(50% - min(47vw, 950px)) !important; position: relative; border: 1px solid var(--line); border-radius: 6px; margin: 16px 0; padding-top: 40px; background: var(--paper); }
.chart .view { overflow: auto; max-height: 82vh; padding: 16px; } .chart pre { margin: 0; } .chart svg { display: block; }
.chart button { position: absolute; top: 8px; right: 20px; z-index: 1; font: 13px "Segoe UI", sans-serif; color: var(--ink); background: var(--paper); border: 1px solid var(--soft); border-radius: 4px; padding: 4px 10px; cursor: pointer; }
.chart button:focus-visible, summary:focus-visible, a:focus-visible { outline: 2px solid var(--mark); outline-offset: 2px; }
.fit svg { width: 100% !important; height: auto; } details { margin: 10px 0 24px; } summary { cursor: pointer; color: var(--mark); }
"""
SCRIPT = """
mermaid.initialize({ startOnLoad: false, theme: "neutral", flowchart: { useMaxWidth: false, htmlLabels: true }, maxTextSize: 200000, maxEdges: 1000 });
mermaid.run({ querySelector: ".mermaid" }).then(() => {
  document.querySelectorAll(".chart").forEach((c, k) => {
    const b = c.querySelector("button"), svg = c.querySelector("svg"), room = c.querySelector(".view").clientWidth - 32, width = svg.getBoundingClientRect().width;
    if (width <= room) { svg.style.margin = "0 auto"; b.remove(); return; }
    const flip = () => { b.textContent = c.classList.toggle("fit") ? "Real size" : "Fit to page"; };
    b.addEventListener("click", flip);
    if (k < 2 || room / width > 0.72) flip();  // the two overviews always start whole
  });
  document.body.dataset.ready = "yes";
});
"""


def as_html(parts):
    import markdown  # only for this page
    from html import escape
    md = lambda s: markdown.markdown(s, extensions=["tables", "fenced_code", "toc", "sane_lists"], extension_configs={"toc": {"slugify": lambda s, sep: re.sub(r"[^\w\- ]", "", s.lower()).strip().replace(" ", "-")}})
    out = []
    for p in parts:
        if isinstance(p, str):
            out.append(md(p))
        elif p[0] == "mermaid":
            out.append(f'<div class="chart"><button type="button">Fit to page</button><div class="view" tabindex="0"><pre class="mermaid">{escape(p[1])}</pre></div></div>')
        else:
            out.append(f"<details><summary>{p[1]}</summary>{md(p[2])}</details>")
    return f'<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>How TUA works</title><style>{STYLE}</style></head>\n<body><main>{"".join(out)}</main><script src="assets/mermaid.min.js"></script><script>{SCRIPT}</script></body></html>\n'


def main():
    parts = page()
    DOC.with_suffix(".md").write_text(as_markdown(parts), encoding="utf-8", newline="\n")
    DOC.with_suffix(".html").write_text(as_html(parts), encoding="utf-8", newline="\n")
    boxes = [len(graph(c)[0]) for c in CHARTS]
    print(f"{len(CHARTS) + FIRST - 1} charts, {len(RAN)} functions, {len(CODE_CLASSES)} classes; largest chart {max(boxes)} boxes: " + ", ".join(f"{c.key} {b}" for c, b in zip(CHARTS, boxes)))


if __name__ == "__main__":
    main()
