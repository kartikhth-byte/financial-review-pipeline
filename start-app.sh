#!/usr/bin/env bash
# One local workspace. No model or provider credentials at startup.
set -euo pipefail
umask 077
ROOT=$(cd "$(dirname "$0")" && pwd -P)
cd "$ROOT/app"
if [[ ! -f local.env || ! -f "$ROOT/bge/model.safetensors" || ! -x "$ROOT/docling/bin/python" ]]; then
    echo 'Run bash prepare-cpu.sh from the checkout before starting the app.' >&2
    exit 2
fi
exec env -i HOME="$HOME" PATH="$PATH" bash -eu -o pipefail -c '
  source ./local.env
  if [[ $(uname -s) == Linux ]];then export LANG=C.UTF-8 LC_ALL=C.UTF-8
  else export LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8; fi
  export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 LANGSMITH_TRACING=false
  export SLICE_BUDGET_USD=0 RUN_BUDGET_USD=0 ANSWER_BUDGET_USD=0 OCR_BUDGET_USD=0
  export DOCLING_PY="$1/docling/bin/python" DOCLING_MODELS="$1/models" OMP_NUM_THREADS=2 OMP_THREAD_LIMIT=1
  export EMBED_BACKEND="st:$1/bge"
  bash pipeline/pg.sh start
  test "$("$PG_BIN/psql" "$PIPELINE_DSN" -XAt -c "SHOW server_encoding")" = UTF8 || { echo "A UTF-8 database is required.";exit 2; }
  "$PG_BIN/psql" "$PIPELINE_DSN" -X -v ON_ERROR_STOP=1 -c "CREATE EXTENSION IF NOT EXISTS vector;"
  read -r -s -p "Choose a temporary local access code: " UI_TOKEN; echo
  test -n "$UI_TOKEN"; export UI_TOKEN
  exec "$PY" -B pipeline/ui_server.py --inbox --run "$1/cases" --host 127.0.0.1 --port 8765
' r4 "$ROOT"
