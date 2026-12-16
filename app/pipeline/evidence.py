#!/usr/bin/env python3
"""Build EVIDENCE.md + evidence.json for one run from its receipts and outputs. Reports what happened; computes nothing new
and hides nothing: a failed or missing stage is listed as such. Usage: evidence.py --run <run folder>"""
import argparse, glob, hashlib, json, os
from pathlib import Path
ap = argparse.ArgumentParser(); ap.add_argument("--run", required=True); a = ap.parse_args(); RUN = Path(a.run)

def J(p):
    try: return json.loads((RUN / p).read_text())
    except Exception: return None
def st(name):
    r = J(f"receipts/{name}.json"); return (r or {}).get("status", "not run")

ORDER = ["a1_intake", "a2_admission", "a3_render", "a35_reader_cache", "a4_reader1", "a5_reader2_sonnet", "a5_reader3_haiku",
         "b1_reconcile", "b3_ink_coverage", "c2_store", "c2_store_repeat", "c2_idempotency", "restart_unchanged", "c2_verify", "c3_answers"]
steps = [json.loads(l) for l in open(RUN / "logs/steps.jsonl")] if (RUN / "logs/steps.jsonl").exists() else []
failed_step = next((s["step"] for s in steps if s["exit"] != 0 and not s.get("advisory")), None)
a1, a2, a3, cache = J("receipts/a1_intake.json") or {}, J("receipts/a2_admission.json") or {}, J("receipts/a3_render.json") or {}, J("receipts/a35_reader_cache.json") or {}
r1, r2, r3 = J("receipts/a4_reader1.json") or {}, J("receipts/a5_reader2_sonnet.json") or {}, J("receipts/a5_reader3_haiku.json") or {}
rec, ar, ink = J("stageB/reports/reconcile_summary.json") or {}, J("stageB/reports/arithmetic_summary.json") or {}, J("receipts/b3_ink_coverage.json") or {}
ch, store, rep, ver = J("stageC/chunk_summary.json") or {}, J("receipts/c2_store.json") or {}, J("receipts/c2_store_repeat.json") or {}, J("receipts/c2_verify.json") or {}
answers = [json.loads(Path(f).read_text()) for f in sorted(glob.glob(str(RUN / "answers/*.json")))]
acc = J("accuracy/score_result.json")

from reader_audit import review
rec, warnings = review(RUN)
outcome = J("receipts/c3_answers.json") or {}
questions = J("manifest/questions.json") or J("questions.json")
by_id = {f.stem: json.loads(f.read_text()) for f in (RUN/"answers").glob("*.json")}
if isinstance(questions, list) or isinstance(outcome.get('expected_ids'),list):
    ids = {q['id'] for q in questions} if isinstance(questions,list) else set(outcome['expected_ids'])
    expected, missing = len(ids), sorted(ids - by_id.keys())
else:
    expected, missing = outcome.get('expected'), outcome.get('missing')
if expected is not None and not missing and len(answers)<expected:
    missing=['unidentified missing answer']*(expected-len(answers))
held = sum(x.get('status') == 'HELD' for x in answers)
held = max(held, outcome.get('counts',{}).get('HELD',0))
unresolved = rec.get('cell_disagree_unresolved',sum(w['reason']=='disagree_unresolved' for w in warnings)) if rec or warnings else None
ties = len(set(rec.get('reader3_pages_missing',[])) | set(rec.get('reader3_invalid_pages',[]))) if rec else None
def display(count):
    return 'unknown' if count is None else str(count)
result = ('Storage verified' if not failed_step and st('c2_verify')=='ok' else 'STOPPED at '+str(failed_step or 'unverified storage'))
headline = (f"{result}. {len(answers)} of {display(expected)} answers recorded, {held} HELD, "
            f"{display(len(missing) if missing is not None else None)} missing. Answer stage {st('c3_answers')}. "
            f"{display(unresolved)} unresolved cells, {display(ties)} pages without a usable tie-breaker.")
L = [f"# Evidence — run {RUN.name}", "", "**"+headline+"**", ""]
if missing:L.append("Missing answers — "+", ".join(missing))
L += ["## Stage receipts", "", "| Stage | Status | Detail |", "|---|---|---|"]
for n in ORDER:
    r = J(f"receipts/{n}.json") or {}
    d = r.get('summary') or r.get('reason') or ""
    if not d and "chunks_expected" in r: d = f"{r.get('chunks_stored', r.get('stored'))} stored / {r.get('chunks_indexed', r.get('indexed'))} indexed of {r['chunks_expected']}"
    if not d and "ink_covered_pct" in r: d = f"{r['ink_covered_pct']}% ink covered; {r['flagged']} flagged, {r['flagged_already_reviewed']} reviewed"
    if not d and "before" in r: d = "database fingerprint identical before and after"
    if n == "a5_reader3_haiku" and r.get("status") == "failed": d = "advisory (tie-breaker only): " + str(d)
    L.append(f"| {n} | {r.get('status', 'not run')} | {str(d)} |")
L += ["", "## Input and admission", ""]
if a1: L += [f"- Email `{a1['input']['file']}` SHA-256 `{a1['input']['sha256']}`",
             f"- Thread messages extracted: {len(a1.get('messages', [])) or a1.get('messages_count', '?')}"]
if a2: L += [f"- Admitted after ClamAV: {[x['file'] for x in a2.get('admitted', [])]}; quarantined: {a2.get('quarantined', [])}"]
if a3: L += [f"- PDF pages rendered: {a3.get('pages_rendered')}/{a3.get('pdf_page_count')} at {a3.get('dpi')} DPI; embedded text characters: {a3.get('embedded_text_chars')}; pages are read from rendered images",
             f"- Rotated upright: {len(a3.get('rotated_pages', []))} pages; orientation uncertain (left as rendered, flagged): {len(a3.get('orientation_uncertain_pages', []))}"]
L += ["", "## Reading every page", ""]
if cache: L.append(f"- Reader cache: {cache.get('summary')}")
for i,r in enumerate((r1,r2,r3),1):
    if r:L.append(f"- Reader {i} {r.get('model','')} — {r.get('summary',r.get('status'))}")
if rec:
    L += ["", "## Reconciliation (two readers, third breaks ties)", "", "| Outcome | Count |", "|---|---|"]
    L += [f"| {k} | {v} |" for k, v in rec.items() if isinstance(v, int)]
if ar: L += ["", f"Arithmetic checks on table totals: {ar.get('checks')}. Cells confirmed by arithmetic: {ar.get('cells_arith_confirmed')}."]
if ink: L += ["", "## Independent completeness check (page pixels vs extracted blocks)", "",
              f"- Text-like ink covered by extracted blocks: {ink.get('ink_covered_pct')}%; leftover regions: {ink.get('regions')} → {ink.get('verdicts')}",
              f"- Regions a second OCR flagged as possibly unread: {ink.get('flagged')}, of which reviewed by eye (no unread text): {ink.get('flagged_already_reviewed')}; new, needing review: {len(ink.get('flagged_not_reviewed', []))}"]
if ch: L += ["", "## Chunks and conservation", "",
             f"- Chunks: {ch.get('chunks')} {ch.get('by_kind')}",
             f"- Extracted units: {ch.get('units_total')}; in exactly one chunk: {ch.get('units_in_exactly_one_chunk')}; missing: {ch.get('units_missing')}; duplicated: {ch.get('units_duplicated')}; duplicate chunk IDs: {ch.get('duplicate_chunk_ids')}"]
if store: L += ["", "## Storage and indexing", "",
                f"- Stored {store.get('chunks_stored')}/{store.get('chunks_expected')} chunks, indexed {store.get('chunks_indexed')} ({store.get('vector_backend')}, {store.get('embed_model')}); cells {store.get('cells')}, messages {store.get('messages')}, pages {store.get('pages')}",
                f"- Original files read back from the database with identical SHA-256: {[r['status'] for r in store.get('source_readback', [])]}",
                f"- Repeat store: embedded {rep.get('embedded_this_run', '?')} new chunks; database fingerprint unchanged: {st('c2_idempotency')}",
                f"- Database stopped and restarted: fingerprint unchanged: {st('restart_unchanged')}; final verify: {ver.get('status')} (stored {ver.get('stored')}, indexed {ver.get('indexed')} of {ver.get('chunks_expected')})"]
if answers:
    L += ["", "## Recorded answer outcomes", ""]
    for x in answers:
        ans = x.get("answer") or {}; text = ans.get("answer", "") if isinstance(ans, dict) else str(ans)
        L += [f"### {x.get('id', '?')} — {x['status']}", f"*{x.get('question','question unavailable')}*", "", text.strip(), ""]
if acc: L += ["## Accuracy against the hand-verified gold set", "", "```", json.dumps(acc, indent=1), "```"]
L += ["", "## Outstanding checks for this run", ""]
if not rec:L.append("- No reconciliation recorded.")
for w in warnings:L.append("- "+json.dumps(w,ensure_ascii=False))
for name in ORDER:
    receipt=J(f"receipts/{name}.json") or {}
    if receipt.get("review_required"):
        L.append(f"- {name} requires review — {receipt.get('review_counts',{})}")
if not warnings and rec:L.append("- No reader warnings recorded.")
(RUN / "EVIDENCE.md").write_text("\n".join(L) + "\n")
files = sorted(p for p in RUN.rglob("*") if p.is_file() and "pages" not in p.parts and p.name not in ("EVIDENCE.md", "evidence.json"))
man = {str(p.relative_to(RUN)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files if p.stat().st_size < 200_000_000}
json.dump({"run": RUN.name, "headline":headline, "reader_warnings":warnings, "answers_missing":missing, "failed_step": failed_step, "stages": {n: st(n) for n in ORDER}, "file_sha256": man}, open(RUN / "evidence.json", "w"), indent=1)
print((RUN / "EVIDENCE.md").read_text()[:600])
