#!/usr/bin/env python3
"""A3 Render: every physical page of the admitted PDF -> 300 DPI PNG, orientation detected and corrected.
Writes manifest/pages.csv: one row per physical page. Page count must match the PDF's own count."""
import csv, json, re, subprocess, sys, os, math
import pypdfium2 as pdfium
from concurrent.futures import ThreadPoolExecutor
from common import D, require, sha256_file, write_receipt, prepare_run

if __name__ == "__main__":
    prepare_run()
a2 = require("a2_admission")
pdfs = [a for a in a2["admitted"] if a["file"].lower().endswith(".pdf")]
if len(pdfs) != 1: write_receipt("a3_render", "failed", reason=f"expected 1 admitted PDF, got {len(pdfs)}"); sys.exit(1)
src = D["admitted"] / pdfs[0]["file"]
if sha256_file(src) != pdfs[0]["sha256"]: write_receipt("a3_render", "failed", reason="admitted PDF changed since admission"); sys.exit(1)
from source_loaders import RenderLoader
from pathlib import Path
try:
    loaded=RenderLoader(src,D["pages"]).load()
    n=len(loaded)
    text_chars=sum(len(page.page_content) for page in loaded)
    if not n:raise ValueError('no pages')
except Exception as e:
    write_receipt("a3_render","failed",reason=f"PDF cannot be opened: {e}");sys.exit(1)

def osd(path):
    o = subprocess.run(["tesseract", str(path), "-", "--psm", "0"], capture_output=True, text=True, errors="replace", timeout=60)
    s = o.stdout + o.stderr
    r = re.search(r"Rotate: (\d+)", s); c = re.search(r"Orientation confidence: ([\d.]+)", s)
    script = re.search(r"(?m)^Script: ([^\r\n]+)",s)
    script_score = re.search(r"Script confidence: ([\d.]+)",s)
    return (int(r.group(1)) if r else None), (float(c.group(1)) if c else None), (
        script.group(1).strip() if script else None), (float(script_score.group(1)) if script_score else None)

rows, errors = [], []
for item in loaded:
    row=dict(item.metadata)
    if row.get('status')=='render_failed':
        errors.append(dict(page=row['page'],error=row['error']))
    else:
        row['asrendered_sha256']=sha256_file(Path(row.pop('path')))
    rows.append(row)

def pixel_sha256(im):
    """Hash of the decoded pixels (size + RGB bytes): identical images hash the same whatever PNG encoder wrote the file."""
    import hashlib
    im = im.convert("RGB"); return hashlib.sha256(f"{im.width}x{im.height}:".encode() + im.tobytes()).hexdigest()

threshold=float(os.getenv('PIPELINE_OSD_CONFIDENCE','2'))
if not math.isfinite(threshold) or threshold<0:raise ValueError('invalid orientation threshold')
def orient(row):
    if row.get("status") == "render_failed": return row
    raw = D["pages"] / f"p{row['page']:03d}_asrendered.png"
    try:
        ang, conf, script, score = osd(raw)
        row.update(osd_script=script, osd_script_confidence=score)
    except (subprocess.TimeoutExpired, OSError) as e:
        row.update(status="orientation_failed", error=str(e))
        return row
    # Rotate only on a confident detection; otherwise keep as rendered and FLAG it (readers report orientation too).
    apply = ang in (90, 180, 270) and conf is not None and conf >= threshold
    from PIL import Image
    im = Image.open(raw)
    up = im.rotate(-ang, expand=True) if apply else im
    out = D["pages"] / f"p{row['page']:03d}.png"; up.save(out)
    row.update({"osd_rotate": ang, "osd_conf": conf, "rotation_applied": ang if apply else 0,
                "orientation_flag": "" if (ang == 0 and conf and conf >= threshold) or apply else "uncertain_or_no_text",
                "upright_sha256": sha256_file(out), "upright_pixel_sha256": pixel_sha256(up), "status": "ok"})
    return row
with ThreadPoolExecutor(max_workers=max(1,min(8,int(os.getenv('PIPELINE_RENDER_WORKERS','4'))))) as ex: rows = list(ex.map(orient, rows))
cols = ["page", "status", "width_pt", "height_pt", "px", "ink_fraction", "osd_rotate", "osd_conf", "rotation_applied",
        "orientation_flag", "osd_script", "osd_script_confidence", "asrendered_sha256", "upright_sha256", "upright_pixel_sha256", "error"]
with open(D["manifest"] / "pages.csv", "w", newline="") as fh:
    w = csv.DictWriter(fh, fieldnames=cols); w.writeheader(); [w.writerow({k: r.get(k, "") for k in cols}) for r in rows]
ok = [r for r in rows if r.get("status") == "ok"]
rot = [r["page"] for r in ok if r["rotation_applied"]]
flag = [r["page"] for r in ok if r["orientation_flag"]]
status = "ok" if len(ok) == n and not errors else "failed"
write_receipt("a3_render", status, pdf_sha256=pdfs[0]["sha256"], pdf_page_count=n, pages_rendered=len(ok), render_errors=errors,
              script_observations=[{k:r.get(k) for k in ('page','osd_script','osd_script_confidence')} for r in ok],
              embedded_text_chars=text_chars, dpi=300, rotated_pages=rot, orientation_uncertain_pages=flag,
              reason=None if status == "ok" else f"{n - len(ok)} page(s) failed to render",
              summary=f"{len(ok)}/{n} pages rendered; {len(rot)} rotated; {len(flag)} orientation-uncertain; embedded text chars={text_chars}")
sys.exit(0 if status == "ok" else 1)
