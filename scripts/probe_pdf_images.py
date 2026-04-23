#!/usr/bin/env python3
"""Probe what pymupdf reports for image positions in the test PDF."""
import fitz
doc = fitz.open("/home/hansbug/arxiv_bbox_pipeline/src/test_min.pdf")
page = doc[0]
print("page mediabox:", page.mediabox)
print("page rotation:", page.rotation)
print()
print("== get_images ==")
for img in page.get_images(full=True):
    print(img)
print("\n== get_image_info ==")
for inf in page.get_image_info(hashes=False, xrefs=True):
    print(inf)
print("\n== draw commands / get_drawings summary ==")
draws = page.get_drawings()
print("num drawings:", len(draws))
for d in draws[:3]:
    print(" kind:", d.get("type"), " rect:", d.get("rect"))
