"""Make the graph of all parts of TUA with graphify.

    python -m tuarun.code_graph

The page Explore shows this graph. Graphify makes groups of parts that have many connections, and writes ``logs/graphify/``.

Usually graphify reads the source code with ``tree_sitter``. On a computer where Windows blocks that library, graphify cannot do this
step. Thus this program reads the code with the module ``ast`` of Python, and gives the result to graphify in its own format.
"""
from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .catalogue import catalogue
from .drives import HOME

OUT = HOME / "logs" / "graphify"
GRAPH = OUT / "graphify-out" / "graph.json"


def _imports(m: dict, modules: dict[str, dict]) -> set[tuple[str, int]]:
    """List the modules and names that one module imports, with the line of each import."""
    here = [m["package"], *m["id"].split("/")[:-1]]
    paths = {f"{x['package']}/{x['id']}": x for x in modules.values()}
    out = set()
    for x in ast.walk(ast.parse((HOME / m["file"]).read_text(encoding="utf-8"))):
        if not isinstance(x, ast.ImportFrom):
            continue
        base = [*here[:len(here) - x.level + 1], *(x.module or "").split(".")] if x.level else x.module.split(".")
        base = [b for b in base if b]
        if not base or base[0] not in ("tuahub", "tuarun"):
            continue
        for a in x.names:
            names = {q["name"]: q["id"] for p, n in paths.items() if p == "/".join(base) or p.startswith("/".join(base) + "/") for q in [*n["classes"], *n["functions"]]}
            module = paths.get("/".join([*base, a.name])) or paths.get("/".join(base))
            target = module["key"] if module and a.name not in names else names.get(a.name)
            if target:
                out.add((target, x.lineno))
    return out


def extraction() -> dict:
    """List all parts and their connections in the format of graphify."""
    modules = {m["key"]: m for m in catalogue()["modules"]}
    nodes, edges = [], {}

    def node(x, m, kind, line):
        nodes.append(dict(id=x, label=x, file_type="code", source_file=m["file"], source_location=f"L{line}", kind=kind))

    def edge(a, b, relation, m, line, confidence="EXTRACTED"):
        if a != b:
            edges.setdefault((a, b, relation), dict(source=a, target=b, relation=relation, confidence=confidence, source_file=m["file"], source_location=f"L{line}"))

    for key, m in modules.items():
        node(key, m, "module", 1)
        for f in m["functions"]:
            node(f["id"], m, "function", f["line"])
            edge(key, f["id"], "contains", m, f["line"])
        for c in m["classes"]:
            node(c["id"], m, "class", c["line"])
            edge(key, c["id"], "contains", m, c["line"])
            for parent in c["parents"]:
                edge(c["id"], parent, "inherits", m, c["line"])
            for f in c["methods"]:
                node(f["id"], m, "function", f["line"])
                edge(c["id"], f["id"], "method", m, f["line"])
        for target, line in _imports(m, modules):
            edge(key, target, "imports", m, line)
        for f in [*m["functions"], *(f for c in m["classes"] for f in c["methods"])]:
            for used in f["uses"]:  # tuahub: from the recorded run. tuarun: from the names in the code
                edge(f["id"], used, "calls", m, f["line"], "EXTRACTED" if m["package"] == "tuahub" else "INFERRED")
    return dict(nodes=nodes, edges=list(edges.values()), input_tokens=0, output_tokens=0)


def _graphify() -> list[str]:
    """Find a Python program that has graphify."""
    places = [Path(sys.executable), Path(os.environ.get("APPDATA", "")) / "uv" / "tools" / "graphifyy" / "Scripts" / "python.exe", Path.home() / ".local" / "share" / "uv" / "tools" / "graphifyy" / "bin" / "python"]
    for p in places:
        if p.exists() and subprocess.run([str(p), "-c", "import graphify.cluster"], capture_output=True).returncode == 0:
            return [str(p), "-m", "graphify"]
    raise SystemExit("Graphify is not on this computer. Install it with this command: uv tool install graphifyy")


def main() -> None:
    """Write the graph, and let graphify find the groups."""
    program, x = _graphify(), extraction()
    shutil.rmtree(GRAPH.parent, ignore_errors=True)  # only this program writes into this folder
    GRAPH.parent.mkdir(parents=True)
    GRAPH.write_text(json.dumps(x), encoding="utf-8")
    env = {**os.environ, "GRAPHIFY_BACKEND": "none", "PYTHONIOENCODING": "utf-8"}  # no language model: all work stays on this computer
    subprocess.run([*program, "cluster-only", str(OUT), "--no-label"], check=True, env=env)
    g = json.loads(GRAPH.read_text(encoding="utf-8"))
    print(f"{len(x['nodes'])} parts and {len(x['edges'])} connections went to graphify, {len(g['nodes'])} parts and {len(g.get('links') or g['edges'])} connections are in {GRAPH.relative_to(HOME)}")


if __name__ == "__main__":
    main()
