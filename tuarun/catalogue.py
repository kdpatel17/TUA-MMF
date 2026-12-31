"""Read the source code of TUA and make the list of all modules, classes and functions for the GUI.

The structure, the line numbers and the source code come from the files, each time the GUI starts. Thus they are always up to date.
The descriptions come from ``logs/gui/text/``. For the package ``tuarun`` they come from the first line of each docstring.
"""
from __future__ import annotations

import ast
import json
from collections import defaultdict
from functools import lru_cache
from http.server import HTTPServer
from io import IOBase
from pathlib import Path
from subprocess import Popen
from threading import Event, Thread

from numpy import ndarray

from .drives import HOME

GUI = HOME / "logs" / "gui"
TRACE = HOME / "logs" / "archify" / "trace.json"
PACKAGES = ("tuahub", "tuarun")


def _signature(f: ast.FunctionDef) -> list[dict]:
    """List the inputs of a function, with type and default value."""
    a, out = f.args, []
    plain = [*a.posonlyargs, *a.args]
    defaults = [None] * (len(plain) - len(a.defaults)) + list(a.defaults)
    for x, d in [*zip(plain, defaults), *([(a.vararg, None)] if a.vararg else []), *zip(a.kwonlyargs, a.kw_defaults), *([(a.kwarg, None)] if a.kwarg else [])]:
        if x.arg in ("self", "cls"):
            continue
        star = "*" if x is a.vararg else "**" if x is a.kwarg else ""
        out.append(dict(name=star + x.arg, type=ast.unparse(x.annotation) if x.annotation else None, default=ast.unparse(d) if d is not None else None))
    return out


COMMON = {n for t in (dict, list, set, str, bytes, Path, Thread, Event, ndarray, IOBase, Popen, HTTPServer) for n in dir(t)} | {"run", "send", "load", "loads", "dump", "dumps"}  # frequent names in other libraries


def _calls(node: ast.AST) -> set[str]:
    """List the names that a piece of code calls. A name after a dot does not count if other libraries also use it."""
    calls = [c.func for c in ast.walk(node) if isinstance(c, ast.Call)]
    return {f.id for f in calls if isinstance(f, ast.Name)} | {f.attr for f in calls if isinstance(f, ast.Attribute) and f.attr not in COMMON}


def _function(f, prefix: str, lines: list[str], out: list, kind: str) -> None:
    """Add one function, and the functions inside it."""
    name = f"{prefix}{f.name}"
    first = min([f.lineno, *(d.lineno for d in f.decorator_list)])
    decorators = [ast.unparse(d) for d in f.decorator_list]
    out.append(dict(name=name, short=f.name, kind=kind, line=f.lineno, end=f.end_lineno, inputs=_signature(f), returns=ast.unparse(f.returns) if f.returns else None,
                    decorators=decorators, internal=f.name.startswith("_") and not f.name.startswith("__") or kind == "inner", doc=ast.get_docstring(f), code="\n".join(lines[first - 1:f.end_lineno]), names=sorted(_calls(f))))
    for x in ast.walk(f):
        if x is not f and isinstance(x, ast.FunctionDef) and not any(x in ast.walk(y) for y in ast.walk(f) if y is not f and y is not x and isinstance(y, ast.FunctionDef)):
            _function(x, name + ".", lines, out, "inner")


def _module(path: Path, package: str) -> dict:
    """Read one file."""
    text = path.read_text(encoding="utf-8")
    tree, lines, root = ast.parse(text), text.splitlines(), HOME / package
    classes, functions = [], []
    body = [y for x in tree.body for y in ([x] if not isinstance(x, (ast.If, ast.Try)) else [z for z in ast.walk(x) if isinstance(z, ast.FunctionDef)])]
    for x in body:
        if isinstance(x, ast.ClassDef):
            methods = []
            for y in x.body:
                if isinstance(y, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    _function(y, f"{x.name}.", lines, methods, "method")
            fields = [dict(name=y.target.id, type=ast.unparse(y.annotation), default=ast.unparse(y.value) if y.value else None) for y in x.body if isinstance(y, ast.AnnAssign)]
            classes.append(dict(name=x.name, line=x.lineno, end=x.end_lineno, bases=[ast.unparse(b) for b in x.bases], fields=fields, doc=ast.get_docstring(x), methods=methods,
                                internal=x.name.startswith("_"), code="\n".join(lines[x.lineno - 1:x.end_lineno])))
        elif isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _function(x, "", lines, functions, "function")
    return dict(id=path.relative_to(root).with_suffix("").as_posix(), package=package, file=path.relative_to(HOME).as_posix(), lines=len(lines), doc=ast.get_docstring(tree), classes=classes, functions=functions)


def files() -> list[tuple[str, Path]]:
    """List all source files of both packages."""
    return [(p, f) for p in PACKAGES for f in sorted((HOME / p).rglob("*.py")) if f.name not in ("__init__.py",)]


def texts() -> dict:
    """Read all descriptions."""
    return {f.stem: json.loads(f.read_text(encoding="utf-8")) for f in sorted((GUI / "text").glob("*.json"))}


def first_line(doc: str | None) -> str | None:
    """Give the first paragraph of a description on one line."""
    return None if doc is None else " ".join(doc.split("\n\n")[0].split()).replace("``", "")


@lru_cache(1)
def catalogue() -> dict:
    """Make the full list: packages, modules, classes, functions, and which function calls which one."""
    text = texts()
    trace = json.loads(TRACE.read_text(encoding="utf-8"))["functions"] if TRACE.exists() else {}
    modules = [_module(f, p) for p, f in files()]
    known, by_short = {}, defaultdict(set)
    for m in modules:
        m["key"] = m["id"] if m["package"] == "tuahub" else f"tuarun/{m['id']}"
        m["text"] = text["modules"].get(m["key"]) or first_line(m["doc"])
        for c in m["classes"]:
            c["id"] = f"{m['key']}:{c['name']}"
            c["text"] = text["classes"].get(c["id"]) or (first_line(c["doc"]) if m["package"] == "tuarun" else None)
            for x in c["fields"]:
                x["text"] = text["fields"].get(f"{c['name']}.{x['name']}") or text["inputs"].get(x["name"])
        for f in [*m["functions"], *(f for c in m["classes"] for f in c["methods"])]:
            f["id"] = f"{m['key']}:{f['name']}"
            f["text"] = text["functions"].get(f["id"]) or (first_line(f["doc"]) if m["package"] == "tuarun" else None)
            for x in f["inputs"]:
                x["text"] = text["fields"].get(f"{f['name']}.{x['name']}") or text["inputs"].get(x["name"].lstrip("*"))
            t = trace.get(f["id"], {})
            f.update(calls=t.get("calls", 0), part=t.get("part"), example=t.get("result"), callers=t.get("callers", {}), uses=[])
            known[f["id"]] = f
            by_short[f["short"]].add(f["id"])
    for name, f in known.items():
        for caller in f["callers"]:
            if caller in known:
                known[caller]["uses"].append(name)
    for f in known.values():  # tuarun has no trace: use the names in its code
        if f["id"].startswith("tuarun/"):
            f["uses"] = sorted({next(iter(by_short[n])) for n in f["names"] if len(by_short.get(n, ())) == 1} - {f["id"]})
            for u in f["uses"]:
                known[u]["callers"].setdefault(f["id"], 0)
        del f["names"]
    parents = {c["name"]: c["id"] for m in modules for c in m["classes"]}
    for m in modules:
        for c in m["classes"]:
            c["parents"] = [parents[b] for b in c["bases"] if b in parents]
            c["children"] = [q["id"] for n in modules for q in n["classes"] if c["name"] in q["bases"]]
    return dict(modules=modules, counts=dict(modules=len(modules), classes=sum(len(m["classes"]) for m in modules), functions=len(known)),
                packages=[dict(name=p, text=text["modules"].get(p)) for p in PACKAGES])
