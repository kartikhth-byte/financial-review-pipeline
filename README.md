# Financial review pipeline

An end-to-end document intelligence pipeline, built for a technical evaluation. It takes an email with a 254-page scanned annual report (HM Treasury Annual Report and Accounts 2024-25), scans it for malware, reads every page twice, chunks and stores everything with source references, and answers questions. Every number in an answer is checked against the stored data before it is released.

The PDF has no text layer. Every number, table, chart and footnote is read from the page image.

## Results

| Measure | Result | Evidence |
|---|---|---|
| Attachment recovered byte-identical | 1/1 | `runs/<run>/receipts/a1_intake.json` |
| Physical pages accounted for | 254/254 | `runs/<run>/manifest/pages.csv` |
| Extracted pieces lost or duplicated in chunking | 0 of 7,615 | `runs/<run>/receipts/` (chunk conservation) |
| Chunks stored and indexed, after a database restart | 1,761/1,761 | `runs/<run>/receipts/c2_verify.json` |
| Facts correct on 9 hand-checked pages | 668/668 | `evaluation/results/run_extraction/` |
| Table cells correct on those pages | 399/399 | same |
| Required answer facts: the email's nine questions | 34/34 |
| Required answer facts: three extra checks (unseen figure, entity trap, unanswerable question) | 4/4 | `evaluation/results/final_code_answers/` |
| "Must not" rules kept (no speculation, no rounded value as exact, ...) | 6/6 | same |
| Unseen question types (frozen suite of 15) | 15/15 | `runs/<run>/test_cases/20261211T161255Z/` |
| Deliberate failures caught visibly | 7/7 | `demos/results/` |

Every reference was frozen with a SHA-256 fingerprint before scoring. Three answer fields need a person's judgement (for example, "the answer does not speculate beyond the footnote"); those decisions are logged in `evaluation/reference/review_decisions_*.json`.

### Two recorded runs, both kept

1. **Run `20261211T132534Z`, earlier code:**
   - Answers: 37/38 scored automatically, plus 3 judged.
   - Test suite: 12/15 by the frozen rules. One case failed because the checker refused "−0.9" when the page says "fell by 0.9%". Two other cases were logged (one rule correction, one API credit failure).
2. **Final code, same stored data:** 38/38 required facts (34 on the nine questions + 4 on extra checks) and 15/15. The only change is in the answer stage (`pipeline/ask.py`):
   - A decrease printed in words now matches its signed value.
   - Claims that rest on a table cell the readers could not agree on are held.

Nothing was re-asked within a run. The answer key was corrected once (Q7, the original key was wrong; page 128 settles it): `answer_key_v1.json` and `answer_key_v2.json` are both included, and the earlier run scored 35/38 against v1.

## Success criteria from the evaluation email

| Criterion | Result |
|---|---|
| 1. Email and attachment acquisition | ✓ 3 messages split from the quoted thread; message ID, recipients and dates kept; PDF hash matches |
| 2. Virus scanning and secure admission | ✓ ClamAV before any parsing; test virus and over-limit file quarantined |
| 3. Complete extraction | ✓ 254/254 pages read by two models; 97.4% of printed ink inside extracted regions, the remaining 12 regions reviewed |
| 4. Semantic chunking without loss | ✓ Table rows keep their headers; 0 of 7,615 pieces lost or duplicated |
| 5. Storage with source traceability | ✓ Every chunk tied to page, position and source SHA-256; original bytes re-hashed on read-back |
| 6. Semantic indexing and retrieval | ✓ Meaning search plus exact word and number search; verified after restart |
| 7. Answers with correct numbers and sources | ✓ 34/34 facts on the nine questions; every answer cites PDF page or email message |
| 100% on the supplied assessment | ✓ 34/34 on the nine questions (plus 4/4 on extra checks) |
| No missing pages, fabrication, wrong cell attribution or silent failures | ✓ See limits for what "proven" covers |

## How it works

```
email (.eml) → intake → ClamAV → render 300 DPI, turn upright → Reader 1 + Reader 2 → reconcile (vote, re-add totals)
  → ink-coverage check → chunk by structure → Postgres + pgvector + full-text → answer with tools → check every number → release or hold
```

| Stage | Tools |
|---|---|
| Intake | Python `email` parser; SHA-256 of original and decoded bytes |
| Security | ClamAV 1.5.5 with explicit limits |
| Rendering | pypdfium2 at 300 DPI, rotation detection |
| Reader 1 | PaddleOCR-VL 1.6, self-hosted with vLLM on a RunPod GPU |
| Reader 2 | Claude Sonnet 5.5 |
| Tie-break | Claude Haiku 5.5: a third full read, used only to settle disagreements |
| Storage and search | Postgres 16, pgvector (HNSW), full-text search, BAAI/bge-small-en-v1.5 embeddings |
| Answers | Claude Opus 5.5 with tools: search, page read, exact cell lookup, calculator, email thread |
| Checking | Deterministic: each number must match a stored cell or an exact logged calculation, with matching unit and source |

Exact package versions are in `locks/`.

### Hardware, time and cost (actual)

| Step | Where | Time | Cost |
|---|---|---|---|
| Reader 1 (PaddleOCR-VL), all 254 pages | RunPod, NVIDIA A40 46 GB, $0.60/hour | Pod up about 27 minutes | About $0.30 |
| Reader 2 (Claude Sonnet 5.5), all 254 pages | Anthropic API | | $7.98 |
| Reader 3 (Claude Haiku 5.5), 253 of 254 pages | Anthropic API | | $0.42 |
| Reader trial on the 9 gold pages (chose Sonnet over Haiku as Reader 2) | Anthropic API | | $0.36 |
| Recorded run `20261211T132534Z`: stages from rendering to storage, plus 12 answers | RunPod CPU + Anthropic API | 811 s | $1.15 (answers) |
| Final-code answers: 12 questions + 15-case suite | MacBook Air + Anthropic API | | $2.67 |
| Laptop re-run from recorded readings (no answers) | Any Linux/macOS machine | About 7 minutes | $0 |

Readings are reused across runs only when a page's rendered pixels are byte-identical, so the recorded run's reading cost was $0. The figures above are what the original reads cost. The RunPod network volume holding the environments costs about $14 a month while kept.

## Run it

**Just want to see it working?** Follow [`docs/QUICKSTART.md`](docs/QUICKSTART.md): step-by-step for a Mac, Ubuntu, or Windows (through WSL), no technical background needed. After installing a few tools, one command sets everything up, runs the pipeline, confirms it reproduces the recorded run, and opens the app:

```bash
bash start_demo.sh ~/Downloads/Financial_Review_Incoming_Email.eml
```

All options, including re-scoring without installing anything: [`docs/RUN_IT_YOURSELF.md`](docs/RUN_IT_YOURSELF.md).

- **A. Re-score the evidence:** Python 3 only, 5 minutes, $0.
- **B. Re-run the whole pipeline on a laptop, no GPU:** reuses the recorded readings only where your machine renders identical pixels, then checks that it reproduces the recorded run byte for byte, then opens the UI. Tested on a clean Linux account:

  ```bash
  bash setup_local.sh && source local.env
  bash run.sh Financial_Review_Incoming_Email.eml --cache runs/20261211T132534Z --no-answers
  bash scripts/compare_runs.sh runs/latest        # PASS: your run reproduces the recorded run
  PIPELINE_RUN=$PWD/runs/20261211T132534Z bash ui.sh
  ```

- **C. Full cold run on a RunPod GPU:** every page is read again.

## Input (not included)

The supplied test input belongs to the evaluator and is not in this repository. To confirm your copy is the one processed:

- `Financial_Review_Incoming_Email.eml`: SHA-256 `a65dec29efd2665601dd9417ecf84f124a651a520e6eb1427367a1724086a805`
- `Financial.pdf` (decoded from the email): SHA-256 `fe89016601a8cee2c78a991c6269a2227c7e395a7dfa87435008db8c4ef35369`

The stored evidence (chunks, answers) still quotes the email's text, because that is what the pipeline extracted.

## Repository map

| Path | Contents |
|---|---|
| `pipeline/` | All stages, the answer tools and checker, the UI server |
| `run.sh`, `setup.sh`, `ask.sh`, `ui.sh`, `test_cases.sh` | Entry points |
| `locks/` | Pinned package versions of every environment |
| `tests/` | Frozen test cases and offline tests |
| `demos/` | The 7 failure tests and their recorded results |
| `evaluation/reference/` | Gold set (9 pages, 670 facts), answer keys v1 and v2, review decisions, adjudication log |
| `evaluation/scorers/` | The scorers used for every number above |
| `evaluation/results/` | Score outputs |
| `runs/20261211T132534Z/` | The recorded run: receipts, manifest, raw readings, reconciled cells, chunks, answers, raw API responses, test suites, `EVIDENCE.md` |
| `docs/` | Runbooks |

## Known limits

1. **Accuracy proven on a sample:** full-document accuracy is proven on the 9 hand-checked pages, not all 254. Elsewhere it rests on two readers agreeing, re-added table totals and the ink-coverage check. A sample cannot establish full extraction, so this repository does not claim it.
2. **Cells not confirmed by two readers:**
   - 193 table cells were read by one reader only. Answers that use them say so.
   - 8 cells are unresolved between readers. Answers that rest on them are held, never released as fact.
3. **Tie-break gap:** the tie-break reader read 253 of 254 pages, missing page 210. This is recorded as a failed advisory stage in `EVIDENCE.md`.
4. **Intake:** from an authorised .eml file. Live mailbox connectivity is not demonstrated.
5. **Strict checker:** the checker holds an answer rather than release a number it cannot match. This can hold a correct answer; it happened once and that case is fixed.
6. **Cross-page continuity is not implemented (brief R04):** chunks never span pages. At least 16 sentences and 3 of 167 tables continue onto the next page, and each sits in two unlinked chunks. Running page headers, footers and page numbers also sit inside text chunks. Search finds both halves and the answering model can read whole pages, and no scored fact was affected, but the halves are not linked.
7. **Chunk size:** chunks break only between whole paragraphs, so the size limit never cuts a sentence. However:
   - The size limit (about 350 words) is checked after each whole paragraph, so 40 chunks run longer. About 23 (1.3%) probably exceed the embedding model's 512-token window, so their final sentences don't count towards meaning search. Keyword search and the answering model still see their full text.
8. **Source inconsistencies:** the report itself contains two internal inconsistencies (page 109 total, page 18 GDP per capita). Answers report what is printed.
