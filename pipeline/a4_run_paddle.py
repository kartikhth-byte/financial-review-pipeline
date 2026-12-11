"""Runs PaddleOCR-VL over all pages. Resumable: pages with a saved JSON are skipped. Never edits outputs."""
import csv, json, shutil, sys, time, traceback
from pathlib import Path
from common import D, write_receipt, sha256_file, require
require("a3_render")
OUT = D["raw"] / "reader1_paddle"; OUT.mkdir(exist_ok=True); TMP = D["raw"] / "_tmp_paddle"
pages = [r for r in csv.DictReader(open(D["manifest"] / "pages.csv")) if r["status"] == "ok"]
todo = [r for r in pages if not (OUT / f"p{int(r['page']):03d}.json").exists()]
if "--count-todo" in sys.argv: print(len(todo)); sys.exit(0)
pipe = None
if todo:
  from paddleocr import PaddleOCRVL
  pipe = PaddleOCRVL(pipeline_version="v1.6", vl_rec_backend="vllm-server", vl_rec_server_url="http://localhost:8000/v1",
                   vl_rec_api_model_name="PaddlePaddle/PaddleOCR-VL-1.6")
log = open(D["logs"] / "reader1_runs.csv", "a", newline=""); w = csv.writer(log)
done, failed = 0, []
for r in pages:
    p = int(r["page"]); stem = f"p{p:03d}"
    if sha256_file(D["pages"] / f"{stem}.png") != r["upright_sha256"]:
        failed.append(p); continue
    if (OUT / f"{stem}.json").exists():
        try: json.loads((OUT / f"{stem}.json").read_text())
        except Exception: failed.append(p); continue
        done += 1; continue
    t0 = time.time(); d = OUT / "native" / stem / str(time.time_ns()); d.mkdir(parents=True)
    try:
        for res in pipe.predict(str(D["pages"] / f"{stem}.png")):
            res.save_to_json(save_path=str(d)); res.save_to_markdown(save_path=str(d))
        js = sorted(d.rglob("*.json"))
        if not js: raise RuntimeError("no JSON produced")
        shutil.copy(js[0], OUT / f"{stem}.json")
        for m in sorted(d.rglob("*.md"))[:1]: shutil.copy(m, OUT / f"{stem}.md")
        st, err = "ok", ""; done += 1
    except Exception as e:
        st, err = "error", f"{type(e).__name__}: {e}"; failed.append(p); traceback.print_exc()
    w.writerow([time.strftime("%Y-%m-%dT%H:%M:%S"), stem, st, round(time.time() - t0, 1), err]); log.flush()
    print(stem, st, err, flush=True)
total = len(pages)
write_receipt("a4_reader1", "ok" if done == total else "failed", model="PaddlePaddle/PaddleOCR-VL-1.6 (pipeline v1.6, vLLM 0.11.1)",
              pages_expected=total, pages_done=done, pages_failed=failed,
              reason=None if done == total else f"{len(failed)} page(s) failed; re-run this stage to retry only those",
              summary=f"{done}/{total} pages")

sys.exit(0 if done == total else 1)
