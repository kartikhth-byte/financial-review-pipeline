# Final run — one command, failure demos, evidence pack

Deadline: results back by **Saturday 12 Dec, end of day IST**. Sunday is for rehearsal only.

## What changed since stages B+C

- **The pipeline runs from one command:** `bash run.sh <email.eml>`. Every stage writes a receipt, the run stops at the first stage that fails, and `EVIDENCE.md` is always written, whether the run passes or fails.
- **The coverage gap you reported is fixed.** Text that only Sonnet read, including lone page numbers and footers, is now chunked and indexed. All 7,615 extracted units now land in exactly one chunk, and 1,761 chunks are stored.
- **New stage B3 (ink-coverage check).** This is an independent check against the page pixels. On this report it flags 12 regions, and all 12 have been reviewed by eye (`pipeline/ink_reviewed.json`). Any new flagged region makes the stage report `needs_review`.
- **New reader cache (A3.5).** Reader outputs from an earlier run are reused only for pages whose rendered pixels are identical. The readers still re-check each reused output against the page hash, and Claude outputs also against the model and prompt.
- **Reconciliation now refuses to start** if any page lacks a Reader 1 or Reader 2 output. Reader 3 (Haiku) stays advisory, and its missing page 210 is recorded.
- **Your stricter checks are kept unchanged:** pgvector required, source readback, opposite-sign rejection, budget ledger and no-claim hold. The answer prompt gained one rule: one number per claim. This is the fix for the Q2 hold.
- **The database now lives in `/workspace/pipeline_db`**, so all runs share it and a repeat delivery can be checked.
- **New `demos/run_demos.sh`** runs 7 negative controls.

## Rules (unchanged)

- Type the API key into the terminal only: `read -s ANTHROPIC_API_KEY; export ANTHROPIC_API_KEY`. Never put it in a file or log.
- Never edit any model output or receipt. Never re-run something only to improve a result. Report failures exactly as they happened.
- Budgets: readers `READER_BUDGET_USD=12` (expected spend $0 with the cache), answers `ANSWER_BUDGET_USD=6` (expected about $1.30). Do not raise them; ask KT.
- If a step fails in a way this runbook does not cover, stop and report. Do not improvise fixes in the pipeline code.

## Steps (RunPod pod with the `financial-bakeoff` volume; an A40 is fine)

**0. Put the kit on the volume and run setup.**
```
mkdir -p /workspace/final && cd /workspace/final && unzip -o pipeline_final.zip && cd pipeline_final
bash setup.sh
```
This installs ClamAV, Tesseract, Postgres 16 and pgvector, and checks the Python environments. Re-run it whenever the pod is recreated.

**1. Make the earlier stage A results available as the cache.**
The pod already has `/workspace/pipeline_run` (pages, manifest and the Paddle outputs). Copy the Sonnet and Haiku outputs from your Mac (`stage_A_results`) into it:
```
/workspace/pipeline_run/raw/reader2_sonnet/   (all p*.json, p*.meta.json, p*.raw.txt)
/workspace/pipeline_run/raw/reader2_claude/   (Haiku: same file types)
```
Check that `ls /workspace/pipeline_run/raw/reader2_sonnet/*.json | grep -vc meta` prints 254.

**2. Run the main pipeline (one command).**
```
read -s ANTHROPIC_API_KEY; export ANTHROPIC_API_KEY
bash run.sh /workspace/pipeline_run/input/Financial_Review_Incoming_Email.eml --cache /workspace/pipeline_run
```
Expected time is about 15–25 minutes: rendering and the ink check take most of it, and the answers take about 10 minutes. Then check:
- `runs/latest/EVIDENCE.md` starts with **COMPLETE**.
- The `a35_reader_cache` receipt shows **254/254 identical**. If it shows fewer, **stop and report** before anything is re-read, because re-reading costs money and GPU time.
- `b3_ink_coverage` shows `ok`, with 0 new flagged regions.
- `c2_store` shows 1761/1761. Both `c2_idempotency` and `restart_unchanged` show `ok`.
- Answers: report VERIFIED and HELD counts exactly as they are.

**3. Run the failure demos** (no API cost; about 30–40 minutes, mostly re-rendering):
```
bash demos/run_demos.sh /workspace/pipeline_run/input/Financial_Review_Incoming_Email.eml
```
Expected: `demos/results/DEMOS.md` shows 7/7 PASS. The demos cover malware (EICAR), the scan limit, a corrupted PDF, a missing page, a failed database write, an indexing error and a repeat delivery. If a demo FAILs, do not change the demo. Report it.

**4. Live-question check** (2 questions, about $0.20):
```
bash ask.sh "What was the Departmental Group's total comprehensive net expenditure for 2024-25, and on which page is it reported?"
bash ask.sh "What were the core Treasury's staff numbers in June 2026?"
```
The second question should be answered by abstaining: the report does not contain that figure.

**5. Package and hand back.**
```
bash package.sh
```
This produces `results_final.zip` and its `.sha256`, containing the good run, the demo runs without page images, the database dump and the exact code. Copy both files to your Mac at `/Users/kartikraghavan/Tools/pipeline_execution/final/`. Then **stop** the pod. Do not delete the pod or the volume; KT decides that after the demo.

## Report back (short)

1. Is EVIDENCE.md COMPLETE? Give the cache hit count and the VERIFIED/HELD counts.
2. Give the DEMOS.md result (n/7).
3. Give the two live answers' statuses.
4. Give the actual API spend from the ledgers.
5. Note anything that failed or surprised you, quoted from the logs.
