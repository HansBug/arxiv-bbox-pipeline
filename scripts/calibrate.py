#!/usr/bin/env python3
"""Render test_min PDF and overlay zref positions to confirm coordinate convention."""
import re, sys, os
from pathlib import Path
import fitz
from PIL import Image, ImageDraw

SP_PER_PT = 65536.0
ROOT = Path(__file__).resolve().parent.parent / "src"
aux = (ROOT / "test_min.aux").read_text()
info = (ROOT / "test_min.bboxinfo").read_text()
pdf_path = ROOT / "test_min.pdf"

# Parse aux line-by-line (lines are simple enough)
pos = {}
for line in aux.splitlines():
    m = re.match(r"\\zref@newlabel\{([^}]+)\}\{(.*)\}$", line)
    if not m: continue
    lab, body = m.group(1), m.group(2)
    px = re.search(r"\\posx\{(-?\d+)\}", body)
    py = re.search(r"\\posy\{(-?\d+)\}", body)
    pg = re.search(r"\\abspage\{(\d+)\}", body)
    if px and py and pg:
        pos[lab] = (int(px.group(1)), int(py.group(1)), int(pg.group(1)))
print("parsed positions:", len(pos))

# Parse bboxinfo marks
marks = []
for line in info.splitlines():
    m = re.match(r"MARK id=(\S+) cat=(\S+) role=(\S+)", line)
    if m:
        marks.append({"id": m.group(1), "cat": m.group(2), "role": m.group(3), "kind": "mark"})
        continue
    m = re.match(r"IMG id=(\S+) cat=(\S+) w=(\S+) h=(\S+) d=(\S+)", line)
    if m:
        def topt(s):
            return float(s.rstrip("pt"))
        marks.append({"id": m.group(1), "cat": m.group(2), "kind": "img",
                      "w": topt(m.group(3)), "h": topt(m.group(4)), "d": topt(m.group(5))})

print("marks found:", len(marks))
for x in marks:
    pxpypage = pos.get(x["id"], None)
    x["pos"] = pxpypage

# Render page 1
doc = fitz.open(str(pdf_path))
page = doc[0]
dpi = 150
mat = fitz.Matrix(dpi/72, dpi/72)
pix = page.get_pixmap(matrix=mat)
img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
print("page size (pt):", page.rect.width, page.rect.height)
print("image size (px):", img.width, img.height)

# Conversion: points to pixels
# Try assumption 1: y from bottom (PDF-like)
def sp_to_px_y_from_bottom(y_sp, page_h_pt, img_h):
    y_pt = y_sp / SP_PER_PT
    y_from_top_pt = page_h_pt - y_pt
    return y_from_top_pt * dpi / 72

def sp_to_px_x(x_sp, img_w):
    return (x_sp / SP_PER_PT) * dpi / 72

page_h_pt = page.rect.height
page_w_pt = page.rect.width
draw = ImageDraw.Draw(img)
colors = {"figure_cap": "red", "figure": "blue", "equation": "green",
          "table_cap": "orange", "listing": "purple"}

for x in marks:
    if x.get("pos") is None:
        print("NO POS", x["id"], x["cat"], x.get("role"))
        continue
    px_sp, py_sp, pg = x["pos"]
    xpx = sp_to_px_x(px_sp, img.width)
    ypx = sp_to_px_y_from_bottom(py_sp, page_h_pt, img.height)
    print(f"{x['id']} {x['cat']:12s} {x.get('role','-'):6s} sp=({px_sp},{py_sp}) px=({xpx:.1f},{ypx:.1f})")
    c = colors.get(x["cat"], "black")
    if x["kind"] == "img":
        # baseline-left corner. Image: top = ypx - h*dpi/72; bottom = ypx + d*dpi/72
        w_pt, h_pt, d_pt = x["w"], x["h"], x["d"]
        left = xpx
        right = xpx + w_pt * dpi / 72
        top = ypx - h_pt * dpi / 72
        bottom = ypx + d_pt * dpi / 72
        draw.rectangle([left, top, right, bottom], outline=c, width=3)
        draw.text((left, top - 14), f"IMG {x['id']}", fill=c)
    else:
        # point marker
        r = 6
        draw.ellipse([xpx - r, ypx - r, xpx + r, ypx + r], outline=c, width=2)
        draw.text((xpx + 8, ypx - 6), f"{x['cat'][:4]}-{x['role']}-{x['id']}", fill=c)

out = ROOT.parent / "out" / "calibrate_page1.png"
out.parent.mkdir(exist_ok=True)
img.save(out)
print("wrote", out)
