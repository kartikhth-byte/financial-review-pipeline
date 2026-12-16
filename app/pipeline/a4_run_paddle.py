"""Runs PaddleOCR-VL over all pages. Resumable: pages with a saved JSON are skipped. Never edits outputs."""
from reader_validation import paddle_blocks
import os, csv, json, shutil, sys, time, traceback
from pathlib import Path
from common import D, write_receipt, sha256_file, require, prepare_run

if __name__ == "__main__":
    prepare_run()
from reader_validation import paddle_page, blank_page_proof
require("a3_render")
OUT = D["raw"] / "reader1_paddle"; OUT.mkdir(exist_ok=True); TMP = D["raw"] / "_tmp_paddle"
pages = [r for r in csv.DictReader(open(D["manifest"] / "pages.csv")) if r["status"] == "ok"]
BLANK_PROOFS = {}
def complete(path, page):
    try:
        data=json.loads(path.read_text())
        if paddle_blocks(data)==[]:
            proof=blank_page_proof(D["pages"].parent,page)
            if proof:BLANK_PROOFS[page]=proof
            return proof is not None
        return paddle_page(data,D["pages"].parent,page)
    except (OSError, ValueError, AttributeError): return False
todo = [r for r in pages if not complete(OUT / f"p{int(r['page']):03d}.json",int(r["page"]))]
if "--count-todo" in sys.argv: print(len(todo)); sys.exit(0)
if '--cached-only' in sys.argv and todo:
    write_receipt('a4_reader1','failed',reason='Paddle outputs are missing or invalid; cached-only mode cannot start OCR')
    sys.exit(1)
pipe = None
if todo:
  from paddleocr import PaddleOCRVL
  pipe = PaddleOCRVL(pipeline_version="v1.6", vl_rec_backend="vllm-server", vl_rec_server_url=f"http://127.0.0.1:{int(os.environ.get('PADDLE_VLLM_PORT','8000'))}/v1",
                   vl_rec_api_model_name="PaddlePaddle/PaddleOCR-VL-1.6")
log = open(D["logs"] / "reader1_runs.csv", "a", newline=""); w = csv.writer(log)
done, failed = 0, []
for r in pages:
    p = int(r["page"]); stem = f"p{p:03d}"
    if sha256_file(D["pages"] / f"{stem}.png") != r["upright_sha256"]:
        failed.append(p); continue
    if complete(OUT / f"{stem}.json",p):
        done += 1; continue
    prior = OUT / f"{stem}.json"
    if prior.exists():
        archive = OUT / "invalid_attempts" / f"{stem}_{time.time_ns()}.json"
        archive.parent.mkdir(exist_ok=True); shutil.copy2(prior, archive)
    t0 = time.time(); d = OUT / "native" / stem / str(time.time_ns()); d.mkdir(parents=True)
    try:
        for res in pipe.predict(str(D["pages"] / f"{stem}.png")):
            res.save_to_json(save_path=str(d)); res.save_to_markdown(save_path=str(d))
        js = sorted(d.rglob("*.json"))
        if not js: raise RuntimeError("no JSON produced")
        if not complete(js[0],p): raise RuntimeError("reader produced empty or invalid page schema")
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
              blank_page_proofs=[BLANK_PROOFS[p] for p in sorted(BLANK_PROOFS)],
              reason=None if done == total else f"{len(failed)} page(s) failed; re-run this stage to retry only those",
              summary=f"{done}/{total} pages")

sys.exit(0 if done == total else 1)
