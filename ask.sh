#!/usr/bin/env bash
# Ask the stored report a new question:  bash ask.sh "your question"     (answers go to <run>/answers_live/)
set -uo pipefail; cd "$(dirname "$0")/pipeline"; source ./env.sh
RUN=${PIPELINE_RUN:-$(readlink -f ../runs/latest)}; export PIPELINE_RUN=$RUN
export ANSWER_BUDGET_USD=${ANSWER_BUDGET_USD:-6}   # cumulative cap for this run's answer ledger (main run spends ~$1.3)
[[ -n "${ANTHROPIC_API_KEY:-}" ]] || { echo "STOP: type 'read -s ANTHROPIC_API_KEY; export ANTHROPIC_API_KEY' first"; exit 1; }
[[ -n "${PG_EXTERNAL:-}" ]] || { bash pg.sh status >/dev/null 2>&1 || bash pg.sh start; }   # PG_EXTERNAL=1: a database you run yourself (e.g. on a Mac)
$PY ask.py "$1" --out $RUN/answers_live
