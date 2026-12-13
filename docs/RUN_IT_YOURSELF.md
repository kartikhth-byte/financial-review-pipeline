# Run it yourself

There are three ways to check this work. Each one goes deeper than the one before, and each needs more setup.

| | What you check | Needs | Time | Cost |
|---|---|---|---|---|
| A | Re-score the recorded answers and extraction | git and Python 3, nothing to install | 10 min | $0 |
| B | Re-run the whole pipeline on your laptop and confirm it reproduces the recorded run, then use the UI | The supplied .eml, Postgres 16 + pgvector, ClamAV, Tesseract | ~20 min setup, ~7 min run | $0, or about $0.10 per question you ask |
| C | Full cold run: every page read again from scratch | A RunPod GPU pod and an Anthropic API key | Hours | GPU time plus paid page reads |

Path B was tested end to end on a clean Linux account from a fresh clone of this repository. The re-run produced byte-identical reconciled cells and chunks, and pixel-identical pages, compared with the recorded run. For customer installation, use [QUICKSTART.md](QUICKSTART.md), which has the complete Mac and Windows/WSL steps. The owner also confirmed a working Mac mini installation after the ink-check fix on 2026-12-13; Windows remains unvalidated.

## A. Re-score the evidence (no install)

You need `git` and Python 3.9 or newer (check with `python3 --version`; on Windows type `python` instead of `python3`). The scorers use only Python's standard library, so there is nothing to install.

**Step 1. Download the repository**

```bash
git clone https://github.com/kartikhth-byte/financial-review-pipeline
cd financial-review-pipeline
```

**Step 2. Re-score the answers to the email's questions**

```bash
python3 evaluation/scorers/score_answers.py \
  --key evaluation/reference/answer_key_v2.json \
  --answers runs/20261211T132534Z/answers_final_code \
  --gold evaluation/reference/gold_v1.json \
  --out rescore_answers
```

It prints a summary. Check these lines:

```
"answer_key_sha256": "f0dd7a58b6ded73c925167a6d9aa0bf16e18ba0d7460362fcd4dbac33eda3a44",
"required_fields": 38,
"pass": 37,
"fail": 0,
"review": 1,
"must_not_rules": { "PASS": 4, "FAIL": 0, "REVIEW": 2 },
"claims_incorrect": 0,
```

- `fail: 0` means no required fact was wrong or missing.
- `REVIEW` marks the 3 fields a script can't judge (for example "does not speculate beyond the footnote").
- Open `rescore_answers/answer_score.md` to read each REVIEW item next to the answer text. Then open `evaluation/reference/review_decisions_final_code.json`, which records the reviewer's decision on each of the three. 37 + 1 reviewed = 38/38; 4 + 2 reviewed = 6/6.

**Step 3. Re-score the extraction against the hand-checked pages**

```bash
python3 evaluation/scorers/score_extraction.py \
  --run runs/20261211T132534Z \
  --gold evaluation/reference/gold_v1.json \
  --out rescore_extraction
```

Check these lines:

```
"gold_sha256": "ba88a2341b5e951685ffe80a6b891d9739d43aeaa89edf0a553aa22908697935",
"recall_facts": { "correct": 668, "total": 668 },
"table_cells": "399/399",
"error_counts": { "wrong_column": 0, "sign_error": 0, "wrong_value": 0, "not_located": 0, "text_errors": 0, "invented": 0 },
"numeric_precision": 0.9941,
```

The precision is below 1.0 because of 3 numbers on page 7 (25, 335, 2024). They are printed on the page, in the Darlington label "(335)" and the footer "2024–25", and they are stored twice: once in the page's label list and once paired with their values. Nothing was invented (`invented: 0`).

**Step 4. Confirm the references are the frozen ones**

The two hashes printed above must match the fingerprints recorded when the references were frozen, before any scoring:

| Reference | SHA-256 (frozen) |
|---|---|
| Answer key v2 (`answer_key_v2.json`) | `f0dd7a58b6ded73c925167a6d9aa0bf16e18ba0d7460362fcd4dbac33eda3a44` |
| Gold set, 9 pages (`gold_v1.json`) | `ba88a2341b5e951685ffe80a6b891d9739d43aeaa89edf0a553aa22908697935` |


**Step 5. Check the rest of the recorded run**

| What | Where | Look for |
|---|---|---|
| Every stage, pass or fail | `runs/20261211T132534Z/EVIDENCE.md` | The stage table; anything that failed is listed, not hidden |
| Unseen question types | `runs/20261211T132534Z/test_cases/20261211T161255Z/summary.md` | 15 of 15 passed |
| Deliberate failures | `demos/results/DEMOS.md` | 7 of 7 caught |
| Each answer in full | `runs/20261211T132534Z/answers_final_code/Q1.json` … `Q9.json` | The answer text, every number with its source cell or page, and `"status": "VERIFIED"` |

## B. Re-run on your laptop (no GPU)

The simplest way is `bash start_demo.sh <path to the .eml>`, which does steps 2–5 below in one go; see [QUICKSTART.md](QUICKSTART.md). The steps below are the same thing done by hand.

The repository holds the raw readings of all 254 pages from the recorded run. The pipeline renders each page again on your machine and reuses an earlier reading only when the rendered pixels are byte-identical. Everything after the readers runs for real:

- reconciliation, arithmetic checks and the ink-coverage check
- chunking with the conservation check
- storage, the repeat-delivery test, the restart test, and verification

**1. Install the tools**

```bash
# macOS
brew install uv tesseract clamav postgresql@16 pgvector && freshclam
# Ubuntu / Debian
sudo apt install tesseract-ocr clamav postgresql-16 postgresql-16-pgvector && pip install uv && sudo freshclam
```

If `pg_ctl` isn't on your PATH, point `PG_BIN` at it:

- Ubuntu: `export PG_BIN=/usr/lib/postgresql/16/bin`
- macOS: `export PG_BIN=$(brew --prefix postgresql@16)/bin`. Homebrew's `postgresql@16` is keg-only, so it isn't on the PATH.

macOS notes:

- Homebrew's ClamAV needs a config file before `freshclam` runs: copy `$(brew --prefix)/etc/clamav/freshclam.conf.sample` to `freshclam.conf` in the same folder and delete its `Example` line.
- pgvector must be built for the same Postgres version. If the run stops at `c2_store` saying the `vector` extension is missing, install pgvector for Postgres 16.

These manual steps were tested end to end on Linux. The owner-confirmed Mac mini setup used the `start_demo.sh` route in [QUICKSTART.md](QUICKSTART.md), which prepares the ClamAV configuration and builds pgvector for Postgres 16 when needed. Prefer that route for customer installation; the manual sequence here has not been separately validated on a clean Mac.

**2. Set up** (creates `.venvs/` from the pinned versions in `locks/`, writes `local.env`)

```bash
bash setup_local.sh
source local.env
```

**3. Run.** Put the supplied `Financial_Review_Incoming_Email.eml` anywhere. This step needs no API key:

```bash
bash run.sh ~/Downloads/Financial_Review_Incoming_Email.eml --cache runs/20261211T132534Z --no-answers
```

The last lines should read `run complete`. If anything fails, the run stops at that stage and `EVIDENCE.md` in the new run folder says where and why.

**4. Confirm it reproduces the recorded run**

```bash
bash scripts/compare_runs.sh runs/latest
```

Expect `PASS: your run reproduces the recorded run`. If your machine renders pages differently, the cache step stops with the differing pages listed, rather than reading them again silently.

**5. Use the UI**

```bash
read -s ANTHROPIC_API_KEY; export ANTHROPIC_API_KEY     # optional: without it you can browse but not ask
export ANSWER_BUDGET_USD=5                              # your own spend cap for questions asked in the UI
PIPELINE_RUN=$PWD/runs/20261211T132534Z bash ui.sh
```

Open the printed `http://localhost:8765/?token=...` link. You'll see three tabs:

- **Ask:** type any question about the report or the email. Each answer shows whether every number was matched to the source, with page buttons that open the page with the source highlighted. Follow-ups use the earlier turns.
- **Email questions:** the nine questions from the email, plus three extra checks, each with its expected values ticked.
- **How it was checked:** every check, with numbers.

Questions asked in the UI are counted in their own ledger (`logs/ui_answer_budget.jsonl`) against `ANSWER_BUDGET_USD`. A typical question costs about $0.05–0.15.

To have your re-run answer the nine questions as well (about $1.20), drop `--no-answers` in step 3, with your API key set.

## C. Full cold run on a GPU (RunPod)

This repeats every page read: Reader 1 (PaddleOCR-VL on the GPU) and Readers 2 and 3 (Claude, paid per page).

1. Create a RunPod GPU pod with at least 48 GB of GPU memory (an A40 works) and a network volume mounted at `/workspace`.
2. Create the reader environments from the locks, under `/workspace/bakeoff/venvs` (or set `VENVS`):
   - `paddle` from `locks/paddle.txt`
   - `vllm_0111` from `locks/vllm_0111.txt`; its CUDA builds of torch come from `https://download.pytorch.org/whl/cu130`
   - `tools` from `locks/tools.txt`
3. Run `bash setup.sh`. It installs the system packages, Postgres 16 + pgvector and the stage B/C environment.
4. Set your key, then run with no cache:
   ```bash
   read -s ANTHROPIC_API_KEY; export ANTHROPIC_API_KEY
   bash run.sh Financial_Review_Incoming_Email.eml
   ```
5. Results go to `runs/<timestamp>/`, with `EVIDENCE.md` and a receipt per stage.

Reader budgets are capped in `run.sh` (`READER_BUDGET_USD`, default $12 per Claude reader). This path is how the recorded run's readings were produced. It hasn't been repeated from a blank volume since, so expect to adjust paths for your pod.

## Changes after the recorded run

Local installation changes include:

- local-mode database support in `pipeline/pg.sh`
- `setup_local.sh`
- argument handling in `run.sh`, so relative paths work
- Reader 1 checking cached outputs without the GPU environment
- a separate spend ledger for UI questions (`ANSWER_LEDGER`)
- four additional, input-identity-checked ink reviews for the Mac setup; see [MAC_INK_REVIEW.md](MAC_INK_REVIEW.md)

The additional reviews can change the ink-check receipt from `needs_review` to `ok` for the inspected inputs; they do not change the extracted readings, canonical cells, chunks, or historical run records. The comparison in step B4 checks canonical cells, chunks, and page pixels against the recorded run. The commit history shows each change.
