# AGENTS.md

Conventions for AI coding assistants (Claude Code, Codex, Cursor, ...) working
in this repo. This file is **read by agents**; humans can read it too but the
README is a friendlier starting point.

## Big picture

The goal of this project is to produce **pixel-precise** bounding boxes for
structural elements (figure / figure+caption / table / table+caption /
equation / algorithm / listing) from arXiv LaTeX sources, **without**
injecting any visible markers into the rendered PDF page. A downstream YOLO
(or similar) detector must learn to find these elements from page appearance
alone — no watermarks, no coloured rectangles, no injected glyphs.

Keep that in mind when modifying `src/bboxmark.sty`: **any change that adds a
printable glyph to the page is a correctness regression**, even if every
existing bbox still matches its target. The test for "does this package
produce visible output?" is: compile `src/test_min.tex` with and without
`\usepackage{bboxmark}` and diff the two PDFs. They should be byte-identical
(or at most differ in metadata) modulo the fact that `bboxmark` produces
extra `\pdfsavepos` whatsits.

## Where logic lives

- **LaTeX side — `src/bboxmark.sty`**
  - `\bbox@mark{<cat>}{<role>}` is the single primitive. It
    (1) increments a counter, (2) calls `\zsavepos` with a new id,
    (3) writes a line `MARK id=… cat=… role=… lw=… cw=… tw=…` to
    `\jobname.bboxinfo`. That's it — no visible output.
  - `\bbox@hookenv{<env>}{<cat>}` wires an env with normal
    `\AtBeginEnvironment` / `\AtEndEnvironment`. Only safe for **non-float**
    envs (equation, lstlisting, tikzpicture, …).
  - `\bbox@patchfloat{<env>}{<cat>}` is the float-safe variant — it redefines
    the env's command (e.g. `\figure`) to consume its optional placement
    argument and then emit the start mark inside the float's internal vbox.
    Use this for `figure`, `figure*`, `table`, `table*`, `algorithm`, …
  - `\includegraphics` is redefined at `\AtBeginDocument`: first `\sbox` the
    image to read its dimensions, then `\rlap{\zsavepos{…}}` plus `\usebox`.
    The rlap ensures the whatsit is inside the horizontal list at the image's
    baseline-left, so post-centering placement is tracked correctly.

- **Python side — `scripts/pipeline.py`**
  - `parse_marks` reads `.aux` + `.bboxinfo`.
  - `derive_env_ranges` pairs start/end marks with a per-category stack.
  - `build_page_bboxes` turns marks + PDF content into `{cat, bbox}` records.
    Read this function top-to-bottom if you're debugging any bbox that looks
    wrong; the code path is explicit about how each class is derived.
  - `render_and_emit` rasterises pages, writes YOLO labels, produces vis
    overlays.

## Coordinate system gotchas

- pdfTeX records positions in **TeX sp** (`1/65536 × 1/72.27 in`); the PDF
  page uses **bp** (`1/72 in`). `tex_pt_to_pdf_pt` applies the 72.27 → 72
  factor. **Don't skip it** — a ResNet-size figure is ~3 px off at 150 DPI
  without this correction.
- pymupdf uses **top-left origin with y-down** for `page.rect`, `get_text`,
  `get_drawings`, `get_image_info`. The saved TeX y is **bottom-up**, so
  `tex_sp_to_pdf_y` = `page_h_pdf_pt - tex_pt_to_pdf_pt(sp/65536)`.
- `y_top < y_bot` in this codebase — both measured from the top of the page.

## Running tests / iterating

- Smoke test: `python3 scripts/pipeline.py papers/1706.03762` (Attention
  paper — 15 pages, a mix of tables/figures/equations). Should end with a
  `[bbox summary]` showing roughly `figure: 5, figure_cap: 5, equation: 5,
  table_cap: 4, table: 4`.
- Visual audit: open `out/1706.03762/vis/*.png`. Red = figure_cap, blue =
  figure, orange = table_cap, green = table, purple = equation, amber =
  algorithm, brown = listing.
- When a bbox looks wrong: `python3 scripts/debug_page.py
  papers/<arxiv_id> <page_no>` prints every parsed mark and every computed
  bbox for that page — the normal starting point for diagnosis.
- `src/test_min.tex` and `src/test_float2.tex` are minimal LaTeX files for
  isolating instrumentation bugs without waiting for full arxiv paper
  compiles.

## What NOT to do

- Do **not** add `\rule`, `\fbox`, `\colorbox`, `\framebox`, or any printable
  marker in `src/bboxmark.sty`. The whole point is invisibility.
- Do **not** commit compiled artifacts (`*.aux`, `*.pdf`, `*.log`, etc.) —
  `.gitignore` is already set up to exclude these.
- Do **not** commit the `papers/`, `out/`, `dataset/` directories. They are
  regeneratable and large.
- Do **not** hard-code paper paths in scripts; take them as CLI args.
- Do **not** paper over a compile failure by catching the exception. If
  `pdflatex` fails it's either (a) a missing LaTeX package — fix with
  `tlmgr install` and document in the README, or (b) a genuine bug in
  `bboxmark.sty` — fix it.

## Extending

- **New category**: add to `CLASS_LIST` in `scripts/pipeline.py` and add
  corresponding `\bbox@hookenv{newenv}{<cat>}` lines in `bboxmark.sty`.
  Update the class table in `README.md`.
- **New env to hook**: decide whether it is a float (`\@float{type}`-based)
  or a regular env. Floats need `\bbox@patchfloat`; regular envs use
  `\bbox@hookenv`. When in doubt, compile a minimal example and check
  whether the start mark's y-position matches the start of the rendered
  block.
- **Support a new graphics command** (e.g. `\includesvg`): wrap it like the
  existing `\includegraphics` — `\sbox` first, then `\rlap{\zsavepos{...}}`
  and `\usebox`.

## Style

- Python: prefer concise, readable code. Module-level constants `UPPER_SNAKE`.
  No type annotations required but are fine when they help.
- LaTeX: everything in `bboxmark.sty` must use `@` internal names (`\bbox@…`)
  so it doesn't pollute the user namespace. Wrap any new user-facing command
  in `\makeatletter … \makeatother` if it needs to be called from a `.tex`.
- Commit messages: plain English, imperative mood. Reference the failing
  paper ID in the subject when fixing a specific case, e.g.
  `fix: wrapfigure y-range for 2201.11903 chain-of-thought`.
