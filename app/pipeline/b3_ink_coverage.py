#!/usr/bin/env python3
"""Stage B3: independent completeness check against the page pixels.
For every page: ink mask (dark pixels) minus the union of Reader-1 block boxes (text, tables, figures, images,
page furniture, each grown by a small margin). Leftover ink = printed content no reader block covers.
Leftover connected regions above a size threshold are listed per page for review."""
from reader_validation import paddle_blocks
import argparse, csv, json, os
from pathlib import Path
import numpy as np
from PIL import Image
from scipy import ndimage
ap = argparse.ArgumentParser(); ap.add_argument("--run", required=True); ap.add_argument("--pages", required=True); ap.add_argument("--out", required=True)
ap.add_argument("--reviews", help="Input-bound visual review file; no reviews are applied by default")
a = ap.parse_args(); RUN, PG, OUT = Path(a.run), Path(a.pages), Path(a.out); OUT.mkdir(parents=True, exist_ok=True)
(RUN / "receipts").mkdir(parents=True, exist_ok=True)
(RUN / "receipts/b3_ink_coverage.json").write_text(json.dumps({"stage": "b3_ink_coverage", "status": "running"}))
S = 4            # work at 1/4 resolution (≈75 DPI): fast, still resolves a single text line
MARGIN = 12      # px at full res added around each block box
MIN_AREA = 60    # leftover region size (px at 1/4 res) that counts as possibly unread content
rows, regions = [], []
for r in csv.DictReader(open(RUN / "manifest/pages.csv")):
    p = int(r["page"]); im = Image.open(PG / f"p{p:03d}.png").convert("L")
    W, H = im.size; small = np.asarray(im.resize((max(1, W // S), max(1, H // S)))).astype(np.int16)
    # text-like ink: clearly darker than its local background (flat colour fills, shading and photos'
    # smooth areas are not ink); thin long rules (table lines, banner edges) are removed below
    bg = ndimage.uniform_filter(small, size=9)
    ink = (small < bg - 35) & (small < 170)
    cov = np.zeros_like(ink)
    blocks = paddle_blocks(json.loads((RUN / f"raw/reader1_paddle/p{p:03d}.json").read_text()))
    for b in blocks:
        if b.get('block_label') in ('image','chart','figure') or not str(b.get("block_content") or "").strip(): continue
        x0, y0, x1, y1 = map(int, b["block_bbox"])
        cov[max(0, (y0 - MARGIN) // S):(y1 + MARGIN) // S + 1, max(0, (x0 - MARGIN) // S):(x1 + MARGIN) // S + 1] = True
    left = ink & ~cov
    lab, n = ndimage.label(ndimage.binary_dilation(left, iterations=2))
    big = []
    excluded = []
    for i, sl in enumerate(ndimage.find_objects(lab), 1):
        area = int(((lab[sl] == i) & left[sl]).sum())
        hh, ww = sl[0].stop - sl[0].start, sl[1].stop - sl[1].start
        rule=min(hh, ww) <= 3 and max(hh, ww) >= 15
        if rule or area < MIN_AREA:
            excluded.append(dict(ink_px=area,reason='rule geometry' if rule else 'below area threshold',
                                bbox=[sl[1].start*S,sl[0].start*S,sl[1].stop*S,sl[0].stop*S]))
            continue
        if area >= MIN_AREA:
            y, x = sl
            big.append({"page": p, "bbox_fullres": [x.start * S, y.start * S, x.stop * S, y.stop * S], "ink_px": area})
    (OUT/f'p{p:03d}_excluded.json').write_text(json.dumps(excluded))
    regions += big
    tot = int(ink.sum()); unc = int(left.sum())
    rows.append({"page": p, "ink_px": tot, "uncovered_ink_px": unc, "uncovered_pct": round(100 * unc / max(1, tot), 2), "uncovered_regions": len(big), "excluded_regions":len(excluded)})
with open(OUT / "ink_coverage.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
with open(OUT / "ink_uncovered_regions.jsonl", "w") as f:
    for g in regions: f.write(json.dumps(g) + "\n")
tot = sum(r["ink_px"] for r in rows); unc = sum(r["uncovered_ink_px"] for r in rows)
summ = {"pages": len(rows), "ink_covered_pct": round(100 * (1 - unc / max(1, tot)), 3), "pages_with_uncovered_regions": sum(1 for r in rows if r["uncovered_regions"]),
        "uncovered_regions": len(regions)}
(OUT / "ink_summary.json").write_text(json.dumps(summ, indent=1)); print(json.dumps(summ, indent=1))

# ---- Step 2: classify every leftover region. OCR it independently (Tesseract); it is unread TEXT only if it
# contains a word that the pipeline did not extract anywhere on that page. Otherwise it is a graphic (photo edge,
# banner, rule, decoration) and is dismissed with that reason recorded.
import re, subprocess
def page_text(p):
    # Compare only retained content, never JSON metadata or unconsumed attempts.
    canonical = RUN / "stageB/canonical"
    if canonical.exists() and (canonical / 'blocks.jsonl').exists():
        texts = []
        for name in ('blocks', 'missing_in_r1', 'reviewed_text', 'cells', 'tables', 'datapoints'):
            f = canonical / (name + '.jsonl')
            if not f.exists(): continue
            for line in f.read_text().splitlines():
                row = json.loads(line)
                if row['page'] != p: continue
                for k in ('text', 'value', 'label', 'series', 'figure_title', 'row_label', 'col_header', 'title'):
                    if row.get(k) is not None: texts.append(str(row[k]))
                texts.extend(row.get('columns', [])); texts.extend(row.get('rows', []))
        return ' '.join(texts).lower()
    from reader_selection import load_selected
    from lib_read import claude_adapter
    d1 = json.loads((RUN / f"raw/reader1_paddle/p{p:03d}.json").read_text())
    return (' '.join(str(b.get('block_content') or '') for b in paddle_blocks(d1))
            + ' ' + claude_adapter(load_selected(RUN, p)[0])['text']).lower()
cache, verdicts = {}, []
tmp = OUT / "_crop.png"
for g in regions:
    p = g["page"]; x0, y0, x1, y1 = g["bbox_fullres"]
    crop = Image.open(PG / f"p{p:03d}.png").convert("L").crop((max(0, x0 - 8), max(0, y0 - 8), x1 + 8, y1 + 8))
    crop = crop.resize((crop.width * 2, crop.height * 2))
    tmp = OUT / "_crop.png"; crop.save(tmp)
    ocr = subprocess.run(["tesseract", str(tmp), "-", "-l", os.getenv("PIPELINE_OCR_LANGUAGES","eng"), "--psm", "6"], capture_output=True, text=True)
    if ocr.returncode:
        rc = {"stage": "b3_ink_coverage", "status": "failed", "reason": "Tesseract failed", "command": ocr.args, "returncode": ocr.returncode, "stderr": ocr.stderr}
        (RUN / "receipts").mkdir(exist_ok=True); (RUN / "receipts/b3_ink_coverage.json").write_text(json.dumps(rc, indent=1))
        raise SystemExit("STOP: Tesseract failed: " + ocr.stderr)
    txt = ocr.stdout
    from ink_tokens import ocr_tokens
    words = ocr_tokens(txt)
    if p not in cache: cache[p] = page_text(p)
    from ink_tokens import unread_tokens
    real = unread_tokens(words, cache[p])
    g.update({"ocr_words": words, "words_not_extracted": real,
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
from ink_reviews import unreviewed_regions
rev = json.loads(Path(a.reviews).read_text())["regions"] if a.reviews else []
# Reviews made against a derived corpus must not survive a change to that corpus.
import hashlib
active, stale = [], []
for review in rev:
    for rel, expected in review.get("dependencies", {}).items():
        path = (RUN / rel).resolve()
        if not path.is_relative_to(RUN.resolve()) or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            stale.append({"page": review.get("page"), "bbox": review.get("bbox"), "dependency": rel})
            break
    else:
        active.append(review)
new = unreviewed_regions(summ["possible_unread_text"], active, PG, RUN / "raw/reader1_paddle")
rc = {"stage": "b3_ink_coverage", "status": "ok" if not new else "needs_review", "ink_covered_pct": summ.get("ink_covered_pct"),
      "regions": summ.get("uncovered_regions"), "verdicts": summ["region_verdicts"], "flagged": len(summ["possible_unread_text"]),
      "stale_reviews": stale, "flagged_already_reviewed": len(summ["possible_unread_text"]) - len(new), "flagged_not_reviewed": new}
(RUN / "receipts").mkdir(exist_ok=True); (RUN / "receipts/b3_ink_coverage.json").write_text(json.dumps(rc, indent=1))
print("ink check:", rc["status"], f"{rc['flagged_already_reviewed']} flagged regions already reviewed, {len(new)} new")

import sys
sys.exit(0 if rc["status"] == "ok" else 1)
