# Demo on KT's Mac: restore the final run, start the UI, run the test suite

Do this **after** the final re-run (RUNBOOK_RERUN) is packaged. Run everything on the Mac; no pod needed.

## Rules (unchanged)
- API key only via `read -s`.
- Never edit outputs.
- Report failures as they happened.
- Run the test suite **once**. If a case fails, report it; do not re-ask or change anything to make it pass.

## 1. Folder and code
```
mkdir -p ~/Tools/pipeline_execution/demo && cd ~/Tools/pipeline_execution/demo
unzip -o pipeline_final.zip      # the same kit as the re-run
```
From the re-run's `results_final.zip`, copy into `pipeline_final/runs/` the good run's folder: the name in `GOOD_RUN.txt`, without its `pages/`. The UI re-renders pages from the PDF stored in the database and checks each one against the recorded pixel hash, so the 254 page images are not needed.

## 2. Database (Homebrew, as in stages B and C)
```
brew install postgresql@16 pgvector && brew services start postgresql@16
createdb pipeline_demo
pg_restore --no-owner -d pipeline_demo <results>/db/pipeline.dump
psql -d pipeline_demo -c "select count(*) from chunks"      # expect 1761
```

## 3. Python environment
```
python3 -m venv ~/Tools/pipeline_execution/demo/venv
~/Tools/pipeline_execution/demo/venv/bin/pip install "psycopg[binary]" sentence-transformers pillow pypdfium2 anthropic numpy
```

## 4. Environment for every terminal you use
```
cd ~/Tools/pipeline_execution/demo/pipeline_final
export PY=~/Tools/pipeline_execution/demo/venv/bin/python PG_EXTERNAL=1
export PIPELINE_DSN="dbname=pipeline_demo" HF_HOME=~/.cache/huggingface
export PIPELINE_RUN=$(pwd)/runs/<GOOD_RUN>
read -s ANTHROPIC_API_KEY; export ANTHROPIC_API_KEY
```

## 5. Checks before the UI (no cost)
Run the offline chat test:
```
cd pipeline && ANSWER_BUDGET_USD=1 $PY ../tests/test_chat_offline.py && cd ..
```
Expected: ALL PASS. Then confirm the stored data still verifies:
```
cd pipeline && $PY c2_verify.py --run $PIPELINE_RUN --chunks $PIPELINE_RUN/stageC && cd ..
```
Expected: status `ok`, 1761/1761.

## 6. Start the UI
```
bash ui.sh
```
Open the printed `http://localhost:8765/?token=…` link in Chrome. Then check:
- the start screen shows four example questions
- the "How it was checked" tab lists 6–7 ticked lines
- page images open, for example by asking one example question and clicking its page button

## 7. Run the frozen test suite once (about $1.50–2)
With the UI still running, in a second terminal (same environment as step 4):
```
bash test_cases.sh
```
It asks 15 frozen questions (`tests/cases.json`, fingerprint 5ca8f6d4…) and writes `runs/<GOOD_RUN>/test_cases/<time>/summary.md`.

## 8. Screenshots
In the UI, take these at a normal laptop window size:
1. The start screen.
2. Any test-suite answer with its page open. Search for the session in the UI by opening `http://localhost:8765/?token=…&session=tests-<tag>-T02`; the tag is in the case files.
3. The T05 → T06 follow-up (`…&session=tests-<tag>-T05`).
4. T13 or T14: the ask-back or the decline.
5. The "How it was checked" tab.

Save them as PNGs in `~/Tools/pipeline_execution/demo/screenshots/`.

## 9. Hand back
Zip `runs/<GOOD_RUN>/test_cases/` plus the screenshots as `demo_results.zip`, with its sha256, in `~/Tools/pipeline_execution/demo/`. Leave the database and the UI set up; KT will use them on Sunday.

Report back briefly:
- the offline test result
- the verify result
- the test-suite line "n of 15 passed" and any failing case's checks, quoted
- the spend from `runs/<GOOD_RUN>/logs/answer_budget.jsonl`
