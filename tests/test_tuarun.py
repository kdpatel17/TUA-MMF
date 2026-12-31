"""Tests of ``tuarun``: input data, fusion, live runs, dataset runs, the observer, the texts and the server of the GUI."""
import http.client
import json
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest

from tuahub import Hub
from tuarun import batch, catalogue, collect_live, code_graph, drives, part_runner, report, server, text_rules
from tuarun.examples import examples
from tuarun.run import clocks, load, run

LINES = "\n".join(json.dumps(dict(source="car", arrival=0.1 * k + 0.05, stamp=0.1 * k + 0.02)) for k in range(100))


@pytest.fixture(scope="module")
def demo():
    load()
    return run(drives.demo(30.0))


# ---- input data ------------------------------------------------------------------------------------------------------
def test_json_and_csv_give_the_same_drive():
    a = drives.from_text(LINES)
    b = drives.from_text("source,arrival,stamp\n" + "\n".join(f"{m.source},{m.arrival},{m.stamp}" for m in a.rows))
    assert [(m.source, m.arrival, m.stamp) for m in a.rows] == [(m.source, m.arrival, m.stamp) for m in b.rows] and len(a.rows) == 100
    again = drives.from_text("\n".join(drives.to_json(m) for m in drives.demo(2.0).rows))
    for x, y in zip(drives.demo(2.0).rows, again.rows):
        assert x.source == y.source and x.stamp == y.stamp and (x.xy is None) == (y.xy is None)
        assert x.xy is None or np.allclose(x.xy, y.xy)


def test_messages_without_a_time_are_rejected():
    with pytest.raises(ValueError):
        drives.from_text('{"source": "car", "stamp": 1.0}')


# ---- a full drive ----------------------------------------------------------------------------------------------------
def test_tua_makes_time_and_position_better(demo):
    c = clocks(demo)
    assert c["camera"]["error_ms"] < 20 < 100 < c["camera"]["error_as_sent_ms"]
    assert abs(c["station 7"]["end_ms"] - c["station 7"]["end_truth_ms"]) < 20  # its clock changes during the drive
    a, b = demo.fused["with TUA"], demo.fused["stamps as sent"]
    assert a["mean_error_m"] < 0.5 * b["mean_error_m"] and a["found"] > 0.9


def test_report_is_json_with_sentences(demo):
    x = report.as_json(demo)
    json.dumps(x, allow_nan=False)
    assert {s["name"] for s in x["sources"]} == set(demo.answers) and x["map"]
    for text in [*x["text"], *(t for s in x["sources"] for t in s["text"])]:
        assert not [q for q in text_rules.examine(text.replace("CAUTION: ", "")) if "sentence has no" not in q], text


# ---- live ------------------------------------------------------------------------------------------------------------
def test_live_over_a_socket_and_the_recording_gives_the_same_answers(tmp_path):
    path = tmp_path / "live.tua"
    with collect_live(record=path) as r:
        states = list(r.updates(every=0.5, seconds=5))
    s = states[-1]
    assert not s["errors"] and s["lost"] == 0 and s["broken"] == 0 and s["messages"] > 500 and len(s["sources"]) >= 11
    live = {k: [x[:3] for x in v] for k, v in r._errors.items()}
    d = drives.from_recording(path)
    hub, again = Hub(d.sources), {}
    for m in d.rows:
        a = hub.push(m)
        if a is not None and a.witness != "reference":
            again.setdefault(m.source, []).append((m.arrival, a.offset, a.std))
    assert set(live) == set(again)
    for k, rows in live.items():
        np.testing.assert_allclose(np.array(again[k])[:len(rows)], np.array(rows), rtol=0, atol=1e-9, err_msg=k)


def test_live_settings_do_not_accept_a_password():
    spec = dict(type="mqtt", host="127.0.0.1", streams={"a": "message"}, password="x")
    with pytest.raises(ValueError, match="password_env"):
        collect_live(dict(collect=[spec]))


# ---- full datasets ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("dataset", ["comma2k19", "nuscenes"])
def test_dataset_run_writes_all_files(dataset, tmp_path, monkeypatch):
    try:
        names = batch.NAMES[dataset]()
    except FileNotFoundError:
        names = []
    if not names:
        pytest.skip("the dataset is not on this computer")
    monkeypatch.setattr(batch, "RUNS", tmp_path)
    seen = []
    folder = batch.run_dataset(dataset, (0.1,), limit=2, workers=2, tell=seen.append)
    x = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    assert x["drives"] == 2 and not x["failed"] and seen[-1]["done"] == 2 and not x["whole"]
    c = x["summary"]["100"]["clocks"]["fused pose" if dataset == "comma2k19" else "localisation"]
    assert c["error_ms"] < 30 < c["error_as_sent_ms"]
    assert {"clocks.csv", "summary.md"} <= {p.name for p in folder.iterdir()} and batch.runs()[0]["name"] == folder.name


# ---- texts -----------------------------------------------------------------------------------------------------------
def test_each_part_has_a_text():
    missing = []
    for m in catalogue.catalogue()["modules"]:
        if m["package"] == "tuahub" or m["text"] is None:
            missing += [m["key"]] if not m["text"] else []
            for c in m["classes"]:
                missing += [c["id"]] if not c["text"] else []
                missing += [f"{c['id']}.{x['name']}" for x in c["fields"] if not x["text"]]
            for f in [*m["functions"], *(f for c in m["classes"] for f in c["methods"])]:
                missing += [f["id"]] if not f["text"] else []
                missing += [f"{f['id']}({x['name']})" for x in f["inputs"] if not x["text"] and x["name"] not in ("self", "cls")]
    assert not missing


def test_no_text_is_for_a_part_that_does_not_exist():
    c, t = catalogue.catalogue(), catalogue.texts()
    classes = {k["id"] for m in c["modules"] for k in m["classes"]}
    functions = {f["id"] for m in c["modules"] for f in [*m["functions"], *(f for k in m["classes"] for f in k["methods"])]}
    assert not set(t["classes"]) - classes and not set(t["functions"]) - functions


def test_all_texts_follow_the_rules():
    assert [(k, x) for k, v in text_rules.all_texts().items() for x in text_rules.examine(v)] == []
    for bad in ("The clock has been corrected by the hub.", "Don't use it.", "This is one; this is two.", "Using this is easy.", "It should run", " ".join(["word"] * 30) + "."):
        assert text_rules.examine(bad), bad


# ---- methods and observer --------------------------------------------------------------------------------------------
def test_methods_on_one_source():
    d = drives.demo(20.0)
    s = {x["name"]: x for x in part_runner.sources(d)}
    assert "tracker" in s["camera"]["methods"] and "objects" in s["station 7"]["methods"] and not s["gyro"]["methods"] and "tracker" not in s["car 13"]["methods"]
    x = {m["id"]: m for m in part_runner.compare(d, "camera", ["hub", "tracker", "none"])["methods"]}
    assert x["hub"]["clock"]["error_ms"] < 30 and x["none"]["clock"]["offset_ms"] == 0
    assert abs(x["hub"]["clock"]["offset_ms"] - x["tracker"]["clock"]["offset_ms"]) < 1e-6  # the hub uses the same class for this source
    with pytest.raises(ValueError):
        part_runner.compare(d, "car 13", ["tracker"])


CASES = [("onboard/offset_filter:OffsetFilter.update", "selected"), ("messages:Aligned", "selected"), ("collectors:Recorder.write", "replay"), ("collectors:Mqtt", "sockets"), ("onboard/wheel_slip:ReferenceSpeed.push_wheel", "tools"),
         ("decoders:cpm_json", "example"), ("tuarun/object_map:ObjectMap", "selected"), ("onboard/_kernels:summarise", "selected"), ("hub:warm_up", "start"), ("onboard/offset_filter:OffsetFilter.copy_state", "small"),
         ("onboard/_kernels:run_filter_pair", "full_signal"), ("collectors:Collector._run", None)]


def test_observer_runs_each_type_of_part():
    with ThreadPoolExecutor(3) as pool:
        out = list(pool.map(lambda c: part_runner.observe(c[0], dict(name="demo", seconds=4)), CASES))
    for (target, used), x in zip(CASES, out):
        assert x["used"] == used or target.startswith("tuarun/") and x["used"] in ("full", "selected"), (target, x["used"], x["text"])
        assert x["text"] and (used is None or sum(p["calls"] for p in x["parts"]) or x["objects"])
    first = out[0]["parts"][0]
    assert first["shown"][-1]["inputs"][0][0] == "stamp" and len(first["chart"]["offset (ms)"]) > 10
    assert out[1]["objects"][-1]["fields"][0][0] == "message"


def test_each_function_has_a_recipe():
    """The recorded example started 228 of 234 functions. The observer must use the same part of the example for each of them."""
    recipe = dict(drive={"selected", "example", "replay"}, start={"start"}, sockets={"sockets"}, you={"tools"}, recordings={"tools"})
    n = 0
    for m in catalogue.catalogue()["modules"]:
        for f in [*m["functions"], *(f for c in m["classes"] for f in c["methods"])]:
            if f["part"]:
                n += 1
                compiled = any("njit" in d for d in f["decorators"])
                assert (recipe[f["part"]] | ({"full_signal"} if compiled else set())) & set(part_runner._order(m["key"], f["part"], compiled)), f["id"]
    assert n >= 228


# ---- examples, graph, README files --------------------------------------------------------------------------------------
KNOWN = dict(camera={"camera": 80}, jump={"car 5": 150}, shared={"station": -120}, real={"fused pose": 100})


def test_examples_give_the_known_answer():
    all_ = {e["id"]: e for e in examples()}
    assert 4 <= len(all_) <= 6
    for k, answers in KNOWN.items():
        if k in all_:
            found = {s["name"]: s["clock"] for s in server.run_job(all_[k]["spec"])["sources"]}
            for source, ms in answers.items():
                assert abs(found[source]["end_ms"] - ms) < 10, (k, source, found[source]["end_ms"])


def test_the_part_of_each_example_runs():
    for e in examples()[1:4]:  # the first one uses the drive of the other tests
        x = part_runner.observe(e["part"], e["spec"])
        assert x["used"] == "selected" and sum(p["calls"] for p in x["parts"]) > 100, e["id"]


def test_graph_shows_the_program_of_today():
    """If this test fails, make the graph again: python -m tuarun.code_graph"""
    now, saved = code_graph.extraction(), server.graph()
    assert set(saved["groups"]) == {n["id"] for n in now["nodes"]}
    assert {tuple(x) for x in saved["links"]} == {(e["source"], e["target"], e["relation"], e["confidence"]) for e in now["edges"]}
    assert ["onboard/offset_filter:OffsetFilter._drain", "onboard/offset_filter:OffsetFilter.update", "calls", "EXTRACTED"] in saved["links"]


def test_readme_files_find_their_part(tmp_path):
    for name in ("onboard/offset_filter/README.md", "onboard/offset_filter/OffsetFilter.md", "onboard/offset_filter/OffsetFilter.update/readme.md", "tuarun/run.md", "notes.md"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("Text\n# A title\n", encoding="utf-8")
    got = {x["file"]: x["part"] for x in server.pages(tmp_path)}
    assert got == {"onboard/offset_filter/README.md": "onboard/offset_filter", "onboard/offset_filter/OffsetFilter.md": "onboard/offset_filter:OffsetFilter", "onboard/offset_filter/OffsetFilter.update/readme.md": "onboard/offset_filter:OffsetFilter.update", "tuarun/run.md": "tuarun/run", "notes.md": None}
    assert all(x["title"] == "A title" for x in server.pages(tmp_path))


def test_each_paper_has_four_parts_and_a_module():
    first, *papers = server.pages(server.PAPERS)
    assert first["file"] == "00_improvements.md" and not first["fits"] and len(papers) > 15
    for x in papers:
        assert (server.PAPERS / x["file"]).read_text(encoding="utf-8").count("\n## ") == 4 and x["fits"], x["file"]


# ---- server ----------------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def gui():
    s = server.make(0)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s.server_address[1]
    s.RequestHandlerClass.state.close()
    s.shutdown()


def ask(port, path, body=None, **headers):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
    c.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body), {**({} if body is None else {"Content-Type": "application/json"}), **headers})
    r = c.getresponse()
    data = r.read()
    return r.status, json.loads(data) if r.headers["Content-Type"].startswith("application/json") else data


def test_server_answers_only_its_own_pages(gui):
    assert ask(gui, "/")[0] == 200 and ask(gui, "/app.js")[0] == 200
    assert ask(gui, "/api/graph")[0] == 200 and ask(gui, "/readme/README.md")[0] == 200 and ask(gui, "/api/papers")[1][0]["title"]
    assert ask(gui, "/api/catalogue", Host="example.com")[0] == 403
    assert ask(gui, "/api/live/stop", {}, Origin="http://example.com")[0] == 403
    assert ask(gui, "/api/live/stop", {}, **{"Content-Type": "text/plain"})[0] == 400
    for path in ("/../../README.md", "/%2e%2e/%2e%2e/README.md", "/archify/../../README.md", "/readme/../../README.md", "/papers/%2e%2e/00_README.md", "/api/results/..%2f..", "/api/nothing"):
        assert ask(gui, path)[0] in (400, 404), path
    assert ask(gui, "/api/run", dict(spec=dict(name="C:/secret.txt")))[0] == 400
    assert ask(gui, "/api/run", dict(spec=dict(name="recordings/../../README.md")))[0] == 404


def test_server_runs_your_own_data(gui):
    code, x = ask(gui, "/api/run", dict(spec=dict(text=LINES)))
    assert code == 200 and x["messages"] == 100 and x["sources"][0]["name"] == "car" and x["sources"][0]["clock"]["truth_ms"] is None
    for spec in (dict(text="nothing"), dict(text=""), {}):  # wrong or missing data do not start the simulated drive
        code, x = ask(gui, "/api/run", dict(spec=spec))
        assert code == 400 and x["error"], spec


def test_server_live(gui):
    assert ask(gui, "/api/live/start", dict(settings={}))[0] == 400  # an unknown field does not start the demo
    assert ask(gui, "/api/live/start", dict(play="demo"))[0] == 200
    end = time.time() + 15
    while time.time() < end:
        x = ask(gui, "/api/live?since=0")[1]
        if x.get("messages", 0) > 300:
            break
        time.sleep(0.3)
    assert x["running"] and x["messages"] > 300 and not x["errors"] and any("line" in s for s in x["sources"].values())
    assert ask(gui, "/api/live/stop", {})[1]["running"] is False and ask(gui, "/api/live")[1]["running"] is False


def test_numbers_that_are_not_finite_become_empty():
    assert report.plain(dict(a=math.nan, b=np.float64(1.5), c=np.array([1, math.inf]))) == dict(a=None, b=1.5, c=[1.0, None])
