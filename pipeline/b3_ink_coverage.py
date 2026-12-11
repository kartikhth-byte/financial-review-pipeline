#!/usr/bin/env python3
"""Stage B3: independent completeness check against the page pixels.
For every page: ink mask (dark pixels) minus the union of Reader-1 block boxes (text, tables, figures, images,
page furniture, each grown by a small margin). Leftover ink = printed content no reader block covers.
Leftover connected regions above a size threshold are listed per page for review."""
import argparse, csv, json
from pathlib import Path
import numpy as np
from PIL import Image
from scipy import ndimage
ap = argparse.ArgumentParser(); ap.add_argument("--run", required=True); ap.add_argument("--pages", required=True); ap.add_argument("--out", required=True)
a = ap.parse_args(); RUN, PG, OUT = Path(a.run), Path(a.pages), Path(a.out); OUT.mkdir(parents=True, exist_ok=True)
S = 4            # work at 1/4 resolution (≈75 DPI): fast, still resolves a single text line
MARGIN = 12      # px at full res added around each block box
MIN_AREA = 60    # leftover region size (px at 1/4 res) that counts as possibly unread content
rows, regions = [], []
for r in csv.DictReader(open(RUN / "manifest/pages.csv")):
    p = int(r["page"]); im = Image.open(PG / f"p{p:03d}.png").convert("L")
    W, H = im.size; small = np.asarray(im.resize((W // S, H // S))).astype(np.int16)
    # text-like ink: clearly darker than its local background (flat colour fills, shading and photos'
    # smooth areas are not ink); thin long rules (table lines, banner edges) are removed below
    bg = ndimage.uniform_filter(small, size=9)
    ink = (small < bg - 35) & (small < 170)
    cov = np.zeros_like(ink)
    blocks = json.loads((RUN / f"raw/reader1_paddle/p{p:03d}.json").read_text())["parsing_res_list"]
    for b in blocks:
        x0, y0, x1, y1 = b["block_bbox"]
        cov[max(0, (y0 - MARGIN) // S):(y1 + MARGIN) // S + 1, max(0, (x0 - MARGIN) // S):(x1 + MARGIN) // S + 1] = True
    left = ink & ~cov
    lab, n = ndimage.label(ndimage.binary_dilation(left, iterations=2))
    big = []
    for i, sl in enumerate(ndimage.find_objects(lab), 1):
        area = int(((lab[sl] == i) & left[sl]).sum())
        hh, ww = sl[0].stop - sl[0].start, sl[1].stop - sl[1].start
        if min(hh, ww) <= 3 and max(hh, ww) >= 15: continue      # a rule / border line, not content
        if area >= MIN_AREA:
            y, x = sl
            big.append({"page": p, "bbox_fullres": [x.start * S, y.start * S, x.stop * S, y.stop * S], "ink_px": area})
    regions += big
    tot = int(ink.sum()); unc = int(left.sum())
    rows.append({"page": p, "ink_px": tot, "uncovered_ink_px": unc, "uncovered_pct": round(100 * unc / max(1, tot), 2), "uncovered_regions": len(big)})
with open(OUT / "ink_coverage.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
with open(OUT / "ink_uncovered_regions.jsonl", "w") as f:
    for g in regions: f.write(json.dumps(g) + "\n")
tot = sum(r["ink_px"] for r in rows); unc = sum(r["uncovered_ink_px"] for r in rows)
summ = {"pages": len(rows), "ink_covered_pct": round(100 * (1 - unc / tot), 3), "pages_with_uncovered_regions": sum(1 for r in rows if r["uncovered_regions"]),
        "uncovered_regions": len(regions)}
(OUT / "ink_summary.json").write_text(json.dumps(summ, indent=1)); print(json.dumps(summ, indent=1))

# ---- Step 2: classify every leftover region. OCR it independently (Tesseract); it is unread TEXT only if it
# contains a word that the pipeline did not extract anywhere on that page. Otherwise it is a graphic (photo edge,
# banner, rule, decoration) and is dismissed with that reason recorded.
import re, subprocess
def page_text(p):
    t = []
    for b in json.loads((RUN / f"raw/reader1_paddle/p{p:03d}.json").read_text())["parsing_res_list"]: t.append(str(b.get("block_content", "")))
    f2 = RUN / f"raw/reader2_sonnet/p{p:03d}.json"
    if f2.exists(): t.append(f2.read_text())
    return " ".join(t).lower()
cache, verdicts, TOK = {}, [], {}
for g in regions:
    p = g["page"]; x0, y0, x1, y1 = g["bbox_fullres"]
    crop = Image.open(PG / f"p{p:03d}.png").convert("L").crop((max(0, x0 - 8), max(0, y0 - 8), x1 + 8, y1 + 8))
    crop = crop.resize((crop.width * 2, crop.height * 2))
    tmp = OUT / "_crop.png"; crop.save(tmp)
    txt = subprocess.run(["tesseract", str(tmp), "-", "--psm", "6"], capture_output=True, text=True).stdout
    words = [w for w in re.findall(r"[A-Za-z0-9£%][A-Za-z0-9£%.,'-]{1,}", txt) if sum(ch.isalnum() for ch in w) >= 2]
    if p not in cache: cache[p] = page_text(p)
    new = [w for w in words if w.lower().strip(".,'") not in cache[p]]
    real = [w for w in new if re.fullmatch(r"[A-Za-z]{3,}|\d[\d,.]*", w.strip(".,'"))]
    # Tolerate typical OCR confusions: a flagged word that nearly matches an extracted word (or an extracted
    # number that starts the same way, e.g. '451.89' vs '451.8p') is the same text, misread by Tesseract.
    import difflib
    if p not in TOK: TOK[p] = set(re.findall(r"[a-z0-9£%.,'-]{2,}", cache[p]))
    def near(w):
        w2 = w.lower().strip(".,'")
        if re.fullmatch(r"[\d,.]+", w2): return any(t.startswith(w2[:-1]) for t in TOK[p] if len(w2) >= 3)
        return bool(difflib.get_close_matches(w2, TOK[p], n=1, cutoff=0.8))
    garbled = sum(1 for w in words if not re.fullmatch(r"[A-Za-z]+|[\d,.]+", w.strip(".,'")))
    real = [w for w in real if not near(w)]
    if words and len(real) <= 1 and len(real) < 0.1 * len(words): real = []   # one stray token in a mostly-matched region
    g.update({"ocr_words": words[:20], "words_not_extracted": real[:20],
              "verdict": "POSSIBLE_UNREAD_TEXT" if real else ("text_already_extracted" if words else "graphic_no_text")})
    verdicts.append(g)
tmp.unlink(missing_ok=True)
with open(OUT / "ink_uncovered_regions.jsonl", "w") as f:
    for g in verdicts: f.write(json.dumps(g) + "\n")
from collections import Counter
summ["region_verdicts"] = dict(Counter(g["verdict"] for g in verdicts))
summ["possible_unread_text"] = [{"page": g["page"], "bbox": g["bbox_fullres"], "words": g["words_not_extracted"]} for g in verdicts if g["verdict"] == "POSSIBLE_UNREAD_TEXT"]
(OUT / "ink_summary.json").write_text(json.dumps(summ, indent=1))
print(json.dumps(summ["region_verdicts"])); print(len(summ["possible_unread_text"]), "regions flagged")
for x in summ["possible_unread_text"][:40]: print("  ", x)

# ---- compare flagged regions with the hand-reviewed list; anything new is reported, never silently accepted
def iou(a, b):
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0])); iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - ix * iy
    return ix * iy / u if u else 0
rev = json.loads((Path(__file__).parent / "ink_reviewed.json").read_text())["regions"]
new = [x for x in summ["possible_unread_text"] if not any(r["page"] == x["page"] and iou(r["bbox"], x["bbox"]) > 0.5 for r in rev)]
rc = {"stage": "b3_ink_coverage", "status": "ok" if not new else "needs_review", "ink_covered_pct": summ.get("ink_covered_pct"),
      "regions": summ.get("uncovered_regions"), "verdicts": summ["region_verdicts"], "flagged": len(summ["possible_unread_text"]),
      "flagged_already_reviewed": len(summ["possible_unread_text"]) - len(new), "flagged_not_reviewed": new}
(RUN / "receipts").mkdir(exist_ok=True); (RUN / "receipts/b3_ink_coverage.json").write_text(json.dumps(rc, indent=1))
print("ink check:", rc["status"], f"{rc['flagged_already_reviewed']} flagged regions already reviewed, {len(new)} new")

import sys
sys.exit(0 if rc["status"] == "ok" else 1)
