#!/usr/bin/env bash
# R4 runs as a separate, interactive step on a completed local email import.
set -euo pipefail
umask 077
root=$(cd "$(dirname "$0")" && pwd -P)
if [[ $# != 2 || ( $1 != --check && $1 != --run ) || $2 != /* ]]; then
  echo 'Usage: bash analyze-conversation.sh --check|--run "/absolute/path/to/cases/email-..."' >&2
  exit 2
fi
cd "$root/app"
if [[ ! -f local.env || ! -f .pgdata/pgdata/PG_VERSION || ! -f "$2/receipts/process_email.json" ]]; then
  echo 'First install the CPU package and finish the offline read in this checkout.' >&2
  exit 2
fi
# Ignore shell provider credentials, alternate endpoints, ledgers and budgets.
exec env -i HOME="$HOME" PATH="$PATH" bash -eu -o pipefail -c '
  source ./local.env
  if [[ $(uname -s) == Linux ]]; then export LANG=C.UTF-8 LC_ALL=C.UTF-8
  else export LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8; fi
  export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1
  export LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false
  export EMBED_BACKEND="st:$1/bge" OMP_NUM_THREADS=2 OMP_THREAD_LIMIT=1
  export RUN_BUDGET_USD=0 ANSWER_BUDGET_USD=0 SLICE_BUDGET_USD=0 OCR_BUDGET_USD=0
  test -f "$1/bge/model.safetensors" || { echo "Missing local embedding model."; exit 2; }
  bash pipeline/pg.sh start
  exec "$PY" -B "$1/conversation_cli.py" "$2" "$3"
' r4 "$root" "$1" "$2"
