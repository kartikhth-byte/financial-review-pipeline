#!/usr/bin/env python3
"""A3.5 Reader cache: reuse reader outputs from an earlier run, but only for pages whose image is provably identical.

A page's earlier output is copied in only if the earlier run rendered the same pixels for that page
(pixel hash of the earlier PNG, or the same file hash when the earlier PNG is not available).
Every other page is left for the readers to read fresh. Nothing is edited. The readers still re-check
each copied output against this run's page hash (and, for Claude, the model and prompt) before skipping it.

Usage: a35_reader_cache.py <earlier run folder>     (no argument, or READER_CACHE unset = no cache, all pages read fresh)
"""
import csv, hashlib, json, os, shutil, sys
from pathlib import Path
from PIL import Image
from common import D, require, write_receipt, prepare_run

if __name__ == "__main__":
    prepare_run()

require("a3_render")
src = Path(sys.argv[1]) if len(sys.argv) > 1 else (Path(os.environ["READER_CACHE"]) if os.environ.get("READER_CACHE") else None)
READERS = ["reader1_paddle", "reader2_sonnet", "reader2_claude"]   # reader2_claude = Reader 3 (Haiku)
new = {int(r["page"]): r for r in csv.DictReader(open(D["manifest"] / "pages.csv")) if r["status"] == "ok"}
if src is None:
    write_receipt("a35_reader_cache", "ok", cache=None, summary="no cache given; every page is read fresh"); sys.exit(0)
if not (src / "manifest/pages.csv").exists():
    write_receipt("a35_reader_cache", "failed", reason=f"{src} has no manifest/pages.csv"); sys.exit(1)
old = {int(r["page"]): r for r in csv.DictReader(open(src / "manifest/pages.csv")) if r["status"] == "ok"}

def pix(path):
    im = Image.open(path).convert("RGB")
    return hashlib.sha256(f"{im.width}x{im.height}:".encode() + im.tobytes()).hexdigest()

same, how, differs = set(), {}, []
for p, r in new.items():
    o = old.get(p)
    if not o: differs.append(p); continue
    if o.get("upright_pixel_sha256") and o["upright_pixel_sha256"] == r["upright_pixel_sha256"]: same.add(p); how[p] = "pixel_hash"
    elif (src / f"pages/p{p:03d}.png").exists() and pix(src / f"pages/p{p:03d}.png") == r["upright_pixel_sha256"]: same.add(p); how[p] = "pixel_hash_of_earlier_png"
    elif o["upright_sha256"] == r["upright_sha256"]: same.add(p); how[p] = "file_hash"
    else: differs.append(p)

copied = {}
for rd in READERS:
    s, d = src / "raw" / rd, D["raw"] / rd
    if not s.is_dir(): copied[rd] = 0; continue
    d.mkdir(parents=True, exist_ok=True); n = 0
    for p in sorted(same):
        files = [f for f in s.iterdir() if f.is_file() and (f.name.startswith(f"p{p:03d}.") or f.name.startswith(f"p{p:03d}_"))]
        if not any(f.name.endswith(".json") and not f.name.endswith(".meta.json") for f in files): continue
        for f in files:
            if not (d / f.name).exists(): shutil.copy2(f, d / f.name)
        n += 1
    copied[rd] = n

cache_ok = len(same) == len(new) and all(copied.get(rd, 0) == len(new) for rd in ("reader1_paddle", "reader2_sonnet"))
write_receipt("a35_reader_cache", "ok" if cache_ok else "failed", reason=None if cache_ok else "cache incomplete: stop before readers; no re-reading authorized", cache=str(src), pages=len(new), identical_pages=len(same), pages_differing=sorted(differs),
              match_method={m: sum(1 for v in how.values() if v == m) for m in set(how.values())}, outputs_copied=copied,
              summary=f"{len(same)}/{len(new)} pages identical to the cached run; copied {copied}")

sys.exit(0 if cache_ok else 1)
