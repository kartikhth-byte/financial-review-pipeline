#!/usr/bin/env bash
# Demo UI: ask questions (with follow-ups), see each number's source on the page, browse the run evidence.
#   bash ui.sh             -> http://localhost:8765/?token=...   (on the pod, reach it with: ssh -L 8765:localhost:8765 <pod ssh>)
#   bash ui.sh --public    -> listens on all interfaces, for the RunPod HTTP proxy (port 8765 must be exposed on the pod)
# The printed link carries a random access token; anyone with it can ask paid questions up to ANSWER_BUDGET_USD.
set -uo pipefail; cd "$(dirname "$0")/pipeline"; source ./env.sh
RUN=${PIPELINE_RUN:-$(readlink -f ../runs/latest)}
[[ -f $RUN/receipts/c2_verify.json ]] || { echo "STOP: $RUN has no completed storage step; run bash run.sh first"; exit 1; }
[[ -n "${ANTHROPIC_API_KEY:-}" ]] || echo "NOTE: no ANTHROPIC_API_KEY — you can browse saved answers and evidence, but asking will fail. Type: read -s ANTHROPIC_API_KEY; export ANTHROPIC_API_KEY"
[[ -n "${PG_EXTERNAL:-}" ]] || { bash pg.sh status >/dev/null 2>&1 || bash pg.sh start; }   # PG_EXTERNAL=1: a database you run yourself (e.g. on a Mac)
HOST=127.0.0.1; [[ "${1:-}" == "--public" ]] && HOST=0.0.0.0
export ANSWER_BUDGET_USD=${ANSWER_BUDGET_USD:-6}
export ANSWER_LEDGER=${ANSWER_LEDGER:-$RUN/logs/ui_answer_budget.jsonl}   # questions asked here have their own ledger; the recorded runs' spend is not counted
exec $PY ui_server.py --run "$RUN" --host $HOST --port ${UI_PORT:-8765}
