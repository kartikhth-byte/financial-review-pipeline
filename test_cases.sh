#!/usr/bin/env bash
# Run the frozen question-type test suite (tests/cases.json, 15 cases) once, through the chat layer, and score it.
#   bash test_cases.sh          -> <run>/test_cases/<time>/summary.md   (about $1.50-2 of answers)
set -uo pipefail; cd "$(dirname "$0")/pipeline"; source ./env.sh
RUN=${PIPELINE_RUN:-$(readlink -f ../runs/latest)}; export PIPELINE_RUN=$RUN
[[ -n "${ANTHROPIC_API_KEY:-}" ]] || { echo "STOP: type 'read -s ANTHROPIC_API_KEY; export ANTHROPIC_API_KEY' first"; exit 1; }
[[ -n "${PG_EXTERNAL:-}" ]] || { bash pg.sh status >/dev/null 2>&1 || bash pg.sh start; }
export ANSWER_BUDGET_USD=${ANSWER_BUDGET_USD:-6}
exec $PY run_cases.py
