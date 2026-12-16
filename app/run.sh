#!/usr/bin/env bash
# ONE COMMAND: any email in -> every MIME part accounted for -> virus scan per file -> each document read
# (text layer first, checked against OCR) -> stored, indexed, independently verified -> receipt. Model calls require explicit positive budgets.
#
#   bash run.sh <email.eml or email.msg> [--root runs] [--case-id ID]
#
# Output: <root>/<case_id>/receipts/process_email.json lists every message, every MIME part and every
# attachment with its outcome (read, quarantined, unsupported type, duplicate, empty, awaiting OCR) and reason.
# Questions are asked afterwards from the UI or ask.sh; nothing runs a fixed question list.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
EML=""; ROOT="$HERE/runs"; EXTRA=()
while [[ $# -gt 0 ]]; do case "$1" in
  --root) ROOT=$2; shift 2 ;;
  --case-id) EXTRA+=(--case-id "$2"); shift 2 ;;
  -*) echo "Unknown option: $1" >&2; exit 2 ;;
  *) [[ -z "$EML" ]] || { echo "Only one email can be supplied" >&2; exit 2; }; EML=$(cd "$(dirname "$1")" 2>/dev/null && pwd)/$(basename "$1"); shift ;;
esac; done
[[ -f "$EML" ]] || { echo "usage: bash run.sh <email.eml or email.msg> [--root runs] [--case-id ID]"; exit 2; }
mkdir -p "$ROOT" || exit 1
ROOT=$(cd "$ROOT" && pwd -P) || exit 1
cd "$HERE/pipeline"; [[ -f ./env.sh ]] && source ./env.sh
PYBIN=${PY:-python3}; [[ -x "$PYBIN" ]] || PYBIN=python3
export SLICE_LEDGER="${SLICE_LEDGER:-${ANSWER_LEDGER:-$ROOT/.budgets/$(shasum -a 256 "$EML" | cut -c1-64).jsonl}}"
export SLICE_BUDGET_USD=${SLICE_BUDGET_USD:-0}
export PIPELINE_LOCAL_OCR=1 PIPELINE_CASE_PROOF=1
exec "$PYBIN" process_email.py --eml "$EML" --root "$ROOT" "${EXTRA[@]}"
