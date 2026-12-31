"""A preview of the paper without LaTeX, and a check of its references, labels and numbers.

    python research_paper/preview.py

Needs pandoc and Microsoft Edge or Chrome. Writes preview.pdf in a layout close to IEEEtran. Line breaks, hyphenation
and the number of pages will differ from the real thing: for a submission build main.tex with LaTeX.

Stops with an error if a citation, a label, a number or a figure is missing.
"""
from __future__ import annotations

import html
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROMAN = ("", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X")
PANDOC = shutil.which("pandoc") or next((str(p) for p in Path(sys.prefix).glob("Library/bin/pandoc*")), None)
BROWSER = next((str(p) for p in map(Path, (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Google\Chrome\Application\chrome.exe")) if p.exists()), None)
CSS = """
@page { size: 8.5in 11in; margin: 0.75in 0.67in 1in 0.67in; @bottom-center { content: counter(page); font: 8pt 'Times New Roman'; } }
body { font: 10pt/11.95pt 'Times New Roman', serif; margin: 0; text-align: justify; hyphens: auto; }
#title { text-align: center; } #title h1 { font-size: 23pt; line-height: 27pt; font-weight: normal; margin: 0 0 12pt; } #title p { margin: 0 0 16pt; line-height: 13pt; text-align: center; }
.draft { font: 8pt 'Times New Roman'; color: #666; text-align: center; margin: 0 0 8pt; }
#text { columns: 2; column-gap: 0.18in; column-fill: auto; }
p { margin: 0; text-indent: 0.14in; orphans: 2; widows: 2; } h2 + p, h3 + p, .eq + p.go { text-indent: 0.14in; }
.abstract p, .keys p { font-size: 9pt; line-height: 10.4pt; font-weight: bold; margin-bottom: 5pt; }
h2 { font-size: 10pt; font-weight: normal; font-variant: small-caps; text-align: center; margin: 9pt 0 4pt; break-after: avoid; }
h3 { font-size: 10pt; font-weight: normal; font-style: italic; text-align: left; margin: 7pt 0 3pt; break-after: avoid; }
ul { margin: 2pt 0; padding-left: 0.2in; } li p { text-indent: 0; }
.eq { display: flex; align-items: center; margin: 5pt 0; break-inside: avoid; } .eq > :first-child { flex: 1; text-align: center; text-indent: 0; } .eq math { font-size: 9.6pt; }
figure, .tab { margin: 6pt 0 9pt; break-inside: avoid; } figure img { width: 100%; } .cap { font-size: 8pt; line-height: 9.6pt; text-indent: 0; }
.tab .cap { text-align: center; font-variant: small-caps; margin-bottom: 3pt; } .wide { column-span: all; }
table { border-collapse: collapse; margin: 0 auto; font-size: 8pt; line-height: 10pt; border-top: 0.9pt solid; border-bottom: 0.9pt solid; } td, th { padding: 0.6pt 4pt; font-weight: normal; white-space: nowrap; }
thead tr:last-child th { border-bottom: 0.5pt solid; } .wide td, .wide th { padding: 0.6pt 9pt; } .tab p { font-size: 8pt; line-height: 9.6pt; text-indent: 0; margin-top: 2pt; }
.refs p { font-size: 8pt; line-height: 9.3pt; text-indent: -0.24in; padding-left: 0.24in; margin-bottom: 0.6pt; }
"""


def clean(s: str) -> str:
    return re.sub(r"(?m)(?<!\\)%.*\n?", "", s)


def pandoc(tex: str) -> str:
    r = subprocess.run([PANDOC, "-f", "latex", "-t", "html5", "--mathml", "--wrap=none"], input=tex, capture_output=True, text=True, encoding="utf-8")
    if r.returncode or r.stderr.strip():
        raise SystemExit(f"pandoc: {r.stderr.strip()[:800]}")
    return r.stdout


def entries(bib: str) -> dict[str, dict]:
    out = {}
    for kind, key, body in re.findall(r"@(\w+)\{([^,]+),\n(.*?)\n\}", bib, re.S):
        out[key] = dict(re.findall(r"^\s*(\w+)\s*=\s*\{?(.*?)\}?,?$", body, re.M), kind=kind)
    return out


def reference(e: dict) -> str:
    """One reference in the style of IEEE, as LaTeX."""
    people = []
    for name in e["author"].split(" and "):
        last, _, given = name.partition(", ")
        people.append(" ".join(re.sub(r"(?<=\w)[^\s.-]*(\{.*?\})?[^\s.-]*", "", g)[:1] + "." for g in re.sub(r"\{\\.(\w|\{\w\})\}", r"\1", given).split()) + " " + last if given else last.strip("{}"))
    who = people[0] if len(people) == 1 else " and ".join(people) if len(people) == 2 else ", ".join(people[:-1]) + ", and " + people[-1]
    if len(people) > 6:
        who = people[0] + " \\emph{et al.}"
    more = "".join(f", {word} {e[k]}" for k, word in (("volume", "vol."), ("number", "no."), ("pages", "pp.")) if k in e and e["kind"] != "techreport")
    when = f"{e['month'].capitalize()}. {e['year']}" if "month" in e else e["year"]
    if e["kind"] == "article":
        return f"{who}, ``{e['title']},'' \\emph{{{e['journal']}}}{more}, {when}" + (f", {e['note']}." if "note" in e else ".")
    if e["kind"] == "inproceedings":
        return f"{who}, ``{e['title']},'' in \\emph{{{e['booktitle']}}}, {when}{more}."
    if e["kind"] == "techreport":
        return f"{who}, ``{e['title']},'' {e['institution']}, {e['type']} {e['number']}, {when}."
    return f"{who}, ``{e['title']},'' {e['howpublished']}, {when}."


def ranges(numbers: list[int]) -> str:
    """[1], [3]--[5] as the cite package writes it."""
    out, n = [], sorted(numbers)
    while n:
        k = 1
        while k < len(n) and n[k] == n[0] + k:
            k += 1
        out += [f"[{n[0]}]--[{n[k - 1]}]"] if k > 2 else [f"[{x}]" for x in n[:k]]
        n = n[k:]
    return ", ".join(out)


def build() -> Path:
    main = clean((HERE / "main.tex").read_text(encoding="utf-8"))
    title = re.search(r"\\title\{(.*?)\}\n", main, re.S)[1].replace("\\\\", " ")
    author = re.search(r"\\IEEEauthorblockN\{(.*?)\}\n\\IEEEauthorblockA\{(.*)\}\}\n", main, re.S)
    body = main[main.index("\\maketitle") + 10: main.index("\\bibliographystyle")]
    read = lambda m: clean((HERE / f"{m[1]}.tex").read_text(encoding="utf-8"))
    for _ in range(2):  # the sections, then the tables in them
        body = re.sub(r"\\input\{(.*?)\}", read, body)
    numbers = dict(re.findall(r"\\newcommand\{\\(\w+)\}\{(.*)\}", (HERE / "numbers.tex").read_text(encoding="utf-8")))
    used = {k for k in numbers if re.search(rf"\\{k}(?![A-Za-z])", body)}
    for k in sorted(numbers, key=len, reverse=True):
        body = re.sub(rf"\\{k}(?![A-Za-z])(\{{\}})?", lambda m: numbers[k], body)

    # citations in the order of their first appearance
    bib = entries((HERE / "references.bib").read_text(encoding="utf-8"))
    order: list[str] = []
    def cite(m):
        keys = [k.strip() for k in m[1].split(",")]
        if missing := [k for k in keys if k not in bib]:
            raise SystemExit(f"not in references.bib: {missing}")
        order.extend(k for k in keys if k not in order)
        return ranges([order.index(k) + 1 for k in keys])
    body = re.sub(r"\\cite\{(.*?)\}", cite, body, flags=re.S)
    if unused := [k for k in bib if k not in order]:
        raise SystemExit(f"never cited: {unused}")

    # numbers of sections, tables, figures and equations; labels
    labels, count, parts, now = {}, dict(section=0, subsection=0, table=0, figure=0, equation=0), [], ""
    def heading(m):
        kind, star, text = m[1], m[2], m[3]
        label = re.match(r"\s*\\label\{(.*?)\}", body[m.end():])
        if star:
            return f"\n\nHEAD2 {text}\n\n"
        count[kind] += 1
        if kind == "section":
            count["subsection"] = 0
        n = ROMAN[count["section"]] if kind == "section" else "ABCDEFGHIJ"[count["subsection"] - 1]
        if label:
            labels[label[1]] = ROMAN[count["section"]] + ("" if kind == "section" else f"-{n}")
        return f"\n\nHEAD{2 if kind == 'section' else 3} {n}. {text}\n\n"
    body = re.sub(r"\\(section|subsection)(\*?)\{(.*?)\}", heading, body)

    def equation(m):
        count["equation"] += 1
        if label := re.search(r"\\label\{(.*?)\}", m[1]):
            labels[label[1]] = f"({count['equation']})"
        return f"\n\nEQOPEN{count['equation']}\n\n$${re.sub(chr(92) * 2 + 'label{.*?}', '', m[1]).strip()}$$\n\nEQCLOSE{count['equation']}\n\n"
    body = re.sub(r"\\begin\{equation\}(.*?)\\end\{equation\}", equation, body, flags=re.S)

    def caption(t):
        """The caption with balanced braces."""
        i = t.index("\\caption{") + 9
        depth, k = 1, i
        while depth:
            depth += {"{": 1, "}": -1}.get(t[k], 0)
            k += 1
        return t[i:k - 1], t[:i - 9] + t[k:]
    def floating(m):
        kind, wide, t = m[1], m[2], m[3]
        count[kind] += 1
        n = ROMAN[count[kind]] if kind == "table" else str(count[kind])
        labels[re.search(r"\\label\{(.*?)\}", t)[1]] = n
        cap, t = caption(t)
        t = re.sub(r"\\label\{.*?\}|\\centering|\\footnotesize|\\setlength\{.*?\}\{.*?\}|\\vspace\{.*?\}|\\cmidrule(\(\w+\))?\{.*?\}|\[t\]", "", t)
        t = re.sub(r"\\parbox\{\\columnwidth\}\{(.*)\}", r"\1", t, flags=re.S)
        if kind == "figure":
            image = re.search(r"\\includegraphics\[.*?\]\{(.*?)\}", t)[1]
            if not all((HERE / "figures" / f"{image}.{x}").exists() for x in ("svg", "pdf")):
                raise SystemExit(f"no figure {image}")
            return f"\n\nFIGOPEN {image}\n\nCAP Fig. {n}. {cap}\n\nFIGCLOSE\n\n"
        return f"\n\nTABOPEN{'WIDE' if wide else ''}\n\nCAP Table {n}: {cap}\n\n{t}\n\nTABCLOSE\n\n"
    body = re.sub(r"\\begin\{(table|figure)(\*?)\}(.*?)\\end\{\1\*?\}", floating, body, flags=re.S)
    body = body.replace("\\begin{proposition}", "\n\n\\emph{Proposition 1:} ").replace("\\end{proposition}", "\n\n").replace("\\begin{IEEEproof}", "\n\n\\emph{Proof:} ").replace("\\end{IEEEproof}", " $\\blacksquare$\n\n")
    body = body.replace("\\begin{abstract}", "\n\nABSOPEN\n\n\\emph{Abstract}---").replace("\\end{abstract}", "\n\nABSCLOSE\n\n")
    body = body.replace("\\begin{IEEEkeywords}", "\n\nABSOPEN\n\n\\emph{Index Terms}---").replace("\\end{IEEEkeywords}", "\n\nABSCLOSE\n\n")
    body = re.sub(r"\\label\{.*?\}", "", body)
    def ref(m):
        if m[2] not in labels:
            raise SystemExit(f"no label {m[2]}")
        return labels[m[2]]
    body = re.sub(r"\\(ref|eqref)\{(.*?)\}", ref, body)
    body = re.sub(r"\\mbox\{(.*?)\}", r"\1", body)

    page = pandoc(body)
    if left := set(re.findall(r"\\[A-Za-z]+", re.sub(r"<annotation.*?</annotation>", "", page, flags=re.S))):
        raise SystemExit(f"LaTeX left over: {left}")
    line = lambda pattern, new: re.sub(rf"<p>{pattern}</p>", new, page, flags=re.S)
    page = page.replace("(<math", "(&#8288;<math").replace("\u2009", "\u202f")  # no line break after a bracket or before a unit
    page = line(r"HEAD(\d) (.*?)", r"<h\1>\2</h\1>")
    page = line(r"EQOPEN(\d+)", '<div class="eq">')
    page = line(r"EQCLOSE(\d+)", r"<span>(\1)</span></div>")
    page = line(r"FIGOPEN (\w+)", lambda m: f'<figure><img src="{(HERE / "figures" / m[1]).as_uri()}.svg">')
    page = line(r"FIGCLOSE", "</figure>")
    page = line(r"TABOPENWIDE", '<div class="tab wide">')
    page = line(r"TABOPEN", '<div class="tab">')
    page = line(r"TABCLOSE", "</div>")
    page = line(r"ABSOPEN", '<div class="abstract">')
    page = line(r"ABSCLOSE", "</div>")
    page = line(r"CAP (.*?)", r'<p class="cap">\1</p>')
    refs = pandoc("\n\n".join(f"{{}}[{i}] {reference(bib[k])}" for i, k in enumerate(order, 1)))
    who = f"{author[1]}<br>" + "<br>".join(html.escape(x.replace("{}", "").strip()) for x in re.sub(r"\\textit\{(.*?)\}", r"\1", author[2]).split("\\\\"))
    doc = (f'<!doctype html><html lang="en"><meta charset="utf-8"><title>Preview</title><style>{CSS}</style><p class="draft">DRAFT. Preview without LaTeX, made with preview.py. The final layout comes from main.tex.</p>'
           f'<div id="title"><h1>{html.escape(title)}</h1><p>{who}</p></div><div id="text">{page}<h2>References</h2><div class="refs">{refs}</div></div></html>')
    out = HERE / "preview.pdf"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        src = Path(d) / "paper.html"
        src.write_text(doc, encoding="utf-8")
        out.unlink(missing_ok=True)
        subprocess.run([BROWSER, "--headless", "--disable-gpu", f"--user-data-dir={d}/profile", "--no-pdf-header-footer", "--allow-file-access-from-files", f"--print-to-pdf={out}", src.as_uri()], capture_output=True, timeout=90)
    if not out.exists():
        raise SystemExit("the browser wrote no PDF")
    words = len(re.sub(r"<[^>]+>", " ", re.sub(r"<math.*?</math>", " x ", page, flags=re.S)).split())
    print(f"{out.name}: {len(order)} references, {count['table']} tables, {count['figure']} figures, {count['equation']} equations, about {words} words without references")
    print("generated numbers that the text does not use:", ", ".join(sorted(set(numbers) - used)) or "none")
    return out


if __name__ == "__main__":
    if not PANDOC or not BROWSER:
        raise SystemExit("pandoc and Edge or Chrome are needed")
    build()
