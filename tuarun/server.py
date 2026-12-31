"""Local web server of the GUI. It answers only this computer.

    python -m tuarun gui
"""
from __future__ import annotations

import json
import mimetypes
import re
import sys
import threading
import time
import traceback
import webbrowser
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from . import batch, drives, part_runner
from .catalogue import GUI, catalogue
from .drives import HOME
from .examples import examples
from .code_graph import GRAPH
from .report import plain

ARCHIFY, RECORDINGS = HOME / "logs" / "archify", HOME / "results" / "recordings"
READMES, PAPERS = HOME / "docs" / "parts", HOME / "notes" / "summaries"  # the pages README and Papers show these folders
TYPES = {".html", ".js", ".css", ".json", ".svg", ".png", ".jpg", ".gif", ".csv", ".md"}
LARGEST = 60_000_000  # bytes in one request


def run_job(spec: dict) -> dict:
    """Run the full hub on the selected data. This runs in a second process."""
    from .report import as_json
    from .run import run

    return as_json(run(part_runner.data(spec)))


def compare_job(spec: dict, source: str, methods: list[str]) -> dict:
    """Compare methods on one source. This runs in a second process."""
    return part_runner.compare(part_runner.data(spec), source, methods)


def sources_job(spec: dict) -> dict:
    """Read the selected data and list its sources. This runs in a second process."""
    d = part_runner.data(spec)
    return plain(dict(name=d.name, length=d.length, messages=len(d.rows), notes=d.notes, signal=d.signal, sources=part_runner.sources(d), first=[json.loads(drives.to_json(m)) for m in d.rows[:3]]))


class State:
    """All that the server remembers: the worker process, the live run, and the dataset run."""

    def __init__(self):
        """Start without a run."""
        self._pool, self._lock, self.live, self.live_info = None, threading.Lock(), None, {}
        self.batch, self._stop, self._watching = None, threading.Event(), threading.Semaphore(2)

    # ---- one drive ----
    def work(self, job, *args) -> dict:
        """Run a job in a worker process. Thus long calculations do not delay the live messages."""
        with self._lock:
            if self._pool is None:
                self._pool = ProcessPoolExecutor(2)
            pool = self._pool
        try:
            return pool.submit(job, *args).result(timeout=300)
        except Exception as e:
            if type(e).__name__ == "BrokenProcessPool":
                with self._lock:
                    self._pool = None
            raise

    def observe(self, target: str, spec: dict) -> dict:
        """Observe a part of TUA. The server does a maximum of two of these jobs at the same time."""
        with self._watching:
            return part_runner.observe(target, spec)

    # ---- live ----
    def start_live(self, x: dict) -> dict:
        """Start a live run with a drive or with the settings of the user."""
        from .live import collect_live

        strange = set(x) - {"play", "config", "record", "clock_error", "step"}
        if strange:
            raise ValueError(f"unknown field: {sorted(strange)[0]!r}")
        self.stop_live()
        record = None
        if x.get("record"):
            RECORDINGS.mkdir(parents=True, exist_ok=True)
            record = RECORDINGS / f"{datetime.now():%Y-%m-%d_%H%M%S}.tua"
        options = {k: float(x[k]) / 1e3 for k in ("clock_error", "step") if x.get(k) not in (None, "")} if x.get("play") not in (None, "demo") else {}
        run = collect_live(x.get("config"), x.get("play"), record, **options)
        try:
            run.start()
        except BaseException:
            run.stop()
            raise
        self.live, self.live_info = run, dict(play=None if x.get("config") else x.get("play") or "demo", record=record and record.name, started=time.time())
        return self.live_info

    def live_state(self, since: float = 0.0) -> dict:
        """Give the state of the live run."""
        run = self.live
        return dict(running=False, **self.live_info) if run is None else dict(plain_times(run.state(since)), running=True, **self.live_info)

    def stop_live(self) -> dict:
        """Stop the live run."""
        run, self.live = self.live, None
        if run is not None:
            run.stop()
        return dict(running=False, **self.live_info)

    # ---- full dataset ----
    def start_batch(self, x: dict) -> dict:
        """Start TUA on a full dataset."""
        if self.batch is not None and self.batch["running"]:
            raise ValueError("A dataset run is active. Stop it first, or wait until it is complete.")
        dataset = x.get("dataset")
        if dataset not in batch.NAMES:
            raise ValueError("Select a dataset.")
        errors = tuple(float(e) / 1e3 for e in x["errors"]) if x.get("errors") else None
        limit = int(x["limit"]) if x.get("limit") else None
        workers = min(max(int(x.get("workers") or 4), 1), 8)
        self._stop.clear()
        self.batch = b = dict(running=True, dataset=dataset, done=0, all=0, drive="", seconds=0.0, failed=0, folder=None, error=None)

        def tell(p):
            b.update(done=p["done"], all=p["all"], drive=p["drive"], seconds=p["seconds"], failed=b["failed"] + bool(p["failed"]))

        def work():
            try:
                b["folder"] = batch.run_dataset(dataset, errors, limit=limit, workers=workers, keep_answers=bool(x.get("answers")), tell=tell, stop=self._stop.is_set).name
            except Exception as e:
                b["error"] = str(e)
            b["running"] = False

        threading.Thread(target=work, daemon=True).start()
        return b

    def stop_batch(self) -> dict:
        """Stop the dataset run after the drives that run now."""
        self._stop.set()
        return self.batch or dict(running=False)

    def close(self) -> None:
        """Stop all runs."""
        self._stop.set()
        self.stop_live()
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)


def plain_times(state: dict) -> dict:
    """Change the state of a live run into JSON values. The times keep all their digits."""
    lines = {k: [[round(a, 4), *plain(rest)] for a, *rest in x.pop("line")] for k, x in state["sources"].items() if "line" in x}
    now = state["now"]
    out = plain(state)
    out["now"] = now
    for k, v in lines.items():
        out["sources"][k]["line"] = v
    return out


def data_list() -> dict:
    """List all input data that are available on this computer."""

    def names(f):
        try:
            return f()
        except Exception:  # the dataset is not on this computer
            return []

    return dict(nuscenes=names(drives.nuscenes_names), comma2k19=names(drives.comma2k19_names), second_car=names(drives.second_car_names),
                recordings=[p.name for p in sorted(RECORDINGS.glob("*.tua"), reverse=True)] if RECORDINGS.exists() else [])


def result(name: str) -> dict:
    """Read the result page and the values of one dataset run."""
    folder = _inside(batch.RUNS, name)
    return dict(json.loads((folder / "summary.json").read_text(encoding="utf-8")), name=name, page=(folder / "summary.md").read_text(encoding="utf-8"), files=sorted(p.name for p in folder.iterdir() if p.is_file()))


def graph() -> dict:
    """Read the graph that graphify made: the group of each part, and all connections."""
    if not GRAPH.exists():
        raise FileNotFoundError("There is no graph. Make it with this command: python -m tuarun.code_graph")
    g = json.loads(GRAPH.read_text(encoding="utf-8"))
    return dict(groups={n["id"]: n["community"] for n in g["nodes"]}, links=[[e["source"], e["target"], e["relation"], e["confidence"]] for e in g["links"]])


def pages(folder: Path) -> list[dict]:
    """List the Markdown files of a folder: name, title, the part of TUA that the name shows, and the modules that a paper fits."""
    known = {m["key"] for m in catalogue()["modules"]}
    parts = {f"{x['id']}".replace(":", "/"): x["id"] for m in catalogue()["modules"] for x in [dict(id=m["key"]), *m["classes"], *m["functions"], *(f for c in m["classes"] for f in c["methods"])]}
    out = []
    for f in sorted(folder.rglob("*.md")):
        name = f.relative_to(folder).as_posix()
        text = f.read_text(encoding="utf-8", errors="replace")
        title = re.search(r"^# +(.+)$", text, re.M)
        fits = re.search(r"^\*\*Fits TUA module:\*\*(.+)$", text, re.M)  # only in the summaries of papers
        out.append(dict(file=name, title=title[1].strip() if title else name, part=parts.get(re.sub(r"(/README)?\.md$", "", name, flags=re.I)),
                        fits=[k for k in re.findall(r"`([^`]+)`", fits[1]) if k in known] if fits else []))
    return out


def _inside(folder: Path, name: str) -> Path:
    """Make the path of a file. Reject a path that is not in the folder."""
    p = (folder / name).resolve()
    if not p.is_relative_to(folder.resolve()) or not p.exists():
        raise FileNotFoundError(f"There is no file with the name \"{name}\".")
    return p


def _spec(x: dict) -> dict:
    """Examine the data that the page selected. A recording must be in the folder of the recordings."""
    spec = dict(x.get("spec") or {})
    if spec.get("name") is None and spec.get("text") is None:
        raise ValueError("Select input data from the list.")
    name = str(spec.get("name") or "demo")
    if name.startswith("recordings/"):
        spec["name"] = str(_inside(RECORDINGS, name.removeprefix("recordings/")))
    elif name != "demo" and not re.fullmatch(r"(nuscenes|comma2k19|second_car)/[\w|./-]+", name):
        raise ValueError("Select input data from the list.")
    return spec


class Handler(BaseHTTPRequestHandler):
    """Answer one request of the browser."""

    protocol_version, server_version = "HTTP/1.1", "TUA"
    state: State

    def log_message(self, *_):
        """Write no line for each request."""

    def _send(self, code: int, body: bytes, kind: str, **headers) -> None:
        """Send an answer."""
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, x, code: int = 200) -> None:
        """Send a value as JSON."""
        self._send(code, json.dumps(x, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _is_local(self) -> bool:
        """Accept only requests from pages of this server. Thus other web pages cannot use it."""
        port = self.server.server_address[1]
        names = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in names and (origin is None or origin.removeprefix("http://") in names)

    def _guard(self, work) -> None:
        """Do the work and send each error as text."""
        if not self._is_local():
            return self._json(dict(error="This server answers only pages from this computer."), 403)
        try:
            work()
        except (ConnectionError, TimeoutError):
            pass
        except (KeyError, FileNotFoundError) as e:
            self._json(dict(error=str(e.args[0]) if e.args else "not found"), 404)
        except (ValueError, TypeError, RuntimeError) as e:
            self._json(dict(error=str(e)), 400)
        except Exception as e:
            traceback.print_exc()
            self._json(dict(error=f"{type(e).__name__}: {e}"), 500)

    def do_GET(self) -> None:
        """Answer a request for data or for a file."""
        self._guard(self._get)

    def do_POST(self) -> None:
        """Answer a request that starts something."""
        self._guard(self._post)

    def _get(self) -> None:
        """Select the data or the file."""
        url = urlsplit(self.path)
        path, query = unquote(url.path), {k: v[0] for k, v in parse_qs(url.query).items()}
        s = self.state
        if path == "/api/catalogue":
            return self._json(catalogue())
        if path == "/api/data":
            return self._json(data_list())
        if path == "/api/graph":
            return self._json(graph())
        if path == "/api/examples":
            return self._json(examples())
        if path in ("/api/readme", "/api/papers"):
            return self._json(pages(READMES if path == "/api/readme" else PAPERS))
        if path == "/api/methods":
            return self._json({k: {a: b for a, b in v.items() if a != "run"} for k, v in part_runner.METHODS.items()})
        if path == "/api/live":
            return self._json(s.live_state(float(query.get("since", 0))))
        if path == "/api/dataset":
            return self._json(s.batch or dict(running=False))
        if path == "/api/results":
            return self._json(batch.runs())
        if path == "/api/diagrams":
            return self._json([dict(file=p.name, name=json.loads(p.with_suffix(".json").read_text(encoding="utf-8")).get("meta", {}).get("title", p.stem)) for p in sorted(ARCHIFY.glob("*.html")) if p.with_suffix(".json").exists()])
        if path.startswith("/api/results/"):
            name, _, file = path.removeprefix("/api/results/").partition("/")
            if not file:
                return self._json(result(name))
            f = _inside(batch.RUNS, f"{name}/{file}")
            return self._send(200, f.read_bytes(), "application/octet-stream", Content_Disposition=f'attachment; filename="{f.name}"')
        if path.startswith("/api/"):
            raise KeyError("The server does not know this request.")
        top, _, rest = path.lstrip("/").partition("/")
        folder, name = {"archify": (ARCHIFY, rest), "readme": (READMES, rest), "papers": (PAPERS, rest)}.get(top, (GUI, path.lstrip("/") or "index.html"))
        f = _inside(folder, name)
        if f.suffix not in TYPES or not f.is_file():
            raise FileNotFoundError("The server does not send this type of file.")
        kind = {".js": "text/javascript", ".md": "text/markdown"}.get(f.suffix) or mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        self._send(200, f.read_bytes(), f"{kind}; charset=utf-8" if kind.startswith("text") or kind.endswith("json") else kind)

    def _post(self) -> None:
        """Start the selected work."""
        if self.headers.get("Content-Type", "").partition(";")[0] != "application/json":
            raise ValueError("The request must contain JSON.")
        n = int(self.headers.get("Content-Length") or 0)
        if n > LARGEST:
            raise ValueError("The input data are too large. The maximum is 60 MB.")
        x, s = json.loads(self.rfile.read(n) or b"{}"), self.state
        path = urlsplit(self.path).path
        if path == "/api/sources":
            return self._json(s.work(sources_job, _spec(x)))
        if path == "/api/run":
            return self._json(s.work(run_job, _spec(x)))
        if path == "/api/compare":
            return self._json(s.work(compare_job, _spec(x), str(x["source"]), [str(m) for m in x["methods"]][:3]))
        if path == "/api/observe":
            return self._json(s.observe(str(x["target"]), _spec(x)))
        if path == "/api/live/start":
            return self._json(s.start_live(x))
        if path == "/api/live/stop":
            return self._json(s.stop_live())
        if path == "/api/dataset/start":
            return self._json(s.start_batch(x))
        if path == "/api/dataset/stop":
            return self._json(s.stop_batch())
        raise KeyError("The server does not know this request.")


class Server(ThreadingHTTPServer):
    """The web server. One thread answers one request."""

    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"  # on Windows, this option lets two servers use the same port


def make(port: int = 8765) -> Server:
    """Make the server. Port 0 selects a free port."""
    handler = type("TuaHandler", (Handler,), {"state": State()})
    return Server(("127.0.0.1", port), handler)


def serve(port: int = 8765, open_browser: bool = True) -> None:
    """Start the GUI and open it in the browser."""
    try:
        server = make(port)
    except OSError:
        print(f"Port {port} is not free. Another program uses it, or the GUI is active: http://127.0.0.1:{port}\nTo use another port: python -m tuarun gui --port {port + 1}")
        raise SystemExit(1) from None
    address = f"http://127.0.0.1:{server.server_address[1]}"
    print(f"The GUI is at {address}\nPush Ctrl+C to stop.")
    threading.Thread(target=catalogue, daemon=True).start()
    if open_browser:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("stopped")
    finally:
        server.RequestHandlerClass.state.close()
        server.server_close()
