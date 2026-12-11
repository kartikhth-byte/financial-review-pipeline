#!/usr/bin/env python3
"""A3 Render: every physical page of the admitted PDF -> 300 DPI PNG, orientation detected and corrected.
Writes manifest/pages.csv: one row per physical page. Page count must match the PDF's own count."""
import csv, json, re, subprocess, sys
import pypdfium2 as pdfium
from concurrent.futures import ThreadPoolExecutor
from common import D, require, sha256_file, write_receipt
a2 = require("a2_admission")
pdfs = [a for a in a2["admitted"] if a["file"].lower().endswith(".pdf")]
if len(pdfs) != 1: write_receipt("a3_render", "failed", reason=f"expected 1 admitted PDF, got {len(pdfs)}"); sys.exit(1)
src = D["admitted"] / pdfs[0]["file"]
if sha256_file(src) != pdfs[0]["sha256"]: write_receipt("a3_render", "failed", reason="admitted PDF changed since admission"); sys.exit(1)
try:
    doc = pdfium.PdfDocument(str(src)); n = len(doc)
except Exception as e:
    write_receipt("a3_render", "failed", reason=f"PDF cannot be opened: {e}"); sys.exit(1)
text_chars = sum(len(doc[i].get_textpage().get_text_range()) for i in range(n))

def osd(path):
    o = subprocess.run(["tesseract", str(path), "-", "--psm", "0"], capture_output=True, text=True, timeout=60)
    s = o.stdout + o.stderr
    r = re.search(r"Rotate: (\d+)", s); c = re.search(r"Orientation confidence: ([\d.]+)", s)
    return (int(r.group(1)) if r else None), (float(c.group(1)) if c else None)

rows, errors = [], []
for i in range(n):
    p = i + 1
    try:
        page = doc[i]
        w_pt, h_pt = page.get_size()
        img = page.render(scale=300 / 72).to_pil().convert("RGB")
        raw = D["pages"] / f"p{p:03d}_asrendered.png"; img.save(raw)
        ink = sum(1 for px in img.convert("L").resize((200, 260)).getdata() if px < 230) / (200 * 260)
        rows.append({"page": p, "width_pt": round(w_pt, 1), "height_pt": round(h_pt, 1), "px": f"{img.width}x{img.height}",
                     "ink_fraction": round(ink, 4), "asrendered_sha256": sha256_file(raw)})
    except Exception as e:
        errors.append({"page": p, "error": f"{type(e).__name__}: {e}"})
        rows.append({"page": p, "status": "render_failed", "error": str(e)})

def pixel_sha256(im):
    """Hash of the decoded pixels (size + RGB bytes): identical images hash the same whatever PNG encoder wrote the file."""
    import hashlib
    im = im.convert("RGB"); return hashlib.sha256(f"{im.width}x{im.height}:".encode() + im.tobytes()).hexdigest()

def orient(row):
    if row.get("status") == "render_failed": return row
    raw = D["pages"] / f"p{row['page']:03d}_asrendered.png"
    try:
        ang, conf = osd(raw)
    except (subprocess.TimeoutExpired, OSError) as e:
        row.update(status="orientation_failed", error=str(e))
        return row
    # Rotate only on a confident detection; otherwise keep as rendered and FLAG it (readers report orientation too).
    apply = ang in (90, 180, 270) and conf is not None and conf >= 2.0
    from PIL import Image
    im = Image.open(raw)
    up = im.rotate(-ang, expand=True) if apply else im
    out = D["pages"] / f"p{row['page']:03d}.png"; up.save(out)
    row.update({"osd_rotate": ang, "osd_conf": conf, "rotation_applied": ang if apply else 0,
                "orientation_flag": "" if (ang == 0 and conf and conf >= 2.0) or apply else "uncertain_or_no_text",
                "upright_sha256": sha256_file(out), "upright_pixel_sha256": pixel_sha256(up), "status": "ok"})
    return row
with ThreadPoolExecutor(max_workers=8) as ex: rows = list(ex.map(orient, rows))
cols = ["page", "status", "width_pt", "height_pt", "px", "ink_fraction", "osd_rotate", "osd_conf", "rotation_applied",
        "orientation_flag", "asrendered_sha256", "upright_sha256", "upright_pixel_sha256", "error"]
with open(D["manifest"] / "pages.csv", "w", newline="") as fh:
    w = csv.DictWriter(fh, fieldnames=cols); w.writeheader(); [w.writerow({k: r.get(k, "") for k in cols}) for r in rows]
ok = [r for r in rows if r.get("status") == "ok"]
rot = [r["page"] for r in ok if r["rotation_applied"]]
flag = [r["page"] for r in ok if r["orientation_flag"]]
status = "ok" if len(ok) == n and not errors else "failed"
write_receipt("a3_render", status, pdf_sha256=pdfs[0]["sha256"], pdf_page_count=n, pages_rendered=len(ok), render_errors=errors,
              embedded_text_chars=text_chars, dpi=300, rotated_pages=rot, orientation_uncertain_pages=flag,
              reason=None if status == "ok" else f"{n - len(ok)} page(s) failed to render",
              summary=f"{len(ok)}/{n} pages rendered; {len(rot)} rotated; {len(flag)} orientation-uncertain; embedded text chars={text_chars}")
sys.exit(0 if status == "ok" else 1)
