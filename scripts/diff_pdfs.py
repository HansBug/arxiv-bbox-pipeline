#!/usr/bin/env python3
"""Render two PDFs page-by-page and report the max pixel-diff.
Used to verify bboxmark.sty does not change visible page content."""
import sys, fitz
from PIL import Image, ImageChops

a = fitz.open(sys.argv[1])
b = fitz.open(sys.argv[2])
dpi = 150
mat = fitz.Matrix(dpi/72, dpi/72)
worst_page, worst_diff = None, 0
for i in range(min(len(a), len(b))):
    pa = a[i].get_pixmap(matrix=mat)
    pb = b[i].get_pixmap(matrix=mat)
    ia = Image.frombytes("RGB", (pa.width, pa.height), pa.samples)
    ib = Image.frombytes("RGB", (pb.width, pb.height), pb.samples)
    if ia.size != ib.size:
        print(f"page {i+1}: size mismatch {ia.size} vs {ib.size}")
        continue
    d = ImageChops.difference(ia, ib)
    bbox = d.getbbox()
    if bbox is None:
        continue
    # count pixels that differ
    import numpy as np
    arr = np.array(d)
    delta = arr.sum(axis=-1)
    n_diff = (delta > 0).sum()
    max_diff = int(delta.max())
    print(f"page {i+1}: {n_diff} diff pixels, max channel-sum {max_diff}, changed bbox {bbox}")
    if n_diff > worst_diff:
        worst_diff = n_diff; worst_page = i+1
print(f"\nworst page: {worst_page} with {worst_diff} diff pixels")
