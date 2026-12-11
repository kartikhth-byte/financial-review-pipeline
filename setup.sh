#!/usr/bin/env bash
# One-time setup on a fresh RunPod pod (system packages live on the container disk and vanish when the pod is recreated;
# the Python environments live on the network volume and are reused). Safe to run again.
set -euo pipefail
source "$(dirname "$0")/pipeline/env.sh"
apt-get update -y >/dev/null
apt-get install -y clamav tesseract-ocr curl ca-certificates >/dev/null
bash "$(dirname "$0")/pipeline/setup_BC.sh"                                  # Postgres 16 + pgvector + stagebc venv
[[ -s "$(dirname "$0")/locks/stagebc.txt" ]] || uv pip install --python $PY numpy scipy pillow pypdfium2 >/dev/null   # ink-coverage check (pinned via the lock when present)
$TOOLS_PY -c "import anthropic, pypdfium2, PIL; print('stage A env ok')"
$PY -c "import psycopg, sentence_transformers, numpy, scipy; print('stage B/C env ok')"
for x in clamscan freshclam tesseract; do command -v $x >/dev/null || { echo "MISSING $x"; exit 1; }; done
[[ -x $VENVS/vllm_0111/bin/vllm && -x $VENVS/paddle/bin/python ]] && echo "Reader 1 envs present" || echo "NOTE: Reader 1 envs missing — only needed if a page is not in the cache"
echo "setup done"
