#!/usr/bin/env bash
# Enter a private session with the frozen CPU readers. Run from the handover root.
set -euo pipefail
umask 077
ROOT=$(cd "$(dirname "$0")" && pwd)
cd "$ROOT/app"
source local.env
# Force a UTF-8 locale before initdb. A minimal Linux install can otherwise default to SQL_ASCII.
if [ "$(uname -s)" = Linux ];then export LANG=C.UTF-8 LC_ALL=C.UTF-8;else export LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8;fi
check_encoding() {
  enc=$("$PG_BIN/psql" "$PIPELINE_DSN" -X -A -t -v ON_ERROR_STOP=1 -c 'SHOW server_encoding')
  if [ "$enc" != UTF8 ];then echo "STOP. Expected UTF8, found $enc. Preserve this cluster. Use a clean UTF-8 installation.";exit 3;fi
}
unset ANTHROPIC_API_KEY RUNPOD_API_KEY OPENAI_API_KEY SLICE_LEDGER ANSWER_LEDGER
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 LANGSMITH_TRACING=false
export SLICE_BUDGET_USD=0 RUN_BUDGET_USD=0 ANSWER_BUDGET_USD=0 OCR_BUDGET_USD=0
export DOCLING_PY="$ROOT/docling/bin/python" DOCLING_MODELS="$ROOT/models" OMP_NUM_THREADS=2 OMP_THREAD_LIMIT=1
export EMBED_BACKEND="st:$ROOT/bge"
if [ "$#" -lt 1 ];then echo "Choose read, view or stop.";exit 2;fi
if [ "$1" = stop ]; then exec bash pipeline/pg.sh stop; fi
test -x "$DOCLING_PY" && test -f "$ROOT/bge/model.safetensors" || { echo 'Missing model setup'; exit 2; }
if [ "$1" = read ]; then
  input=$2
  if [[ $input != /* ]];then echo 'Supply an absolute input path.';exit 2;fi
  test -f "$input"
  bash pipeline/pg.sh start
  check_encoding
  "$PG_BIN/psql" "$PIPELINE_DSN" -X -v ON_ERROR_STOP=1 -c 'CREATE EXTENSION IF NOT EXISTS vector;'
  key=$(shasum -a 256 "$input" |cut -c1-24)
  casepath="$ROOT/cases/email-$key"
  if [ -e "$casepath" ];then echo 'Already exists. Preserve the case and inspect its receipts.';exit 2;fi
  bash run.sh "$input" --root "$ROOT/cases"
  "$PY" "$ROOT/verify_case.py" "$casepath"
  "$PY" scripts/check_case.py --case "$casepath" > /dev/null
  printf 'Recomputed the stage checks. Review %s\n' "$casepath"
elif [ "$1" = view ];then
  casepath=$2
  test -f "$casepath/documents/thread/receipts/c2_verify.json"
  bash pipeline/pg.sh start
  check_encoding
  read -r -s -p "Choose a temporary local access code: " UI_TOKEN;echo
  test -n "$UI_TOKEN"
  export UI_TOKEN
  exec "$PY" pipeline/ui_server.py --run "$casepath/documents/thread" --host 127.0.0.1 --port 8765
else
 echo 'Use read with the full email path, view with the full case folder, or stop.';exit 2
fi
