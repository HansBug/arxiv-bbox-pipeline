#!/usr/bin/env python3
"""Debug: print bbox/content details for a given page."""
import sys, re
from pathlib import Path
import fitz

# Imports from pipeline
sys.path.insert(0, str(Path(__file__).parent))
from pipeline import (parse_marks, derive_env_ranges, tex_sp_to_pdf_y,
                      tex_sp_to_pdf_bbox, page_content_blocks, build_page_bboxes)

paper = Path(sys.argv[1])
page_idx = int(sys.argv[2])  # 1-based
main_tex = paper / "ms.tex"
if not main_tex.exists():
    # find
    for p in paper.glob("*.tex"):
        if "documentclass" in p.read_text(errors="ignore"):
            main_tex = p; break

parsed = parse_marks(paper, main_tex)
marks = parsed["marks"]
env_ranges, imgs, displays = derive_env_ranges(marks)
pdf = fitz.open(str(main_tex.with_suffix(".pdf")))
page = pdf[page_idx-1]
page_h = page.rect.height

print(f"== Page {page_idx}: {page.rect.width} x {page_h} ==")

# mark positions on this page
print("\nIMG marks on this page:")
for im in imgs:
    if im.get("pos") and im["pos"][2] == page_idx:
        x_sp, y_sp, pg = im["pos"]
        bb = tex_sp_to_pdf_bbox(x_sp, y_sp, im["w_pt"], im["h_pt"], im["d_pt"], page_h)
        print(f"  {im['id']} bb={bb} (from pos sp={x_sp},{y_sp} w={im['w_pt']} h={im['h_pt']})")

print("\nEnv ranges on this page:")
for er in env_ranges:
    sm, em = er["start"], er["end"]
    if not sm["pos"] or not em["pos"]: continue
    spg, epg = sm["pos"][2], em["pos"][2]
    if not (spg == page_idx or epg == page_idx): continue
    ys = tex_sp_to_pdf_y(sm["pos"][1], page_h) if spg == page_idx else 0
    ye = tex_sp_to_pdf_y(em["pos"][1], page_h) if epg == page_idx else page_h
    print(f"  {er['cat']:12s} start={sm['id']}@p{spg}y={ys:.1f}  end={em['id']}@p{epg}y={ye:.1f}")

print("\nContent blocks on this page:")
blocks = page_content_blocks(page)
for b in blocks:
    bb = b["bbox"]
    text = (b.get("text", "")[:60] if b.get("text") else "")
    text = text.replace("\n", "|")
    print(f"  {b['kind']:6s} y=[{bb[1]:.1f},{bb[3]:.1f}] x=[{bb[0]:.1f},{bb[2]:.1f}] text={text!r}")

print("\nComputed category bboxes:")
rs = build_page_bboxes(page, env_ranges, imgs, page_h, page_idx, verbose=True)
for r in rs:
    print(f"  {r['cat']:12s} bbox={tuple(round(v,1) for v in r['bbox'])} src={r['src']}")
