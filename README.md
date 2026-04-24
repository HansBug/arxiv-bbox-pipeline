# arxiv-bbox-pipeline

Extract **pixel-precise bounding boxes** for *figures*, *figure+caption*,
*tables*, *table+caption*, *equations*, *algorithms* and *listings* from
arXiv LaTeX sources — while rendering each paper page as a clean image
**with no visible markers injected on the page**. The output is an
object-detection dataset ready to train YOLO (or any other detector) on
scientific-document layout.

The precision comes from *instrumenting the LaTeX compile itself*:
`\pdfsavepos` whatsits (via the `zref-savepos` package) are emitted around
every structural element, and `\includegraphics` is wrapped in `\sbox` so we
know each image's exact width/height/depth. The whatsits are **invisible** —
they produce no printable glyphs and do not change page layout — so a
detector trained on the output cannot cheat by spotting a watermark, coloured
rectangle, or injected glyph.

---

## Why not "just rasterize and run a classical CV heuristic"?

Because heuristics that look for "a grid of horizontal rules" (for tables) or
"a big image block" (for figures) are noisy in both directions: they miss
pgfplots / tikz drawings, they mis-label tables without \hline, they split
subfigures, they confuse equations with text. By talking to the LaTeX
compiler we get **category-correct, caption-aware, subfigure-merged** bboxes
that match the author's semantic intent.

---

## Highlights

- Zero visual change to the page: hooks emit `\pdfsavepos` whatsits only.
- Subfigure-aware: multiple `\includegraphics` inside a single `figure` env
  get merged into one *figure* bbox (plus one *figure_cap* bbox including the
  caption).
- Float-safe: start marks are injected *inside* the float's internal vbox so
  their positions track the float's final placement on the page (e.g. when
  `[t]` pushes a figure to the top of a later page).
- `wrapfigure`, `sidewaysfigure`, `SCfigure`, `tikzpicture`, `pgfpicture`,
  `lstlisting`, `verbatim`, `minted`, `algorithm`, `equation`, `align`,
  `gather`, `multline`, `eqnarray`, `displaymath` are all recognised.
- Column-aware: each mark also records `\linewidth` / `\columnwidth` /
  `\textwidth` so the pipeline correctly restricts a float to its column in
  two-column layouts.
- Caption detection via regex over extracted PDF text; "Figure N:" / "Table
  N:" / "图" / "表" patterns supported (falls back to content cluster if no
  caption is found).

---

## Repo layout

```
arxiv-bbox-pipeline/
├── README.md               – you are here
├── LICENSE                 – MIT
├── AGENTS.md               – conventions for AI agents (Claude, Codex, ...)
├── requirements.txt        – Python deps (pymupdf, Pillow, requests)
├── src/
│   └── bboxmark.sty        – the invisible LaTeX instrumentation package
├── scripts/
│   ├── arxiv_fetch.py      – download + extract arXiv source tarball
│   ├── pipeline.py         – instrument + compile + extract + render + label
│   ├── build_dataset.py    – aggregate per-paper output into YOLO dataset
│   ├── debug_page.py       – dump marks / bboxes / PDF content for one page
│   ├── calibrate.py        – coord-system sanity check on a minimal tex
│   ├── probe_pdf_images.py – pymupdf image / drawing probing helper
│   └── run_all.sh          – run pipeline.py over every paper in papers/
├── papers/                 – arXiv source trees (gitignored, regenerate)
├── out/                    – per-paper rendered pages + labels + vis (gitignored)
└── dataset/                – consolidated YOLO dataset (gitignored)
```

---

## Requirements

The pipeline has three layers of dependencies; the LaTeX side is the one
that needs the most care because every arXiv paper ships its own preamble.

## Status (2026-04-24)

The bbox extraction has two LaTeX-native precision paths:

1. **Floats** (`figure`/`figure*`/`table`/`table*`/`algorithm`): the `bboxmark`
   package patches `\@endfloatbox` so that, once LaTeX closes the float's
   internal vbox, the *exact* w/h/d of `\@currbox` is written to `.bboxinfo`.
   Combined with the start-mark whatsit placed at the top of the vbox, the
   Python side reconstructs `bbox = (start_x, start_y, start_x + w, start_y + h + d)`.
   This is the same measurement LaTeX itself uses for page layout.
2. **Display math** (`equation`/`equation*`/`displaymath`): `\RenewEnviron`
   from the `environ` package captures the body into `\BODY`, and
   `\sbox{\bbox@mbox}{$\displaystyle\BODY$}` measures the *tight* math box.
   A zero-width `\rlap{\hbox{\zsavepos}}` whatsit is placed at the left edge
   of the math inside the re-rendered equation; bbox = `(x, y - h, x + w, y + d)`.
3. `\includegraphics` is wrapped in `\sbox` for the same reason.
4. Multi-row math (`align`/`gather`/…), `lstlisting`, `tikzpicture`,
   `wrapfigure` use start/end env marks; the Python pipeline unions
   line-level PDF content in the mark range (falls back to content detection
   when `\sbox` measurement is infeasible).

Verified: rendering an arxiv paper with and without `\usepackage{bboxmark}`
produces **byte-identical page pixels** (see `scripts/diff_pdfs.py`). The
instrumentation adds only invisible `\pdfsavepos` whatsits and immediate
writes to an external file.

Known quirks:

- `\RenewEnviron{align}` / `\RenewEnviron{gather}` etc. are not attempted —
  amsmath's internal `\halign` machinery doesn't survive being re-emitted
  inside a measurement box. These envs use start/end marks + line-level
  content union instead.
- Float h/d reported by `\@currbox` is natural-box dimensions; for floats
  whose content has been pushed below (e.g. `\vfill` inside), the bbox may
  exclude some bottom whitespace that LaTeX considers outside the vbox.

### 1. Python

```bash
pip install -r requirements.txt
# → pymupdf >= 1.22, Pillow >= 9.0, requests >= 2.25
```

Tested with CPython 3.8 and 3.10.

### 2. LaTeX toolchain

A working **`pdflatex`** is required. The pipeline was developed and
verified against **TeX Live 2026** via **TinyTeX**, but any mainstream
TeX Live install (including the `texlive-full` Debian/Ubuntu package,
MacTeX on macOS, or the official TeX Live installer on Windows) works.

Minimum command on the `pdflatex` executable: it must support `\pdfsavepos`
/ `\pdflastxpos` / `\pdflastypos` (standard pdfTeX since 2004).

#### 2a. Install TinyTeX (recommended, smallest footprint)

```bash
# Linux / macOS
wget -qO- "https://yihui.org/tinytex/install-bin-unix.sh" | sh
# Windows: see https://yihui.org/tinytex/

export PATH="$HOME/.TinyTeX/bin/x86_64-linux:$PATH"   # add to your shell rc
pdflatex --version   # sanity check, should print "pdfTeX ..."
```

#### 2b. Install the LaTeX packages bboxmark.sty itself needs

`src/bboxmark.sty` directly `\RequirePackage`s:

- `zref-savepos`
- `zref-abspage`
- `etoolbox`
- `xparse` (only for argument parsing; provided by `l3packages`)

All four are in `scheme-basic` / `scheme-minimal`, so on any reasonable
TeX Live install they are already available. With TinyTeX (which is
minimal) run:

```bash
tlmgr install zref etoolbox l3packages
```

#### 2c. Install the LaTeX packages arXiv sources typically need

This is the bulky part. arXiv papers pull in hundreds of style files
between them. **The simplest way to cover ~95 % of papers is:**

```bash
tlmgr install scheme-medium
```

That brings in ~500 MB of packages, including all the usual suspects
(hyperref, amsmath, amssymb, booktabs, graphicx, tikz, pgfplots, xcolor,
listings, subcaption, subfigure, subfig, wrapfig, multirow, float,
cleveref, natbib, biblatex, ...).

If `scheme-medium` is too much, the minimum the bundled 19-paper test
corpus needs on top of `scheme-basic` is:

<details><summary>Full per-package install list (click)</summary>

```bash
tlmgr install \
  algorithms algorithm2e minted listings \
  amsmath amsfonts amssymb mathtools mathrsfs bbm-macros \
  hyperref cleveref caption subcaption subfigure subfig \
  geometry natbib biblatex biber titling fancyhdr titlesec \
  tabularx tabulary booktabs multirow array colortbl \
  threeparttable enumitem \
  graphicx mwe eso-pic overpic tikzfill pgfplots \
  appendix needspace placeins ragged2e marginnote \
  lettrine capt-of siunitx units nicefrac \
  dirtytalk frankenstein xurl lipsum zlmtt \
  chngcntr tocloft forloop stackengine scalerel \
  bbding pdfcprot csvsimple float wrapfig mdframed \
  xifthen revtex4-1 bold-extra eepic \
  lmodern newtx times helvetica courier \
  xcolor xcolor-material soul \
  subfiles nicefrac units microtype \
  cvpr_eso  # if you compile old CVPR papers
```

Most of these are no-ops if already installed via `scheme-medium`; the
command is idempotent.

</details>

#### 2d. Dealing with missing packages at compile time

If a paper fails to compile, the pipeline prints:

```
[compile] FAILED — no PDF produced
```

and the `.log` under the paper's source directory contains the real error,
almost always one of:

```
! LaTeX Error: File `something.sty' not found.
! LaTeX Error: File `someclass.cls' not found.
```

Look it up and install:

```bash
# find which tlmgr package provides a file
tlmgr search --global --file something.sty

# install the package it suggests
tlmgr install <package-name>

# re-run
python3 scripts/pipeline.py papers/<arxiv_id>
```

For truly missing / obsolete packages (e.g. `balance.sty`, which has been
removed from CTAN), drop a **minimal stub** into
`~/.TinyTeX/texmf-local/tex/latex/local/` so LaTeX stops complaining:

```latex
%% ~/.TinyTeX/texmf-local/tex/latex/local/balance.sty
\NeedsTeXFormat{LaTeX2e}
\ProvidesPackage{balance}[2026/04/24 stub]
\newcommand{\balance}{}
```

Then `mktexlsr` and re-run.

### 3. Other tools

- `git`, `gh` — only needed to clone / push this repo.
- `rsync`, `tar`, `gzip` — for arxiv source extraction (all in coreutils /
  BSD userland).

---

## Quick start

```bash
# clone
git clone https://github.com/HansBug/arxiv-bbox-pipeline.git
cd arxiv-bbox-pipeline

# python deps
pip install -r requirements.txt

# make sure pdflatex is available
pdflatex --version

# optional: installs most needed latex packages
tlmgr install scheme-medium

# grab a paper (by arxiv id)
python3 scripts/arxiv_fetch.py 1706.03762

# run the full pipeline on it
python3 scripts/pipeline.py papers/1706.03762

# look at the overlays for visual verification
ls out/1706.03762/vis/

# when you have a few papers done, aggregate into a YOLO dataset
python3 scripts/build_dataset.py --val-ratio 0.15
cat dataset/dataset.yaml
```

Train with a YOLO implementation of your choice:

```python
from ultralytics import YOLO
m = YOLO("yolov8n.pt")
m.train(data="dataset/dataset.yaml", epochs=50, imgsz=1280)
```

---

## How it works

### 1. LaTeX instrumentation (`src/bboxmark.sty`)

Loaded via `\usepackage{bboxmark}`. The pipeline injects this `\usepackage`
automatically right after `\documentclass` in the main `.tex`.

At compile time, every structural element of interest gets bracketed by two
`\pdfsavepos`-powered whatsits:

```latex
\begin{figure}[t]   <-- patched: \figure{\@float{figure}} + \bbox@mark{figure_cap}{start}
  \centering
  \includegraphics[width=0.8\linewidth]{fig.pdf}  <-- patched:
                        %  \sbox measures w/h/d
                        %  \zsavepos records baseline-left position
  \caption{...}
\end{figure}       <-- \AtEndEnvironment: \bbox@mark{figure_cap}{end}
```

Crucially:

- The whatsits write nothing visible to the page. Their only effect is to
  cause `pdftex` to emit `\zref@newlabel{<id>}{\posx{..}\posy{..}\abspage{N}}`
  into the `.aux` file at shipout.
- For floats, the naive `\AtBeginEnvironment` fires *before* the float opens
  its internal vbox, so the recorded position ends up in the outer text flow
  instead of the float. We work around this by patching `\figure`, `\table`,
  `\algorithm` (and their `*` variants) to consume their placement argument
  and then emit the start mark — placing it inside the vbox where it
  correctly moves with the float's placement.
- For `\includegraphics`, we first `\sbox` the image to read its exact
  width / height / depth, then `\rlap{\zsavepos{…}}\usebox` so the whatsit
  sits at the image's baseline-left corner *after* centering has been
  applied.
- Each mark also writes the current `\linewidth`, `\columnwidth`,
  `\textwidth` to a sibling `.bboxinfo` file, which the pipeline reads to
  know the horizontal extent of the enclosing column.

### 2. Compile

`pdflatex` is run twice so `zref` positions converge into the `.aux`. No
third pass is needed because `zref-savepos` only depends on the prior run.

### 3. Coordinate conversion

pdfTeX reports positions in TeX sp (`= 1/65536 TeX pt = 1/65536 × 1/72.27 in`),
with origin at the upper-left of the page. PDF/PostScript uses bp (`1/72 in`).
The 72.27 ↔ 72 factor matters for 1 % accuracy — ignore it and a bbox can be
3–6 px off on a 1650-px-tall page. See `tex_pt_to_pdf_pt` and
`tex_sp_to_pdf_bbox` in `scripts/pipeline.py`.

### 4. Bbox assembly

For each page the pipeline:

1. Collects every **IMG rect** on that page (exact, from instrumentation).
2. For each `figure_cap` env on the page:
   - `figure_cap` bbox = union of all PDF content blocks whose y-center is
     in the env's y-range *and* whose x-center is in the enclosing column.
   - `figure` bbox = union of the IMG rects inside that env, plus any tikz /
     pgfpicture subfigs absorbed from its range (so a 3-panel figure gives
     *one* `figure` box, not three).
3. For each `table_cap` env, same approach; the "Table N:" caption block is
   identified by regex and excluded to derive the `table` (no-caption) bbox.
4. For `wrapfigure` / `wraptable`, the env y-range is unreliable (marks land
   in outer paragraph flow), so the pipeline instead keeps IMGs / tikz inside
   the wrap's x-range and searches for a nearby caption text block below them.
5. For standalone IMGs with no enclosing figure env (e.g. `\includegraphics`
   dropped in raw text), search below the image for "Figure N:" to build a
   figure_cap.
6. For `equation`, `listing`, `algorithm`: env y-range ∩ column x-range ∩
   PDF content → the bbox.

### 5. Render + label

- Each page is rasterized with `pymupdf` at 150 DPI into `out/<paper>/images/`.
- YOLO labels (normalized cx/cy/w/h) go into `out/<paper>/labels/`.
- A coloured overlay preview goes into `out/<paper>/vis/` for a human to
  eyeball-verify (see "Visual verification" below).

### 6. Dataset

`build_dataset.py` hashes each page stem and splits deterministically into
`train/` and `val/` (default 85/15), writes `dataset.yaml` in the Ultralytics
YOLO format. You can drop this straight into `ultralytics`, `yolov5`, or any
compatible trainer.

---

## Classes

| id | name         |
|----|--------------|
| 0  | figure       |
| 1  | figure_cap   |
| 2  | table        |
| 3  | table_cap    |
| 4  | equation     |
| 5  | listing      |
| 6  | algorithm    |

Overlay colours used by the visualisation:

| class      | colour      |
|------------|-------------|
| figure     | blue        |
| figure_cap | red         |
| table      | green       |
| table_cap  | orange      |
| equation   | purple      |
| listing    | brown       |
| algorithm  | amber       |

---

## Visual verification

Every page written to `out/<paper>/images/` has a sibling in
`out/<paper>/vis/` with coloured rectangles overlaid. This was used
extensively during development to catch issues like the start-mark being
placed outside a float's internal vbox, or sub-images not being merged into a
single `figure` bbox.

Open a random batch of them and scroll — if a box is obviously wrong, run:

```bash
python3 scripts/debug_page.py papers/<arxiv_id> <page_number>
```

to dump every mark, every computed env range, every PDF content block and
every derived bbox for that page.

---

## Known failure modes

- **Missing LaTeX package** → `pdflatex` emits
  `! LaTeX Error: File ‘foo.sty’ not found.` and the pipeline prints
  `[compile] FAILED`. Install via `tlmgr install foo` (or look up the
  container package via `tlmgr search --global --file foo.sty`).
- **Exotic class files** (`deepseek.cls`, old CVPR templates…) sometimes
  reference packages that no longer exist on CTAN. Those papers currently
  fall through. A lightweight stub can be added under
  `~/.TinyTeX/texmf-local/tex/latex/local/` as a workaround (the repo ships
  such a stub for the long-obsolete `balance.sty`).
- **Pure tikz figures with no `\includegraphics`** — coverage is still OK
  because we fall back to the PDF vector-drawing rects, but the bbox may be
  slightly looser than for raster / vector-image figures.
- **Multi-page figures / tables** — the bbox on the start-page covers from
  the top of the page's content down to the end of the page; on the end-page
  it covers from page top down to the end mark. No explicit test coverage
  yet, so manually audit multi-page floats.

---

## Current reference corpus

Bundled test corpus (run `scripts/run_all.sh` after fetching with
`arxiv_fetch.py` to reproduce):

| arXiv id    | paper            | domain       |
|-------------|------------------|--------------|
| 1312.6114   | VAE              | ML           |
| 1503.02531  | Distillation     | ML           |
| 1512.03385  | ResNet           | CV           |
| 1706.03762  | Attention        | NLP / ML     |
| 1706.09516  | (policy / RL)    | RL           |
| 1807.01232  | (misc)           | —            |
| 1902.04705  | (misc)           | —            |
| 1911.00359  | CCNet            | NLP          |
| 2004.03545  | (CVPR submission)| CV           |
| 2004.10934  | YOLOv4           | CV           |
| 2006.11239  | DDPM             | ML / CV      |
| 2008.12817  | Neutron-star EOS | physics      |
| 2010.11929  | ViT              | CV           |
| 2103.00020  | CLIP             | vision+text  |
| 2106.09685  | LoRA             | NLP          |
| 2201.11903  | Chain-of-Thought | NLP          |
| 2208.03188  | BlenderBot3      | NLP          |
| 2310.06825  | Mistral          | NLP          |
| 2405.04535  | CSSVD            | CV / plant   |

**250 pages** with ≥ 1 label, class distribution:

```
figure       169
figure_cap   168
table        153
table_cap    160
equation     104
algorithm     10
```

---

## License

MIT — see `LICENSE`.

---

## Acknowledgements

- [`zref`](https://ctan.org/pkg/zref) — the clever package that made all this
  possible without patching pdfTeX.
- [`pymupdf`](https://pymupdf.readthedocs.io/) — fast, accurate PDF page
  rendering and content extraction.
- arXiv authors for releasing reproducible LaTeX sources.
