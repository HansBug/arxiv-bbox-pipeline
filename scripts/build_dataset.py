#!/usr/bin/env python3
"""
Consolidate per-paper outputs into a single YOLO dataset.

Structure:
  dataset/
    images/train/*.png
    images/val/*.png
    labels/train/*.txt
    labels/val/*.txt
    dataset.yaml
"""
import argparse, hashlib, random, shutil, os
from pathlib import Path

CLASS_LIST = ["figure", "figure_cap", "table", "table_cap", "equation", "listing", "algorithm"]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-root", default="/home/hansbug/arxiv_bbox_pipeline/out")
    ap.add_argument("--dataset", default="/home/hansbug/arxiv_bbox_pipeline/dataset")
    ap.add_argument("--val-ratio", type=float, default=0.15)
    ap.add_argument("--min-labels", type=int, default=0,
                    help="skip pages with fewer than this many labels")
    ap.add_argument("--include-empty", action="store_true",
                    help="also include pages with no labels (negatives)")
    args = ap.parse_args()

    out_root = Path(args.out_root)
    ds = Path(args.dataset)
    for sub in ("images/train", "images/val", "labels/train", "labels/val"):
        (ds / sub).mkdir(parents=True, exist_ok=True)

    pairs = []
    for paper_dir in sorted(out_root.iterdir()):
        if not paper_dir.is_dir(): continue
        img_dir = paper_dir / "images"
        lbl_dir = paper_dir / "labels"
        if not img_dir.exists() or not lbl_dir.exists(): continue
        for img_path in sorted(img_dir.glob("*.png")):
            lbl_path = lbl_dir / (img_path.stem + ".txt")
            if not lbl_path.exists(): continue
            if not args.include_empty:
                n = len([1 for line in lbl_path.read_text().splitlines() if line.strip()])
                if n < max(1, args.min_labels): continue
            pairs.append((img_path, lbl_path))
    if not pairs:
        print("no pairs found")
        return

    # split deterministically by hash of stem
    train, val = [], []
    for ip, lp in pairs:
        h = hashlib.md5(ip.stem.encode()).hexdigest()
        bucket = int(h[:6], 16) / 0xFFFFFF
        if bucket < args.val_ratio: val.append((ip, lp))
        else: train.append((ip, lp))

    for split, items in (("train", train), ("val", val)):
        for ip, lp in items:
            shutil.copy(ip, ds / f"images/{split}/{ip.name}")
            shutil.copy(lp, ds / f"labels/{split}/{lp.name}")

    yaml = [
        f"path: {ds.resolve()}",
        f"train: images/train",
        f"val: images/val",
        f"nc: {len(CLASS_LIST)}",
        f"names: {CLASS_LIST}",
    ]
    (ds / "dataset.yaml").write_text("\n".join(yaml) + "\n")
    print(f"train: {len(train)}  val: {len(val)}  total: {len(pairs)}")
    print(f"dataset at: {ds}")

if __name__ == "__main__":
    main()
