#!/usr/bin/env bash
# Set up on your own Linux or macOS machine (no RunPod, no GPU). Re-runs the pipeline from the recorded readings.
# Needs: uv, Python 3.12, Tesseract, ClamAV (with definitions: run freshclam once), Postgres 16 with the pgvector extension.
#   macOS:  brew install uv tesseract clamav postgresql@16 pgvector     (then: freshclam)
#   Ubuntu: apt install tesseract-ocr clamav postgresql-16 postgresql-16-pgvector; pip install uv; freshclam
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); V=$HERE/.venvs; miss=0
for x in uv tesseract clamscan pg_ctl initdb; do
  if ! command -v $x >/dev/null && [[ ! ( $x == pg_ctl || $x == initdb ) || ! -x ${PG_BIN:-/usr/lib/postgresql/16/bin}/$x ]]; then echo "MISSING: $x"; miss=1; fi
done
[[ $miss -eq 0 ]] || { echo "Install the missing tools (see the top of this file), then run again."; exit 1; }
PG_BIN=${PG_BIN:-$(dirname "$(command -v pg_ctl 2>/dev/null || echo /usr/lib/postgresql/16/bin/pg_ctl)")}
"$PG_BIN/pg_ctl" --version | grep -q " 16\." || echo "NOTE: $("$PG_BIN/pg_ctl" --version); the recorded run used Postgres 16"
if [[ -n "${BC_LOCK:-}" ]]; then BC=$BC_LOCK; elif [[ "$(uname)" == Darwin ]]; then BC=$HERE/locks/mac_demo.txt; else BC=$HERE/locks/stagebc.txt; fi
uv venv -q --allow-existing -p 3.12 "$V/tools"
uv pip install -q --python "$V/tools/bin/python" -r "$HERE/locks/tools.txt" -r "$HERE/locks/round2_runtime.txt"
uv venv -q --allow-existing -p 3.12 "$V/stagebc"
uv pip install -q --python "$V/stagebc/bin/python" -r "$BC" -r "$HERE/locks/round2_runtime.txt"
cat > "$HERE/local.env" <<ENV
# Written by setup_local.sh. Load with: source local.env
export VENVS="$V" TOOLS_PY="$V/tools/bin/python" PY="$V/stagebc/bin/python"
export PG_LOCAL=1 PG_BIN="$PG_BIN" PGDATA_ROOT="$HERE/.pgdata" PGPORT=55432
export PIPELINE_DSN="host='$HERE/.pgdata/sock' port=55432 user=postgres dbname=postgres"
export HF_HOME="${HF_HOME:-$HERE/.huggingface}" EMBED_BACKEND=${EMBED_BACKEND:-st:BAAI/bge-small-en-v1.5} EMBED_DIM=${EMBED_DIM:-384}
ENV
"$V/tools/bin/python" -c "import anthropic, pypdfium2, PIL; print('stage A environment ok')"
"$V/stagebc/bin/python" -c "import langgraph.graph, langchain_postgres, langchain_text_splitters, psycopg, numpy, scipy, openpyxl, docx, pptx; print('stage B/C environment ok')"
echo "setup done. Next: source local.env"
