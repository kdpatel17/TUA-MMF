"""Examine texts for the rules of ASD-STE100 Simplified Technical English.

    python -m tuarun.text_rules

This program examines the rules that a computer can examine: length of sentences, active voice, forms of verbs, and frequent words that are not approved.
It does not contain the official dictionary of the standard. Thus it is a help for the writer, and not a proof of conformity.
"""
from __future__ import annotations

import json
import re

LONGEST = 25  # words in a sentence of a description. An instruction has a maximum of 20
WORDS = {  # word that is not approved -> what to write
    "utilize": "use", "utilise": "use", "perform": "do", "performs": "does", "ensure": "make sure", "ensures": "makes sure", "via": "through", "should": "must", "may": "can", "might": "can", "could": "can",
    "however": "but", "therefore": "thus", "whereas": "but", "whether": "if", "obtain": "get", "obtains": "gets", "require": "need", "requires": "needs", "required": "necessary", "provide": "give",
    "provides": "gives", "determine": "find", "determines": "finds", "allow": "let", "allows": "lets", "enable": "let", "enables": "lets", "sufficient": "enough", "commence": "start", "terminate": "stop",
    "prior": "before", "subsequent": "subsequently or after", "additionally": "also", "furthermore": "also", "various": "different", "numerous": "many", "approximately": "approximately is approved, about is not",
    "whole": "full", "often": "frequently", "fast": "quickly or quick", "big": "large", "shall": "must", "etc": "write the full list", "verify": "make sure", "check": "do a check of", "checks": "does a check of",
    "leverage": "use", "robust": "strong", "seamless": "remove it", "upon": "on", "throw": "discard", "wrong": "incorrect", "happen": "occur", "happens": "occurs", "belief": "value", "believe": "accept",
}
ING = {"during", "nothing", "anything", "something", "everything", "string", "strings", "recording", "recordings", "setting", "settings", "king", "ring", "thing", "things", "bring", "warning", "warnings", "meaning", "driving", "streaming", "king's", "spring"}
PARTICIPLE = r"(?:\w+ed|known|given|made|seen|sent|taken|found|written|read|kept|shown|put|held|done|lost)"
STATE = {"need", "speed", "compiled", "connected", "installed", "decoded", "recorded", "parked", "simulated", "marked", "known", "lost", "decided", "driven", "frozen", "encrypted", "allowed", "expected", "examined", "red", "corrected", "used", "fused", "limited", "added", "measured", "moved", "done", "stopped"}


def sentences(text: str) -> list[str]:
    """Divide a text into sentences."""
    text = re.sub(r"\be\.g\.", "for example", text)
    return [s.strip() for s in re.split(r"(?<=[.!?:])\s+(?=[A-Z0-9\"])", text) if s.strip()]


def words(sentence: str) -> list[str]:
    """Divide a sentence into words. A number with its unit, a name or a text in quotation marks is one word."""
    s = re.sub(r'"[^"]*"', "quotation", sentence)
    s = re.sub(r"[-+±]?\d[\d.,]*\s*(?:%|ms|m/s²?|m²?|s|rad/s|Hz)?(?=\W|$)", "number ", s)
    return re.findall(r"[A-Za-z_][\w'/-]*", s)


def examine(text: str, limit: int = LONGEST) -> list[str]:
    """List all problems of a text."""
    out = []
    if ";" in text:
        out.append("do not use a semicolon")
    if not re.search(r'[.!?:]"?$', text.strip()):
        out.append("the last sentence has no full stop")
    for s in sentences(text):
        w = words(s)
        if len(w) > limit:
            out.append(f"{len(w)} words in one sentence: {s!r}")
        plain = re.sub(r'"[^"]*"', "", s)
        for x in w:
            low = x.lower()
            if low in WORDS and not (low == "check" and " a check" in s):
                out.append(f"{x!r}: write {WORDS[low]!r}")
            if low.endswith("ing") and low not in ING:
                out.append(f"{x!r}: do not use the -ing form")
        for x in re.findall(r"\b\w+'(?:t|s|re|ve|ll|d)\b", plain):
            if not x.endswith("'s"):
                out.append(f"{x!r}: do not use contractions")
        for x in re.findall(rf"\b(?:has|have|had) (?:been |not )?({PARTICIPLE})\b", plain):
            out.append(f"'has {x}': use the simple past or the simple present")
        for x in re.findall(rf"\b(?:is|are|was|were|be) (?:not |always |only )?({PARTICIPLE})\b", plain):
            if x not in STATE:
                out.append(f"'is {x}': use the active voice")
    if len(sentences(text)) > 6:
        out.append("more than 6 sentences in one paragraph")
    return out


def all_texts() -> dict[str, str]:
    """Collect all texts of the GUI, with the place of each text."""
    from . import catalogue
    from .drives import HOME

    out = {}

    def add(place, x):
        if isinstance(x, str):
            out[place] = x
        elif isinstance(x, dict):
            for k, v in x.items():
                add(f"{place} > {k}", v)
        elif isinstance(x, list):
            for k, v in enumerate(x):
                add(f"{place} > {k}", v)

    def pages(place, x):  # titles have no full stop. Names of modules and pages are not sentences
        for k, v in x.items() if isinstance(x, dict) else enumerate(x):
            if isinstance(v, (dict, list)):
                pages(f"{place} > {k}", v)
            elif k not in ("part", "page", "example_text"):
                out[f"{place} > {k}"] = v if v[-1] in ".?!" else v + "."

    for name, d in catalogue.texts().items():
        (pages if name == "pages" else add)(name, d)
    for m in catalogue.catalogue()["modules"]:
        if m["package"] == "tuarun":
            for f in [m, *m["classes"], *m["functions"], *(f for c in m["classes"] for f in c["methods"])]:
                if f["text"]:  # a small function inside a function has no description
                    add(f["id"] if f is not m else f"tuarun/{m['id']}", f["text"])
    text = (HOME / "logs" / "gui" / "app.js").read_text(encoding="utf-8") if (HOME / "logs" / "gui" / "app.js").exists() else ""
    for k, x in enumerate(re.findall(r"/\*ste\*/\s*(\"(?:[^\"\\]|\\.)*\")", text)):  # sentences in the program are marked with /*ste*/
        out[f"app.js {k}"] = json.loads(x)
    return out


def main() -> int:
    """Show all problems of the texts of the GUI."""
    texts, n = all_texts(), 0
    for place, text in texts.items():
        for problem in examine(text):
            n += 1
            print(f"{place}: {problem}")
    print(f"{len(texts)} texts, {n} problems")
    return n


if __name__ == "__main__":
    raise SystemExit(1 if main() else 0)
