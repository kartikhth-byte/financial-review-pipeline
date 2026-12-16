#!/usr/bin/env bash
# ROUND 1 ONLY: reproduces the validated single-report baseline (fixed question list). Not the product path; use run.sh.
# ONE COMMAND: email in -> scanned -> every page read twice -> reconciled -> chunked -> stored + indexed -> questions answered -> evidence.
#
#   bash run.sh <email.eml> [--cache <earlier run folder>] [--no-answers]
#
#   --cache       reuse reader outputs from an earlier run, only for pages whose rendered pixels are identical (saves GPU time and API cost)
#   --no-answers  stop after storage/indexing checks (no Opus calls)
#
# Every stage writes a receipt. The run stops at the first stage that fails and still writes EVIDENCE.md saying where and why.
# Output: runs/<timestamp>/ (runs/latest points to it). The database is shared by all runs, so a repeat delivery can be checked.
set -uo pipefail
HERE=$(cd "$(dirname "$0")/.." && pwd); P=$HERE/pipeline
EML=""; CACHE=""; ANSWERS=1                       # arguments are resolved from where you ran the command
while [[ $# -gt 0 ]]; do case "$1" in
  --cache) CACHE=$(cd "$2" 2>/dev/null && pwd) || { echo "STOP: cache folder not found: $2"; exit 2; }; shift 2 ;;
  --no-answers) ANSWERS=0; shift ;;
  *) EML=$(cd "$(dirname "$1")" 2>/dev/null && pwd)/$(basename "$1"); shift ;;
esac; done
[[ -f "$EML" ]] || { echo "usage: bash run.sh <email.eml> [--cache <earlier run>] [--no-answers]"; exit 2; }
cd "$P"; source ./env.sh
export PIPELINE_RUN=$HERE/runs/$(date -u +%Y%m%dT%H%M%SZ); RUN=$PIPELINE_RUN
mkdir -p $RUN/input $RUN/logs $RUN/receipts; cp "$EML" $RUN/input/; ln -sfn "$RUN" $HERE/runs/latest
exec > >(tee -a $RUN/logs/run.log) 2>&1
echo "== run $RUN  input $(basename "$EML")  cache ${CACHE:-none}  answers $ANSWERS  code $(cat $P/*.py $P/*.sh $P/*.txt | { command -v sha256sum >/dev/null && sha256sum || shasum -a 256; } | cut -c1-16)"

finish() {   # evidence is always written, pass or fail
  $PY evidence.py --run $RUN >/dev/null 2>&1 || $TOOLS_PY evidence.py --run $RUN >/dev/null 2>&1
  echo "== evidence: $RUN/EVIDENCE.md"
}
step() {     # step <name> <command...>: logs exit code and time; stops the run on failure
  local name=$1; shift; local t0=$(date +%s)
  echo; echo "== $(date -u +%H:%M:%S) $name"
  "$@"; local rc=$?
  echo "{\"step\":\"$name\",\"exit\":$rc,\"seconds\":$(( $(date +%s) - t0 ))}" >> $RUN/logs/steps.jsonl
  if [[ $rc -ne 0 ]]; then
    [[ -f $RUN/receipts/$name.json ]] || echo "{\"stage\":\"$name\",\"status\":\"failed\",\"reason\":\"exit code $rc; see logs/run.log\"}" > $RUN/receipts/$name.json
    echo "!! STOPPED at $name (exit $rc). Nothing after this stage ran."; finish; exit 1
  fi
}
advisory() { # like step, but a failure is recorded and the run continues (used only for Reader 3, the tie-breaker)
  local name=$1; shift; echo; echo "== $(date -u +%H:%M:%S) $name (advisory)"; "$@"
  echo "{\"step\":\"$name\",\"exit\":$?,\"advisory\":true}" >> $RUN/logs/steps.jsonl
}
same_fp() { $PY - "$1" "$2" "$3" <<'EOF'
import json, sys; a, b = (json.load(open(x)) for x in sys.argv[1:3]); ok = a == b
json.dump({"stage": sys.argv[3], "status": "ok" if ok else "failed", "before": a, "after": b}, open(sys.argv[1].rsplit("/", 2)[0] + f"/receipts/{sys.argv[3]}.json", "w"), indent=1)
print("unchanged" if ok else "CHANGED"); sys.exit(0 if ok else 1)
EOF
}

# ---- A: intake, admission, pages, readers
step a1_intake        $TOOLS_PY a1_intake.py
step a2_admission     bash a2_scan.sh
step a3_render        $TOOLS_PY a3_render.py
step a35_reader_cache $TOOLS_PY a35_reader_cache.py $CACHE
step a4_reader1       bash a4_reader1_paddle.sh
step a5_reader2_sonnet env READER2_MODEL=claude-sonnet-5-5 READER2_OUT=reader2_sonnet READER2_STAGE=a5_reader2_sonnet \
                       READER2_BUDGET_USD=${READER_BUDGET_USD:-12} $TOOLS_PY a5_reader2_claude.py
advisory a5_reader3_haiku env READER2_MODEL=claude-haiku-5-5 READER2_OUT=reader2_claude READER2_STAGE=a5_reader3_haiku \
                       READER2_BUDGET_USD=${READER_BUDGET_USD:-12} $TOOLS_PY a5_reader2_claude.py
# ---- B: reconcile the readers, arithmetic checks, independent ink-coverage check
step b1_reconcile     $PY b1_reconcile.py --run $RUN --out $RUN/stageB
step b2_arithmetic    $PY b2_arithmetic.py --out $RUN/stageB
step b3_ink_coverage  $PY b3_ink_coverage.py --run $RUN --pages $RUN/pages --out $RUN/stageB/ink --reviews "$P/ink_reviewed.json"
# ---- C: label + chunk (conservation enforced), store + index, prove repeatability
step c1_label_chunk   $PY c1_label_chunk.py --legacy-round1 --run $RUN --recon $RUN/stageB --out $RUN/stageC
if [ "${PG_EXTERNAL:-0}" != "1" ]; then step db_start bash pg.sh start; fi
step c2_store         $PY c2_store.py --run $RUN --chunks $RUN/stageC
cp $RUN/stageC/store_receipt.json $RUN/receipts/c2_store.json
step fp_before        $PY fingerprint.py $RUN/logs/fp_before_repeat.json
step c2_store_repeat  $PY c2_store.py --run $RUN --chunks $RUN/stageC
cp $RUN/stageC/store_receipt.json $RUN/receipts/c2_store_repeat.json
step fp_after         $PY fingerprint.py $RUN/logs/fp_after_repeat.json
step c2_idempotency   same_fp $RUN/logs/fp_before_repeat.json $RUN/logs/fp_after_repeat.json c2_idempotency
step c2_verify        $PY c2_verify.py --run $RUN --chunks $RUN/stageC
# ---- restart: stop and start the database; everything must still be there
if [ "${PG_EXTERNAL:-0}" != "1" ]; then
step db_stop          bash pg.sh stop
step db_restart       bash pg.sh start
step fp_restart       $PY fingerprint.py $RUN/logs/fp_after_restart.json
step restart_unchanged same_fp $RUN/logs/fp_after_repeat.json $RUN/logs/fp_after_restart.json restart_unchanged
fi
step c2_verify        $PY c2_verify.py --run $RUN --chunks $RUN/stageC
# ---- answers (Opus), each mechanically checked against the stored cells
if [[ $ANSWERS == 1 ]]; then
  [[ -n "${ANTHROPIC_API_KEY:-}" ]] || { echo "STOP: no ANTHROPIC_API_KEY for the answer step (use --no-answers to skip it)"; echo '{"stage":"c3_answers","status":"failed","reason":"no API key"}' > $RUN/receipts/c3_answers.json; finish; exit 1; }
  export ANSWER_BUDGET_USD=${ANSWER_BUDGET_USD:-6}
  step c3_requests    $PY c3_receipt.py "$RUN" --record questions.json --policy ../scripts/round1_outcomes.json
  step c3_answers     $PY ask.py --file "$RUN/manifest/questions.json" --out "$RUN/answers"
  step c3_answers     $PY c3_receipt.py $RUN
fi
echo; echo "== $(date -u +%H:%M:%S) run complete"; finish
