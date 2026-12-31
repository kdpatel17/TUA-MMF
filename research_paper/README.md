# Paper: Which Evidence Does a Message Carry?

IEEE conference format, **draft** of 2026-12-25. It covers all four studies of this repository, with the hub (`tuahub/`) in the centre.

| File | What it is |
|---|---|
| [preview.pdf](preview.pdf) | To read now: 6 pages, made without LaTeX. Line breaks and page count will differ a little from the real thing |
| [main.tex](main.tex), [sections/](sections/) | The paper |
| [references.bib](references.bib) | 40 references. What each one says, what it is used for, and how much of it I read: [note I05](../logs/notes/I05_references_of_the_paper.md) |
| [make_numbers.py](make_numbers.py) | Writes `numbers.tex`, `tables/` and `figures/` from `../results/*.json`. No result in the text is typed by hand |
| [preview.py](preview.py) | Makes `preview.pdf` with pandoc and Edge or Chrome. Stops if a citation, label, number or figure is missing |

## Build

There is no LaTeX on this computer, so **`main.tex` has not been compiled yet**. Upload this folder to Overleaf, or with TeX Live or MiKTeX:

```powershell
latexmk -pdf main.tex
```

After new results:

```powershell
python research_paper/make_numbers.py
```

```powershell
python research_paper/preview.py
```

## To do before a submission

1. **Read the closest rivals in full** and correct Sections I and II-C if needed. I could only read their abstracts: Li et al. 2020, Bu et al. 2021 and 2023 (three papers), Schäfer et al. 2024, Lin et al. 2005. The claim "we are not aware of one that also uses arrival times or that decides between the causes" depends on them.
2. **Compare with one of them.** The baselines are simple versions of published ideas. A reviewer will ask for a complete registration method, for example Bu and Zhou 2023.
3. **Test with real V2X messages.** Clocks, delays and position errors of the remote sender are simulated. This is the largest weakness.
4. Fill in the marked places: city, country, e-mail address or ORCID.
5. **AI disclosure.** IEEE requires that AI-generated content is named in the acknowledgment, with the system, the sections and how it was used ([policy](https://conferences.ieeeauthorcenter.ieee.org/author-ethics/guidelines-and-policies/submission-policies/)). A draft is in `sections/07_conclusion.tex`. Its last sentence says that you have checked everything. Confirm it only when that is true.
6. **Related work of your own.** The earlier TUA draft (`ChronoFusion_TA_Report/docs/paper`) treats a similar topic. If it is submitted or published, cite it here and tell the editors.
7. Check the page limit and the template of the conference. Some want 6 pages, some allow 8, and review may be anonymous.
