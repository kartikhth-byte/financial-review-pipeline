# Final re-run (Saturday 12 Dec): one fix, one clean run

## Why
The answer to Q5 said Figure 2 "says they may be rounded". Figure 2 does not say that; the words came from the pipeline's own label on that chunk. This kit makes such labels unmistakable ("pipeline note: …", "pipeline check: …") and adds one prompt rule: never attribute pipeline notes to the report. Re-chunking changes the 26 figure chunks, so this run uses a fresh database, so no old labels remain searchable.

All other changes since the last run are already-reviewed fixes:
- your 4 fixes (cache stop, ink-check exit code, live answer filenames, $6 cap)
- the database folder provisioning fix for the network volume
- an answers receipt, so EVIDENCE no longer says "not run"
- the demo chat UI and its offline test
- a count of leftover chunks in `c2_verify`

## Budget
- **Readers: $0.** Every page comes from the cache; stop if `a35_reader_cache` is not 254/254.
- **Answers: about $1.40**, cap $6.
- **Pod: about 1 hour.**

Same rules as before:
- API key only via `read -s`.
- Never edit outputs.
- Report failures as they happened.
- Don't open or summarise the answers in your report (KT scores them against a frozen key).

## Steps
1. Start the pod with the `financial-bakeoff` volume. Unzip `pipeline_final.zip` into `/workspace/final/` (replaces the kit; your `runs/` folder stays). Run `bash setup.sh`, then apply your torchvision workaround again if setup needs it, and log it as before.
2. Use a fresh database: `export PGDATA_ROOT=/workspace/pipeline_db_v2`. Keep the old database untouched.
3. Run the main pipeline, with the previous good run as the cache:
   ```
   read -s ANTHROPIC_API_KEY; export ANTHROPIC_API_KEY
   bash run.sh /workspace/pipeline_run/input/Financial_Review_Incoming_Email.eml --cache runs/20261211T072905Z
   ```
   Expected: EVIDENCE.md says COMPLETE, cache 254/254, `c3_answers` ok, and `c2_verify` reports `chunks_in_db_not_from_this_run: 0`.
4. Run the failure demos: `bash demos/run_demos.sh /workspace/pipeline_run/input/Financial_Review_Incoming_Email.eml`. Expected: 7/7.
5. Run the offline chat test:
   ```
   cd pipeline && source env.sh
   PIPELINE_RUN=$(readlink -f ../runs/latest) ANSWER_BUDGET_USD=1 $PY ../tests/test_chat_offline.py
   cd ..
   ```
   Expected: ALL PASS. (No live chat questions on the pod; the UI demo will run on KT's Mac.)
6. Run `bash package.sh`. Then make the same scoring subset as last time from the new good run, as `scoring_subset_v2.zip` with its sha256.
7. Stop the pod. Do not delete it or the volume.

## Report back (short)
Report these, and quote any failure exactly:
- the EVIDENCE result line
- the cache count
- the VERIFIED/HELD counts
- the demos result (n/7)
- the offline test result
- the spend
- both zip paths
