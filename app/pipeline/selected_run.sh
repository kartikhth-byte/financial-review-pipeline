# Source after env.sh. Never infer the selected case from a global symlink.
[[ -n "${PIPELINE_RUN:-}" && -d "$PIPELINE_RUN" ]] || {
  echo 'STOP: select a case by setting PIPELINE_RUN to a verified document directory.' >&2
  exit 2
}
RUN=$(cd "$PIPELINE_RUN" && pwd -P) || exit 2
[[ -f "$RUN/receipts/c2_verify.json" ]] || { echo 'STOP: select a case with verified storage.' >&2; exit 2; }
export PIPELINE_RUN="$RUN"
selection=$("$PY" select_run.py "$RUN") || exit 2
unset PIPELINE_DOCUMENT_IDS PIPELINE_CASE_ID PIPELINE_DOCUMENT_ID
if [[ -n "$selection" ]]; then
  read -r PIPELINE_CASE_ID PIPELINE_DOCUMENT_ID email_sha <<< "$selection"
  export PIPELINE_CASE_ID PIPELINE_DOCUMENT_ID
  if [[ -n "$email_sha" ]]; then
    export SLICE_LEDGER="${SLICE_LEDGER:-${ANSWER_LEDGER:-$(dirname "$(dirname "$(dirname "$RUN")")")/.budgets/$email_sha.jsonl}}"
  fi
fi
export ANSWER_BUDGET_USD="${ANSWER_BUDGET_USD:-0}"
export SLICE_BUDGET_USD="${SLICE_BUDGET_USD:-0}"
export SLICE_LEDGER="${SLICE_LEDGER:-${ANSWER_LEDGER:-$RUN/logs/slice.jsonl}}"
export ANSWER_LEDGER="${ANSWER_LEDGER:-$SLICE_LEDGER}"
