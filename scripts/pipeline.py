#!/usr/bin/env python3
"""
End-to-end pipeline:
  1. Locate main .tex (one with \\documentclass)
  2. Inject bboxmark.sty usage (copy .sty into src)
  3. Compile 2x with pdflatex
  4. Parse .aux + .bboxinfo -> per-mark (page, x_sp, y_sp) + (category, role)
  5. Pair start/end marks and IMG marks
  6. Render pages with pymupdf; analyze PDF content per page
  7. Build per-category bboxes (figure, figure_cap, table, table_cap, equation, listing)
     by fusing LaTeX marks with PDF content blocks.
  8. Emit YOLO labels + page images + overlay visualizations.

Usage:
  python3 pipeline.py <paper_src_dir> [--out <out_dir>] [--dpi 150]
"""
import argparse, os, re, shutil, subprocess, sys, json
from pathlib import Path
from collections import defaultdict
import fitz  # pymupdf
from PIL import Image, ImageDraw, ImageFont

SP_PER_PT = 65536.0
PIPELINE_ROOT = Path(__file__).resolve().parent.parent
STY_PATH = PIPELINE_ROOT / "src" / "bboxmark.sty"

# ---------------------- Phase 1 — locate main tex ----------------------
def find_main_tex(src_dir: Path) -> Path:
    """Return the main .tex file (first one with \\documentclass, preferring names like main/paper/ms)."""
    cand = []
    for p in src_dir.rglob("*.tex"):
        try:
            txt = p.read_text(errors="ignore")
        except Exception:
            continue
        # strip comments (simple: lines starting with %)
        stripped = re.sub(r"(?m)(^|[^\\])%.*$", r"\1", txt)
        if re.search(r"\\documentclass", stripped):
            cand.append(p)
    if not cand:
        raise SystemExit(f"[err] no .tex with \\documentclass in {src_dir}")
    # Prefer shorter paths (in top dir), and names containing 'main', 'paper', 'ms'
    def score(p: Path):
        name = p.stem.lower()
        depth = len(p.relative_to(src_dir).parts)
        hint = 0
        for kw, w in [("main", -3), ("paper", -2), ("arxiv", -1), ("ms", -1), ("manuscript", -2)]:
            if kw in name: hint += w
        return (depth, hint, len(name))
    cand.sort(key=score)
    return cand[0]

# ---------------------- Phase 2 — instrument ----------------------
def instrument(src_dir: Path, main_tex: Path):
    """Copy bboxmark.sty; inject \\usepackage{bboxmark} after \\documentclass."""
    dst_sty = src_dir / "bboxmark.sty"
    shutil.copy(STY_PATH, dst_sty)

    txt = main_tex.read_text(errors="ignore")
    if "bboxmark" in txt:
        return  # already done
    # Insert \usepackage{bboxmark} after the \documentclass line (accounting for options on same/next lines)
    m = re.search(r"\\documentclass(\[[^\]]*\])?\{[^}]*\}", txt)
    if not m:
        raise SystemExit("[err] could not find \\documentclass line")
    ins = m.end()
    new_txt = txt[:ins] + "\n\\usepackage{bboxmark}\n" + txt[ins:]
    main_tex.write_text(new_txt)
    print(f"[instr] injected \\usepackage{{bboxmark}} in {main_tex.name}")

# ---------------------- Phase 3 — compile ----------------------
def compile_pdf(src_dir: Path, main_tex: Path, timeout=300):
    cmd = ["pdflatex", "-interaction=nonstopmode", "-halt-on-error", "-file-line-error", main_tex.name]
    env = os.environ.copy()
    # Keep TEXINPUTS default by NOT setting it.
    for i in (1, 2):
        try:
            r = subprocess.run(cmd, cwd=src_dir, env=env, timeout=timeout,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        except subprocess.TimeoutExpired as e:
            print("[compile] timeout", e)
            return None
        out = r.stdout.decode(errors="ignore")
        if r.returncode != 0:
            # On first pass some papers have undefined cross-refs; second pass resolves them.
            # If pdflatex returns nonzero due to unrelated issues we still may have a pdf.
            print(f"[compile] pass {i} returncode={r.returncode}")
            # show last few lines
            tail = "\n".join(out.splitlines()[-15:])
            print(tail)
    pdf = main_tex.with_suffix(".pdf")
    if pdf.exists():
        return pdf
    return None

# ---------------------- Phase 4 — parse marks ----------------------
MARK_RE = re.compile(r"MARK id=(\S+) cat=(\S+) role=(\S+)(?: lw=(\S+))?(?: cw=(\S+))?(?: tw=(\S+))?")
IMG_RE  = re.compile(r"IMG id=(\S+) cat=(\S+) w=(\S+) h=(\S+) d=(\S+)")
DISPLAY_RE = re.compile(r"DISPLAY id=(\S+) cat=(\S+) w=(\S+) h=(\S+) d=(\S+)(?: lw=(\S+))?(?: cw=(\S+))?(?: tw=(\S+))?")
FLOAT_RE = re.compile(r"FLOAT id=(\S+) cat=(\S+) w=(\S+) h=(\S+) d=(\S+)")
PAPER_RE = re.compile(r"PAPER w=(\S+) h=(\S+)")
ZREF_RE = re.compile(r"\\zref@newlabel\{([^}]+)\}\{(.*)\}$")

def parse_marks(src_dir: Path, main_tex: Path):
    info_path = main_tex.with_suffix(".bboxinfo")
    aux_path = main_tex.with_suffix(".aux")
    if not info_path.exists() or not aux_path.exists():
        raise SystemExit(f"[err] missing aux/bboxinfo: {aux_path}, {info_path}")
    pos = {}
    for line in aux_path.read_text(errors="ignore").splitlines():
        m = ZREF_RE.match(line)
        if not m: continue
        lab, body = m.group(1), m.group(2)
        px = re.search(r"\\posx\{(-?\d+)\}", body)
        py = re.search(r"\\posy\{(-?\d+)\}", body)
        pg = re.search(r"\\abspage\{(\d+)\}", body)
        if px and py and pg:
            pos[lab] = (int(px.group(1)), int(py.group(1)), int(pg.group(1)))
    paper_w = paper_h = None
    marks = []
    for line in info_path.read_text(errors="ignore").splitlines():
        m = PAPER_RE.match(line.replace("PAPER", "").strip())
        m2 = PAPER_RE.search(line)
        if m2:
            paper_w = float(m2.group(1).rstrip("pt"))
            paper_h = float(m2.group(2).rstrip("pt"))
            continue
        m = MARK_RE.match(line)
        if m:
            def _pt(s):
                return float(s.rstrip("pt")) if s else None
            marks.append({"id": m.group(1), "cat": m.group(2), "role": m.group(3),
                          "lw_pt": _pt(m.group(4)), "cw_pt": _pt(m.group(5)), "tw_pt": _pt(m.group(6)),
                          "kind": "mark"})
            continue
        m = IMG_RE.match(line)
        if m:
            marks.append({"id": m.group(1), "cat": m.group(2), "kind": "img",
                          "w_pt": float(m.group(3).rstrip("pt")),
                          "h_pt": float(m.group(4).rstrip("pt")),
                          "d_pt": float(m.group(5).rstrip("pt"))})
            continue
        m = DISPLAY_RE.match(line)
        if m:
            def _pt(s):
                return float(s.rstrip("pt")) if s else None
            marks.append({"id": m.group(1), "cat": m.group(2), "kind": "display",
                          "w_pt": float(m.group(3).rstrip("pt")),
                          "h_pt": float(m.group(4).rstrip("pt")),
                          "d_pt": float(m.group(5).rstrip("pt")),
                          "lw_pt": _pt(m.group(6)), "cw_pt": _pt(m.group(7)), "tw_pt": _pt(m.group(8))})
            continue
        m = FLOAT_RE.match(line)
        if m:
            marks.append({"id": m.group(1), "cat": m.group(2), "kind": "float",
                          "w_pt": float(m.group(3).rstrip("pt")),
                          "h_pt": float(m.group(4).rstrip("pt")),
                          "d_pt": float(m.group(5).rstrip("pt"))})
    # Attach positions
    for x in marks:
        x["pos"] = pos.get(x["id"])
    return {"marks": marks, "paper_w_pt": paper_w, "paper_h_pt": paper_h}

# ---------------------- Phase 5 — pair + derive env ranges ----------------------
def derive_env_ranges(marks):
    """
    Walk marks in order; pair start/end per category with a stack.
    Return (ranges, imgs, displays):
      ranges   : list of {cat, start, end} for env-mark pairs
      imgs     : list of IMG-kind marks (from \\includegraphics)
      displays : list of DISPLAY-kind marks (from sbox-measured display math)
    """
    stack_per_cat = defaultdict(list)
    ranges = []
    imgs = []
    displays = []
    floats = []
    last_end_per_cat = defaultdict(list)  # to pair FLOAT to preceding end mark
    for i, m in enumerate(marks):
        if m["kind"] == "img":
            imgs.append(m); continue
        if m["kind"] == "display":
            displays.append(m); continue
        if m["kind"] == "float":
            floats.append(m); continue
        if m.get("role") == "start":
            stack_per_cat[m["cat"]].append(i)
        elif m.get("role") == "end":
            if stack_per_cat[m["cat"]]:
                si = stack_per_cat[m["cat"]].pop()
                ranges.append({"cat": m["cat"], "start": marks[si], "end": m})
                # also pair to most recent FLOAT record (which we don't know yet — after this loop we'll do it)
    # Link each FLOAT to the nearest preceding end mark range with matching cat
    # FLOAT entries in bboxinfo order come AFTER the corresponding env's end mark
    # (because \@endfloatbox fires after \AtEndEnvironment). So for each float,
    # find the most recent env range with matching cat (remapped) that hasn't
    # been linked yet.
    cat_of_captype = {"figure": "figure_cap", "figure*": "figure_cap",
                      "table": "table_cap", "table*": "table_cap",
                      "algorithm": "algorithm", "algorithm*": "algorithm"}
    by_cat = defaultdict(list)
    for r in ranges:
        by_cat[r["cat"]].append(r)
    consumed = set()
    for fl in floats:
        target_cat = cat_of_captype.get(fl["cat"], fl["cat"])
        # find first unconsumed range with matching category
        for r in by_cat.get(target_cat, []):
            if id(r) in consumed: continue
            r["float"] = fl
            consumed.add(id(r)); break
    return ranges, imgs, displays

# ---------------------- Phase 6 — coordinate conversion ----------------------
def sp_to_pdfpt(sp):
    """TeX sp -> TeX pt. (1 TeX pt = 1/72.27 inch; PDF pt = 1/72 inch = 1 bp.)"""
    return sp / SP_PER_PT

def tex_pt_to_pdf_pt(pt):
    # pdftex outputs coordinates in tex pt which equal PDF bp scaled slightly.
    # Actually pdftex writes positions using TeX pt but the PDF page units are bp (1/72in).
    # 1 TeX pt = 72.27/72 PDF pt. But we test empirically that pdftex \pdflastypos is
    # actually in TeX pt while PDF page heights are in PDF pt. Conversion factor:
    return pt * 72.0 / 72.27

def pdfpt_to_px(pt, dpi):
    return pt * dpi / 72.0

def tex_sp_to_pdf_bbox(x_sp, y_sp, w_pt, h_pt, d_pt, page_h_pdf_pt):
    """Convert a (baseline-anchored) TeX box position to PDF bbox (top-left origin, y-down)
    Returns (x1, y1, x2, y2) in PDF pt (bp).
    """
    x_tex_pt = sp_to_pdfpt(x_sp)
    y_tex_pt = sp_to_pdfpt(y_sp)
    x_pdf_pt = tex_pt_to_pdf_pt(x_tex_pt)
    # Y is from bottom of page in TeX sp; convert to from-top in PDF pt.
    y_from_bottom_pdf_pt = tex_pt_to_pdf_pt(y_tex_pt)
    y_from_top_pdf_pt = page_h_pdf_pt - y_from_bottom_pdf_pt
    w = tex_pt_to_pdf_pt(w_pt)
    h = tex_pt_to_pdf_pt(h_pt)
    d = tex_pt_to_pdf_pt(d_pt)
    x1 = x_pdf_pt
    x2 = x_pdf_pt + w
    y1 = y_from_top_pdf_pt - h  # top of box
    y2 = y_from_top_pdf_pt + d  # bottom of box
    return x1, y1, x2, y2

def tex_sp_to_pdf_y(y_sp, page_h_pdf_pt):
    y_tex_pt = sp_to_pdfpt(y_sp)
    return page_h_pdf_pt - tex_pt_to_pdf_pt(y_tex_pt)

# ---------------------- Phase 7 — PDF content analysis ----------------------
def page_content_blocks(page: fitz.Page):
    """Return list of {kind, bbox, text} for text LINES (finer than pymupdf's
    "blocks" mode, which sometimes merges an equation with the surrounding
    paragraph), plus image and vector-drawing rects."""
    blocks = []
    # text LINES (from dict mode)
    d = page.get_text("dict")
    for pb in d.get("blocks", []):
        if pb.get("type", 0) != 0: continue  # 0 = text block
        for line in pb.get("lines", []):
            bb = line.get("bbox")
            if not bb: continue
            x0, y0, x1, y1 = bb
            if x1 - x0 < 1 or y1 - y0 < 1: continue
            text = "".join(s.get("text", "") for s in line.get("spans", []))
            blocks.append({"kind": "text", "bbox": (x0, y0, x1, y1), "text": text})
    # images (raster)
    for inf in page.get_image_info(hashes=False, xrefs=True):
        bb = inf.get("bbox")
        if bb:
            blocks.append({"kind": "image", "bbox": bb})
    # vector drawings (tikz, table rules, etc.)
    for dr in page.get_drawings():
        r = dr.get("rect")
        if r is None: continue
        if r.width < 1 and r.height < 1: continue
        blocks.append({"kind": "draw", "bbox": (r.x0, r.y0, r.x1, r.y1)})
    return blocks

def union_bbox(bbs):
    xs0 = [b[0] for b in bbs]; ys0 = [b[1] for b in bbs]
    xs1 = [b[2] for b in bbs]; ys1 = [b[3] for b in bbs]
    return (min(xs0), min(ys0), max(xs1), max(ys1))

def rect_overlaps_y(r, y_top, y_bot, tol=0):
    # r = (x0,y0,x1,y1) with y0=top, y1=bottom (pdf top-left origin)
    return not (r[3] < y_top - tol or r[1] > y_bot + tol)

def rect_center_in_y(r, y_top, y_bot):
    cy = 0.5 * (r[1] + r[3])
    return y_top <= cy <= y_bot

# ---------------------- Phase 8 — category bbox build ----------------------
def build_page_bboxes(page: fitz.Page, env_ranges, imgs, paper_h_pdf_pt, page_idx1, verbose=False, displays=None):
    """
    Build category bboxes for this page.
    Categories produced: figure, figure_cap, table, table_cap, equation, listing.
    Strategy:
      - For IMG marks on this page: bbox = exact rect from (pos + w/h/d). Category 'figure'.
      - For figure env ranges on this page: bbox = union of PDF content blocks whose
        y-center falls within the env's [y_top, y_bot] on this page.
      - For table env ranges: similar, category 'table_cap'; table (no caption) = table_cap
        minus the caption text block (find "Table N:" block).
      - For figure_cap: from figure env range (same as table approach).
      - Equation/listing: from env range + text/draw content in that y range.
    """
    blocks = page_content_blocks(page)
    page_w = page.rect.width
    page_h = page.rect.height
    displays = displays or []

    out = []  # list of dicts: cat, bbox (pdf pt, top-left origin)

    # Precise DISPLAY-math bboxes — from sbox-measured w/h/d + whatsit position.
    # No PDF content heuristics needed: LaTeX's own layout gives us exact coords.
    for disp in displays:
        if disp.get("pos") is None: continue
        x_sp, y_sp, pg = disp["pos"]
        if pg != page_idx1: continue
        x_pt = tex_pt_to_pdf_pt(sp_to_pdfpt(x_sp))
        y_pt_bottom = tex_pt_to_pdf_pt(sp_to_pdfpt(y_sp))
        y_baseline_from_top = page_h - y_pt_bottom
        w_pt = tex_pt_to_pdf_pt(disp["w_pt"])
        h_pt = tex_pt_to_pdf_pt(disp["h_pt"])
        d_pt = tex_pt_to_pdf_pt(disp["d_pt"])
        x1 = x_pt
        x2 = x_pt + w_pt
        y1 = y_baseline_from_top - h_pt
        y2 = y_baseline_from_top + d_pt
        x1 = max(0, min(page_w, x1)); x2 = max(0, min(page_w, x2))
        y1 = max(0, min(page_h, y1)); y2 = max(0, min(page_h, y2))
        if x2 - x1 < 2 or y2 - y1 < 2: continue
        out.append({"cat": "equation", "bbox": (x1, y1, x2, y2),
                    "src": f"DISPLAY:{disp['id']}"})
        # equation_line: extend x to full column based on recorded textwidth
        tw = disp.get("tw_pt")
        if tw:
            tw_pdf = tex_pt_to_pdf_pt(tw)
            # Display math is centered within the textblock: line extends from
            # math_cx - tw/2 to math_cx + tw/2
            cx = 0.5 * (x1 + x2)
            lx1 = max(0, cx - tw_pdf / 2)
            lx2 = min(page_w, cx + tw_pdf / 2)
            out.append({"cat": "equation_line", "bbox": (lx1, y1, lx2, y2),
                        "src": f"DISPLAY:{disp['id']}-line"})

    # Precise IMG bboxes (category 'figure') — collect raw rects this page
    img_rects_this_page = []
    for im in imgs:
        if im["pos"] is None: continue
        x_sp, y_sp, pg = im["pos"]
        if pg != page_idx1: continue
        x1,y1,x2,y2 = tex_sp_to_pdf_bbox(x_sp, y_sp, im["w_pt"], im["h_pt"], im["d_pt"], paper_h_pdf_pt)
        x1 = max(0, min(page_w, x1)); x2 = max(0, min(page_w, x2))
        y1 = max(0, min(page_h, y1)); y2 = max(0, min(page_h, y2))
        if x2 - x1 < 2 or y2 - y1 < 2: continue
        img_rects_this_page.append({"id": im["id"], "bbox": (x1, y1, x2, y2)})

    # Helper: compute y-range / x-range for an env range on this page
    def env_ranges_on_page(er):
        sm, em = er["start"], er["end"]
        if sm["pos"] is None or em["pos"] is None: return None
        spg = sm["pos"][2]; epg = em["pos"][2]
        lo_pg = min(spg, epg); hi_pg = max(spg, epg)
        if page_idx1 < lo_pg or page_idx1 > hi_pg: return None
        # y range
        if spg == page_idx1:
            y_start_pdf = tex_sp_to_pdf_y(sm["pos"][1], paper_h_pdf_pt)
        else:
            y_start_pdf = 0.0
        if epg == page_idx1:
            y_end_pdf = tex_sp_to_pdf_y(em["pos"][1], paper_h_pdf_pt)
        else:
            y_end_pdf = page_h
        y_top = min(y_start_pdf, y_end_pdf)
        y_bot = max(y_start_pdf, y_end_pdf)
        pad = 3.0
        y_top -= pad; y_bot += pad
        # x range from start mark
        x_start_pdf = tex_pt_to_pdf_pt(sp_to_pdfpt(sm["pos"][0])) if sm["pos"] else None
        lw = sm.get("lw_pt") if isinstance(sm, dict) else None
        x_end_pdf = (x_start_pdf + tex_pt_to_pdf_pt(lw)) if (x_start_pdf is not None and lw) else None
        return {"y_top": y_top, "y_bot": y_bot,
                "x_lo": x_start_pdf, "x_hi": x_end_pdf,
                "sm": sm, "em": em}

    # Which env ranges are "figure_cap" containers, which are sub-elements
    figure_cap_ranges = []
    subfig_ranges = []  # tikz/pgf (cat "figure")
    other_env_ranges = []
    wrap_ranges = []   # wrapfigure/wraptable — env y-range is unreliable (marks in outer text)
    for er in env_ranges:
        g = env_ranges_on_page(er)
        if g is None: continue
        g["cat"] = er["cat"]
        if er["cat"] == "figure_cap":
            figure_cap_ranges.append(g)
        elif er["cat"] == "figure":
            subfig_ranges.append(g)
        elif er["cat"] in ("wrapfigure", "wraptable"):
            wrap_ranges.append(g)
        else:
            other_env_ranges.append(g)

    # Per-env candidate content blocks
    def collect_candidates(g):
        cands = []
        page_number_y_thresh = page_h - 40
        x_pad = 4.0
        x_lo = (g["x_lo"] - x_pad) if g["x_lo"] is not None else -1e9
        x_hi = (g["x_hi"] + x_pad) if g["x_hi"] is not None else 1e9
        for b in blocks:
            bb = b["bbox"]
            if bb[1] > page_number_y_thresh and (bb[2]-bb[0]) < 50: continue
            if not rect_center_in_y(bb, g["y_top"], g["y_bot"]): continue
            bx0, bx1 = bb[0], bb[2]
            ovl = max(0, min(bx1, x_hi) - max(bx0, x_lo))
            if ovl < 0.3 * max(1, bx1 - bx0): continue
            cands.append(b)
        return cands, x_lo, x_hi

    def is_inside(g_outer, g_inner):
        # True if inner's y-range is within outer's y-range (with slack)
        return (g_outer["y_top"] - 10 <= g_inner["y_top"]
                and g_inner["y_bot"] <= g_outer["y_bot"] + 10)

    CAP_FIG = re.compile(r"(?:^|\W)(Figure|Fig\.?|图)\s*\d", re.IGNORECASE)
    CAP_TAB = re.compile(r"(?:^|\W)(Table|Tab\.?|表)\s*\d", re.IGNORECASE)

    assigned_imgs = set()
    consumed_subfigs = set()  # tikz ranges absorbed into a figure_cap

    # Helper: compute LaTeX-native float bbox from start-mark + FLOAT dims.
    def latex_float_bbox(g, er):
        fl = er.get("float") if er else None
        if not fl: return None
        sm, em = g["sm"], g["em"]
        if not sm.get("pos") or not em.get("pos"): return None
        end_y_from_top = tex_sp_to_pdf_y(em["pos"][1], paper_h_pdf_pt)
        start_x = tex_pt_to_pdf_pt(sp_to_pdfpt(sm["pos"][0]))
        w = tex_pt_to_pdf_pt(fl["w_pt"])
        h = tex_pt_to_pdf_pt(fl["h_pt"])
        d = tex_pt_to_pdf_pt(fl["d_pt"])
        y_top = end_y_from_top - h
        y_bot = end_y_from_top + d
        x_left = start_x
        x_right = start_x + w
        x_left = max(0, min(page_w, x_left)); x_right = max(0, min(page_w, x_right))
        y_top = max(0, min(page_h, y_top)); y_bot = max(0, min(page_h, y_bot))
        return (x_left, y_top, x_right, y_bot)

    # Map env_ranges back to their raw source dicts to access the 'float' linkage
    raw_ranges_by_g = {}
    for er in env_ranges:
        # we stored start/end marks; find the matching g in figure_cap_ranges etc.
        pass  # skip explicit mapping; we'll look up float via start mark id

    def find_float_for_g(g):
        sm_id = g["sm"]["id"]; em_id = g["em"]["id"]
        for er in env_ranges:
            if er["start"]["id"] == sm_id and er["end"]["id"] == em_id:
                return er.get("float")
        return None

    # ---- figure_cap envs: emit outer 'figure_cap' + inner 'figure' ----
    for gi, g in enumerate(figure_cap_ranges):
        sm, em = g["sm"], g["em"]
        # Prefer LaTeX-native bbox from FLOAT dimensions when available
        fl_bbox = None
        fl = find_float_for_g(g)
        if fl:
            sm_p = sm.get("pos"); em_p = em.get("pos")
            if sm_p and em_p:
                # Prefer start-mark + total vbox extent: the start mark is placed
                # inside the float vbox near its top (just after any \fs@pre rule),
                # so y_top ≈ start_mark_y. end_mark.y gives the reference point
                # (baseline of last line); combined with vbox.ht + vbox.dp we
                # get the total extent.
                start_y_from_top = tex_sp_to_pdf_y(sm_p[1], paper_h_pdf_pt)
                start_x = tex_pt_to_pdf_pt(sp_to_pdfpt(sm_p[0]))
                w = tex_pt_to_pdf_pt(fl["w_pt"])
                h = tex_pt_to_pdf_pt(fl["h_pt"])
                d = tex_pt_to_pdf_pt(fl["d_pt"])
                total_extent = h + d
                fl_bbox = (max(0, start_x),
                           max(0, start_y_from_top - 2),  # tiny pad upward for pre-rule
                           min(page_w, start_x + w),
                           min(page_h, start_y_from_top + total_extent + 2))
                if fl_bbox[3] - fl_bbox[1] > 1 and fl_bbox[2] - fl_bbox[0] > 1:
                    out.append({"cat": "figure_cap", "bbox": fl_bbox,
                                "src": f"FLOAT:{fl['id']}"})
        if fl_bbox is None:
            # fallback: content-union approach (for broken float, cross-page, etc.)
            cands, x_lo, x_hi = collect_candidates(g)
            if cands:
                u = union_bbox([c["bbox"] for c in cands])
                if g["x_lo"] is not None and g["x_hi"] is not None:
                    u = (max(u[0], g["x_lo"] - 4), u[1],
                         min(u[2], g["x_hi"] + 4), u[3])
                out.append({"cat": "figure_cap", "bbox": u, "src": f"ENV:{sm['id']}/{em['id']}"})
            elif g["x_lo"] is not None and g["x_hi"] is not None:
                u = (g["x_lo"], g["y_top"], g["x_hi"], g["y_bot"])
                out.append({"cat": "figure_cap", "bbox": u, "src": f"ENV:{sm['id']}/{em['id']} (fb-lw)"})
            else:
                continue
        # Always build candidates for inner-figure derivation
        cands, x_lo, x_hi = collect_candidates(g)
        if fl_bbox is not None:
            # Refine y-range by FLOAT bbox for picking inner IMGs
            g = dict(g)
            g["y_top"] = fl_bbox[1] - 3
            g["y_bot"] = fl_bbox[3] + 3

        # figure bbox = union of all IMGs inside this range, plus any tikz subfigs inside
        inside_imgs = []
        for im in img_rects_this_page:
            bb = im["bbox"]
            cy = 0.5 * (bb[1] + bb[3])
            if not (g["y_top"] <= cy <= g["y_bot"]): continue
            if g["x_lo"] is not None and g["x_hi"] is not None:
                if bb[2] < g["x_lo"] - 4 or bb[0] > g["x_hi"] + 4: continue
            inside_imgs.append(im)

        # absorb tikz subfig envs that fall inside this figure_cap
        absorbed_tikz = []
        for si, sg in enumerate(subfig_ranges):
            if si in consumed_subfigs: continue
            if is_inside(g, sg):
                consumed_subfigs.add(si)
                absorbed_tikz.append(sg)

        fig_bboxes = [im["bbox"] for im in inside_imgs]
        for sg in absorbed_tikz:
            # Each tikz's bbox = union of content blocks in its range
            sc, sxl, sxh = collect_candidates(sg)
            non_caption = [c["bbox"] for c in sc
                           if not (c["kind"] == "text" and CAP_FIG.search(c.get("text","")))]
            if non_caption:
                fig_bboxes.append(union_bbox(non_caption))

        if fig_bboxes:
            fb = union_bbox(fig_bboxes)
            # clip to figure_cap's x range
            if g["x_lo"] is not None and g["x_hi"] is not None:
                fb = (max(fb[0], g["x_lo"] - 4), fb[1],
                      min(fb[2], g["x_hi"] + 4), fb[3])
            out.append({"cat": "figure", "bbox": fb,
                        "src": ("IMG:" + "+".join(im["id"] for im in inside_imgs))
                               + (f"+tikz×{len(absorbed_tikz)}" if absorbed_tikz else "")})
            for im in inside_imgs:
                assigned_imgs.add(im["id"])
        else:
            # no IMGs and no tikz — fall back to non-caption content
            cap_bbs = [c["bbox"] for c in cands if c["kind"] == "text" and CAP_FIG.search(c.get("text",""))]
            noncap = [c["bbox"] for c in cands if c["bbox"] not in cap_bbs and c["kind"] != "text"]
            if noncap:
                out.append({"cat": "figure", "bbox": union_bbox(noncap),
                            "src": f"ENV-noncap:{sm['id']}/{em['id']}"})

    # ---- wrapfigure / wraptable: env y-range is unreliable, so build bbox from
    # IMGs/tikz subfigs inside the wrap's x-range on this page, plus nearby caption.
    def _point_x_in_wrap_range(x, wrap_x_lo, wrap_x_hi, x_pad=4):
        if wrap_x_lo is None or wrap_x_hi is None: return True
        return wrap_x_lo - x_pad <= x <= wrap_x_hi + x_pad
    for wg in wrap_ranges:
        wcat = wg["cat"]  # wrapfigure or wraptable
        out_cat_wrap = "figure_cap" if wcat == "wrapfigure" else "table_cap"
        out_cat_inner = "figure" if wcat == "wrapfigure" else "table"
        # Candidate IMGs inside the wrap's x-range
        inside_imgs = []
        for im in img_rects_this_page:
            if im["id"] in assigned_imgs: continue
            bb = im["bbox"]; cx = 0.5 * (bb[0] + bb[2])
            if _point_x_in_wrap_range(cx, wg["x_lo"], wg["x_hi"]):
                inside_imgs.append(im)
        # Candidate tikz subfigs inside the wrap's x-range
        inside_tikz = []
        for si, sg in enumerate(subfig_ranges):
            if si in consumed_subfigs: continue
            scx = (sg["x_lo"] + sg["x_hi"]) / 2 if (sg["x_lo"] and sg["x_hi"]) else None
            if scx is not None and _point_x_in_wrap_range(scx, wg["x_lo"], wg["x_hi"]):
                inside_tikz.append((si, sg))
        # Build inner bbox: union of IMG rects + tikz content
        inner_bboxes = [im["bbox"] for im in inside_imgs]
        for si, sg in inside_tikz:
            sc, _, _ = collect_candidates(sg)
            noncap = [c["bbox"] for c in sc
                      if not (c["kind"] == "text" and CAP_FIG.search(c.get("text","")))]
            if noncap:
                inner_bboxes.append(union_bbox(noncap))
                consumed_subfigs.add(si)
        if not inner_bboxes:
            continue
        inner_bbox = union_bbox(inner_bboxes)
        out.append({"cat": out_cat_inner, "bbox": inner_bbox,
                    "src": f"WRAP-inner:{wg['sm']['id']}"})
        for im in inside_imgs:
            assigned_imgs.add(im["id"])
        # Look for adjacent caption text (in same x-range, below inner_bbox)
        wrap_cap_re = CAP_FIG if wcat == "wrapfigure" else CAP_TAB
        cap_bbox = None
        for b in blocks:
            if b["kind"] != "text": continue
            if not wrap_cap_re.search(b.get("text", "")): continue
            bb = b["bbox"]; bcx = 0.5 * (bb[0] + bb[2])
            if not _point_x_in_wrap_range(bcx, wg["x_lo"], wg["x_hi"], x_pad=10): continue
            # caption should be below OR just at the bottom of inner
            if bb[1] < inner_bbox[1] - 5: continue
            if bb[1] - inner_bbox[3] > 50: continue
            cap_bbox = bb; break
        if cap_bbox is not None:
            outer = (min(inner_bbox[0], cap_bbox[0]), min(inner_bbox[1], cap_bbox[1]),
                     max(inner_bbox[2], cap_bbox[2]), max(inner_bbox[3], cap_bbox[3]))
        else:
            outer = inner_bbox
        out.append({"cat": out_cat_wrap, "bbox": outer,
                    "src": f"WRAP-outer:{wg['sm']['id']}"})

    # ---- Standalone tikz/pgf figures (not absorbed by any figure_cap or wrap) ----
    for si, sg in enumerate(subfig_ranges):
        if si in consumed_subfigs: continue
        cands, _, _ = collect_candidates(sg)
        noncap = [c["bbox"] for c in cands
                  if not (c["kind"] == "text" and CAP_FIG.search(c.get("text","")))]
        if noncap:
            u = union_bbox(noncap)
            out.append({"cat": "figure", "bbox": u,
                        "src": f"ENV-tikz:{sg['sm']['id']}/{sg['em']['id']}"})

    # Helper: a candidate collector that only filters by y, not x. Used for
    # categories where the start-mark x-position is unreliable (notably
    # equation / align / gather / listing — amsmath and other envs place the
    # whatsit at arbitrary points inside the math/vertical list).
    def collect_candidates_y_only(g):
        cands = []
        page_number_y_thresh = page_h - 40
        for b in blocks:
            bb = b["bbox"]
            if bb[1] > page_number_y_thresh and (bb[2]-bb[0]) < 50: continue
            if not rect_center_in_y(bb, g["y_top"], g["y_bot"]): continue
            cands.append(b)
        return cands

    # Detect paper column layout on this page from text-block x-extents.
    # Returns a list of (col_left, col_right) for each detected column.
    def detect_columns():
        text_bbs = [b["bbox"] for b in blocks if b["kind"] == "text"]
        if not text_bbs: return [(40, page_w - 40)]
        # Cluster block x-extents. For 2-column, we expect two distinct x0 clusters.
        # Use a simple 1D gap-based clustering on x0 values.
        x0s = sorted({round(b[0], 1) for b in text_bbs})
        if not x0s: return [(40, page_w - 40)]
        clusters = [[x0s[0]]]
        for x in x0s[1:]:
            if x - clusters[-1][-1] > 30:  # big horizontal gap = new column start
                clusters.append([x])
            else:
                clusters[-1].append(x)
        # For each cluster of x0, find the rightmost x1 of blocks that start near it.
        columns = []
        for cl in clusters:
            col_left = min(cl)
            # blocks whose x0 is within ±20 of any value in cluster
            col_blocks = [b for b in text_bbs if any(abs(b[0] - x) < 20 for x in cl)]
            if not col_blocks: continue
            col_right = max(b[2] for b in col_blocks)
            # Only keep clusters with non-trivial width
            if col_right - col_left > 80:
                columns.append((col_left, col_right))
        if not columns:
            return [(40, page_w - 40)]
        # Sort columns left-to-right
        columns.sort()
        return columns

    columns = detect_columns()
    def column_for_x(x):
        """Return the (left, right) of the column whose interior contains x; else widest col."""
        for cl, cr in columns:
            if cl - 10 <= x <= cr + 10:
                return cl, cr
        # fallback to the widest column
        return max(columns, key=lambda c: c[1] - c[0])

    # Right-side equation-number regex, e.g. "(1)", "(3.14)", "(2a)"
    EQ_NUM_RE = re.compile(r"^\s*\(\s*[\dA-Za-z.\-]+\s*\)\s*$")

    # ---- Other envs: equation, table_cap, listing, algorithm ----
    for g in other_env_ranges:
        cat = g["cat"]
        sm, em = g["sm"], g["em"]
        # For equations the mark x is unreliable → ignore x filter
        # and later clip by the column, not by start_x + lw.
        if cat == "equation":
            cands = collect_candidates_y_only(g)
            if not cands:
                continue
            # Separate equation-number text block(s) (right-aligned short "(N)") from the core formula.
            num_bbs, core_bbs = [], []
            # Figure out which column this equation is in based on where content sits.
            # Use the rightmost x1 among candidate blocks — a "(N)" label sits at the
            # column's right edge in amsmath.
            ref_x = max(c["bbox"][2] for c in cands)
            col_l, col_r = column_for_x(ref_x)
            for c in cands:
                t = c.get("text", "").strip()
                bb = c["bbox"]
                is_narrow = (bb[2] - bb[0]) < 60
                is_right_aligned = bb[2] > col_r - 40
                if c["kind"] == "text" and is_narrow and is_right_aligned and EQ_NUM_RE.match(t):
                    num_bbs.append(bb)
                else:
                    core_bbs.append(bb)
            if core_bbs:
                core_u = union_bbox(core_bbs)
                # Skip impossibly large bboxes (cross-column spurious matches)
                if core_u[2] - core_u[0] < (col_r - col_l) * 1.05:
                    out.append({"cat": "equation", "bbox": core_u, "src": f"ENV:{sm['id']}/{em['id']} core"})
                    line_parts = core_bbs + num_bbs
                    line_u = union_bbox(line_parts)
                    line_u = (min(line_u[0], col_l), line_u[1],
                              max(line_u[2], col_r), line_u[3])
                    out.append({"cat": "equation_line", "bbox": line_u, "src": f"ENV:{sm['id']}/{em['id']} line"})
            continue

        # Listings / algorithms: prefer LaTeX-native FLOAT bbox for algorithm
        if cat in ("listing", "algorithm"):
            fl_bbox = None
            if cat == "algorithm":
                fl = find_float_for_g(g)
                if fl:
                    sm_p = sm.get("pos")
                    if sm_p:
                        start_y_from_top = tex_sp_to_pdf_y(sm_p[1], paper_h_pdf_pt)
                        start_x = tex_pt_to_pdf_pt(sp_to_pdfpt(sm_p[0]))
                        w = tex_pt_to_pdf_pt(fl["w_pt"])
                        total_extent = tex_pt_to_pdf_pt(fl["h_pt"] + fl["d_pt"])
                        fl_bbox = (max(0, start_x),
                                   max(0, start_y_from_top - 20),  # algorithm top often has caption above start mark
                                   min(page_w, start_x + w),
                                   min(page_h, start_y_from_top + total_extent + 2))
                        if fl_bbox[3] - fl_bbox[1] > 1 and fl_bbox[2] - fl_bbox[0] > 1:
                            out.append({"cat": cat, "bbox": fl_bbox, "src": f"FLOAT:{fl['id']}"})
                            continue
            # fallback: y-only + caption search
            cands = collect_candidates_y_only(g)
            if cat == "algorithm":
                CAP_ALG = re.compile(r"^\s*(Algorithm|Alg\.?|算法)\s*\d", re.IGNORECASE)
                for b in blocks:
                    if b["kind"] != "text": continue
                    bb = b["bbox"]; bcy = 0.5*(bb[1]+bb[3])
                    if not CAP_ALG.match(b.get("text", "")): continue
                    if g["y_top"] - 60 <= bcy <= g["y_top"] + 5:
                        if b not in cands:
                            cands.append(b)
                for b in blocks:
                    if b["kind"] != "draw": continue
                    bb = b["bbox"]
                    if g["y_top"] - 70 <= bb[1] <= g["y_top"] + 5 and (bb[2] - bb[0]) > 100:
                        if b not in cands:
                            cands.append(b)
            if not cands:
                continue
            u = union_bbox([c["bbox"] for c in cands])
            out.append({"cat": cat, "bbox": u, "src": f"ENV:{sm['id']}/{em['id']}"})
            continue

        # table_cap — prefer LaTeX-native FLOAT bbox (start + total extent)
        fl_bbox = None
        fl = find_float_for_g(g)
        if fl:
            sm_p = sm.get("pos")
            if sm_p:
                start_y_from_top = tex_sp_to_pdf_y(sm_p[1], paper_h_pdf_pt)
                start_x = tex_pt_to_pdf_pt(sp_to_pdfpt(sm_p[0]))
                w = tex_pt_to_pdf_pt(fl["w_pt"])
                total_extent = tex_pt_to_pdf_pt(fl["h_pt"] + fl["d_pt"])
                fl_bbox = (max(0, start_x),
                           max(0, start_y_from_top - 2),
                           min(page_w, start_x + w),
                           min(page_h, start_y_from_top + total_extent + 2))
                if fl_bbox[3] - fl_bbox[1] > 1 and fl_bbox[2] - fl_bbox[0] > 1:
                    out.append({"cat": cat, "bbox": fl_bbox, "src": f"FLOAT:{fl['id']}"})
        if fl_bbox is None:
            cands, x_lo, x_hi = collect_candidates(g)
            if not cands:
                if g["x_lo"] is not None and g["x_hi"] is not None:
                    u = (g["x_lo"], g["y_top"], g["x_hi"], g["y_bot"])
                    out.append({"cat": cat, "bbox": u, "src": f"ENV:{sm['id']}/{em['id']} (fb-lw)"})
                continue
            u = union_bbox([c["bbox"] for c in cands])
            if g["x_lo"] is not None and g["x_hi"] is not None:
                u = (max(u[0], g["x_lo"] - 4), u[1],
                     min(u[2], g["x_hi"] + 4), u[3])
            out.append({"cat": cat, "bbox": u, "src": f"ENV:{sm['id']}/{em['id']}"})

        # Derive 'table' (no caption) from content within the float bbox/y-range
        if cat == "table_cap":
            # use FLOAT-derived range if available, else env y-range
            if fl_bbox is not None:
                g_inner = dict(g)
                g_inner["y_top"] = fl_bbox[1] - 3
                g_inner["y_bot"] = fl_bbox[3] + 3
                cands, _, _ = collect_candidates(g_inner)
            else:
                cands, _, _ = collect_candidates(g)
            cap_bbs = [c["bbox"] for c in cands if c["kind"] == "text" and CAP_TAB.search(c.get("text",""))]
            noncap = [c["bbox"] for c in cands if c["bbox"] not in cap_bbs]
            if noncap:
                u2 = union_bbox(noncap)
                if g["x_lo"] is not None and g["x_hi"] is not None:
                    u2 = (max(u2[0], g["x_lo"] - 4), u2[1],
                          min(u2[2], g["x_hi"] + 4), u2[3])
                out.append({"cat": "table", "bbox": u2, "src": f"ENV:{sm['id']}/{em['id']}-nocap"})

    # ---- Standalone IMGs not inside any figure_cap ----
    # For these (e.g. wrapfigure, or authors who didn't use figure env), look for
    # a nearby "Figure N:" caption text block below the IMG (same column) and
    # emit figure + figure_cap.
    for im in img_rects_this_page:
        if im["id"] in assigned_imgs: continue
        ibb = im["bbox"]
        out.append({"cat": "figure", "bbox": ibb, "src": f"IMG:{im['id']}"})
        # search for "Figure N:" block near IMG
        icx = 0.5 * (ibb[0] + ibb[2]); iw = ibb[2] - ibb[0]
        cap = None
        for b in blocks:
            if b["kind"] != "text": continue
            txt = b.get("text", "")
            if not CAP_FIG.search(txt): continue
            bb = b["bbox"]
            bcx = 0.5 * (bb[0] + bb[2]); bw = bb[2] - bb[0]
            # must be close horizontally
            if abs(bcx - icx) > max(iw, bw) * 0.6 + 30: continue
            # caption must be BELOW the IMG and within ~90pt
            if bb[1] < ibb[3] - 2: continue
            if bb[1] - ibb[3] > 90: continue
            cap = bb; break
        if cap is not None:
            fc = (min(ibb[0], cap[0]), min(ibb[1], cap[1]),
                  max(ibb[2], cap[2]), max(ibb[3], cap[3]))
            out.append({"cat": "figure_cap", "bbox": fc, "src": f"IMG+cap:{im['id']}"})

    return out

# ---------------------- Phase 9 — render + YOLO output ----------------------
def render_and_emit(pdf_path: Path, paper_info, env_ranges, imgs, out_dir: Path, dpi=150):
    displays = paper_info.get("displays", [])
    out_dir.mkdir(parents=True, exist_ok=True)
    img_dir = out_dir / "images"; img_dir.mkdir(exist_ok=True)
    lbl_dir = out_dir / "labels"; lbl_dir.mkdir(exist_ok=True)
    vis_dir = out_dir / "vis"; vis_dir.mkdir(exist_ok=True)

    doc = fitz.open(str(pdf_path))
    paper_h_pdf_pt = paper_info["paper_h_pdf_pt"]
    cls_map = paper_info["class_map"]

    all_records = []
    mat = fitz.Matrix(dpi/72, dpi/72)
    for i, page in enumerate(doc):
        page_h_pdf = page.rect.height
        pix = page.get_pixmap(matrix=mat)
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        stem = f"{out_dir.name}_p{i+1:03d}"
        img_path = img_dir / f"{stem}.png"
        img.save(img_path)

        # Use the actual page height (not paper_info which could be wrong for first-page)
        bboxes = build_page_bboxes(page, env_ranges, imgs, page_h_pdf, i+1, displays=displays)

        # Write YOLO labels (normalized cx,cy,w,h)
        lbl_lines = []
        for b in bboxes:
            cat = b["cat"]; x1,y1,x2,y2 = b["bbox"]
            if cat not in cls_map: continue
            cls = cls_map[cat]
            # Normalize by page size in pt -> image size at this DPI; both are proportional.
            W, H = page.rect.width, page.rect.height
            cx = (x1+x2)/2 / W; cy = (y1+y2)/2 / H
            w  = (x2-x1) / W; h = (y2-y1) / H
            cx = max(0, min(1, cx)); cy = max(0, min(1, cy))
            w  = max(0, min(1, w));  h  = max(0, min(1, h))
            if w <= 0 or h <= 0: continue
            lbl_lines.append(f"{cls} {cx:.6f} {cy:.6f} {w:.6f} {h:.6f}")
        # YOLO expects one label per line; ensure trailing newline so files concat cleanly.
        (lbl_dir / f"{stem}.txt").write_text("\n".join(lbl_lines) + ("\n" if lbl_lines else ""))

        # Visualization overlay
        vis = img.copy()
        draw = ImageDraw.Draw(vis)
        colors = {"figure":"#2068d8", "figure_cap":"#e03030", "table":"#1c9c5a",
                  "table_cap":"#f07030", "equation":"#a030a0", "equation_line":"#60a0d0",
                  "listing":"#705020", "algorithm":"#d0a020"}
        # Draw larger boxes first so inner ones stack on top
        order = sorted(bboxes, key=lambda b: -((b["bbox"][2]-b["bbox"][0])*(b["bbox"][3]-b["bbox"][1])))
        label_stack = {}
        for idx, b in enumerate(order):
            x1,y1,x2,y2 = b["bbox"]
            sx = dpi/72
            box = (x1*sx, y1*sx, x2*sx, y2*sx)
            c = colors.get(b["cat"], "#000000")
            draw.rectangle(box, outline=c, width=4)
            # Stagger labels by (roughly) top-left rounded cell
            cell = (int(box[0]//40), int(box[1]//16))
            off = label_stack.get(cell, 0)
            label_stack[cell] = off + 16
            ly = max(0, box[1] - 14 - off)
            draw.text((box[0]+4, ly), b["cat"], fill=c)
        vis.save(vis_dir / f"{stem}.png")
        all_records.append({"page": i+1, "image": str(img_path), "bboxes": bboxes})
    return all_records

# ---------------------- Driver ----------------------
CLASS_LIST = ["figure", "figure_cap", "table", "table_cap",
              "equation", "equation_line", "listing", "algorithm"]

def run(src_dir: Path, out_dir: Path, dpi=150):
    main_tex = find_main_tex(src_dir)
    print(f"[main tex] {main_tex}")
    instrument(src_dir, main_tex)
    pdf = compile_pdf(src_dir, main_tex)
    if pdf is None:
        print("[compile] FAILED — no PDF produced")
        return None
    print(f"[compiled] {pdf}")
    parsed = parse_marks(src_dir, main_tex)
    marks = parsed["marks"]
    paper_h_pdf_pt = parsed["paper_h_pt"] * 72.0 / 72.27 if parsed["paper_h_pt"] else None
    print(f"[marks] total={len(marks)}, paper={parsed['paper_w_pt']}x{parsed['paper_h_pt']} TeXpt")
    # positions resolved count
    with_pos = sum(1 for m in marks if m.get("pos"))
    print(f"[marks] resolved positions: {with_pos}/{len(marks)}")
    env_ranges, imgs, displays = derive_env_ranges(marks)
    print(f"[ranges] env={len(env_ranges)} img={len(imgs)} display={len(displays)}")
    # prepare class map
    cls_map = {c: i for i, c in enumerate(CLASS_LIST)}
    paper_info = {"paper_h_pdf_pt": paper_h_pdf_pt, "class_map": cls_map, "displays": displays}
    records = render_and_emit(pdf, paper_info, env_ranges, imgs, out_dir, dpi=dpi)
    # write class names file
    (out_dir / "classes.txt").write_text("\n".join(CLASS_LIST))
    # summary
    cnt = defaultdict(int)
    for r in records:
        for b in r["bboxes"]: cnt[b["cat"]] += 1
    print("[bbox summary]")
    for k, v in cnt.items(): print(f"  {k}: {v}")
    return records

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src_dir")
    ap.add_argument("--out", default=None)
    ap.add_argument("--dpi", type=int, default=150)
    args = ap.parse_args()
    src_dir = Path(args.src_dir).resolve()
    out_dir = Path(args.out or (PIPELINE_ROOT / "out" / src_dir.name)).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    run(src_dir, out_dir, dpi=args.dpi)

if __name__ == "__main__":
    main()
