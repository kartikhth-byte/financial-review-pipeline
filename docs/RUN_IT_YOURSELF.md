# Run it yourself

There are three ways to check this work. Each one goes deeper than the one before, and each needs more setup.

| | What you check | Needs | Time | Cost |
|---|---|---|---|---|
| A | Re-score the recorded answers and extraction | Python 3 only | 5 min | $0 |
| B | Re-run the whole pipeline on your laptop and confirm it reproduces the recorded run, then use the UI | The supplied .eml, Postgres 16 + pgvector, ClamAV, Tesseract | ~20 min setup, ~7 min run | $0, or about $0.10 per question you ask |
| C | Full cold run: every page read again from scratch | A RunPod GPU pod and an Anthropic API key | Hours | GPU time plus paid page reads |

Path B was tested end to end on a clean Linux account from a fresh clone of this repository. The re-run produced byte-identical reconciled cells and chunks, and pixel-identical pages, compared with the recorded run.

## A. Re-score the evidence (no install)

```bash
git clone https://github.com/kartikhth-byte/financial-review-pipeline && cd financial-review-pipeline
python3 evaluation/scorers/score_answers.py --key evaluation/reference/answer_key_v2.json \
  --answers runs/20261211T132534Z/answers_final_code --gold evaluation/reference/gold_v1.json --out /tmp/rescore
```

Expect 41 PASS and 3 REVIEW. The three REVIEW fields are judgement calls ("does not speculate beyond the footnote"). The reviewer's decisions are in `evaluation/reference/review_decisions_final_code.json`. The test-suite outcomes are in `runs/20261211T132534Z/test_cases/20261211T161255Z/summary.md`, and every stage's receipt is in `runs/20261211T132534Z/receipts/`.

## B. Re-run on your laptop (no GPU)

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

These steps were tested end to end on Linux. On macOS the same pipeline runs the live demo, but this exact setup script hasn't been run on a clean Mac.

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

The code in this repository differs from the code that produced `runs/20261211T132534Z` only in ways that don't affect outputs:

- local-mode database support in `pipeline/pg.sh`
- `setup_local.sh`
- argument handling in `run.sh`, so relative paths work
- Reader 1 checking cached outputs without the GPU environment
- a separate spend ledger for UI questions (`ANSWER_LEDGER`)

The comparison in step B4 confirms the outputs are unchanged. The commit history shows each change.
