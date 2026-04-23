#!/usr/bin/env python3
"""Download arxiv source tarball and extract to a dir."""
import argparse, tarfile, gzip, io, sys, os, shutil, re
from pathlib import Path
import requests

ARXIV_SRC_URL = "https://arxiv.org/e-print/{id}"

def fetch(arxiv_id: str, out_root: Path) -> Path:
    out_dir = out_root / arxiv_id.replace("/", "_")
    if out_dir.exists() and any(out_dir.iterdir()):
        print(f"[fetch] already exists: {out_dir}")
        return out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    url = ARXIV_SRC_URL.format(id=arxiv_id)
    print(f"[fetch] GET {url}")
    r = requests.get(url, headers={"User-Agent": "bbox-pipeline/1.0"})
    r.raise_for_status()
    data = r.content
    # Arxiv returns either a tar.gz or a single .gz (for one-file source) or raw tex
    # Try as tar.gz first
    buf = io.BytesIO(data)
    try:
        with tarfile.open(fileobj=buf, mode="r:*") as tar:
            tar.extractall(out_dir)
            print(f"[fetch] extracted tar to {out_dir}")
            return out_dir
    except tarfile.ReadError:
        pass
    # Try as gzipped single file
    try:
        content = gzip.decompress(data)
        (out_dir / "main.tex").write_bytes(content)
        print(f"[fetch] wrote single gzip->tex to {out_dir/'main.tex'}")
        return out_dir
    except OSError:
        pass
    # Raw fallback
    (out_dir / "main.tex").write_bytes(data)
    print(f"[fetch] wrote raw to {out_dir/'main.tex'}")
    return out_dir

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="+")
    ap.add_argument("--out", default="/home/hansbug/arxiv_bbox_pipeline/papers")
    args = ap.parse_args()
    out_root = Path(args.out)
    out_root.mkdir(parents=True, exist_ok=True)
    for aid in args.ids:
        fetch(aid, out_root)

if __name__ == "__main__":
    main()
