#!/usr/bin/env bash
# Use a new folder for each install. Public packages and model weights only.
set -euo pipefail
umask 077
ROOT=$(cd "$(dirname "$0")" && pwd)
cd "$ROOT/app"
unset ANTHROPIC_API_KEY OPENAI_API_KEY RUNPOD_API_KEY HF_TOKEN HUGGING_FACE_HUB_TOKEN
unset UV_INDEX UV_DEFAULT_INDEX HF_HOME EMBED_BACKEND
export HF_HUB_DISABLE_IMPLICIT_TOKEN=1 HF_HUB_DISABLE_TELEMETRY=1 LANGSMITH_TRACING=false
export UV_HTTP_TIMEOUT=240
export HOMEBREW_NO_AUTO_UPDATE=1
if [ -e local.env ] || [ -e .venvs ] || [ -e "$ROOT/docling" ];then
  echo 'Use a newly extracted folder so an existing installation stays intact.'; exit 2
fi
case "$(uname -s)-$(uname -m)" in
  Darwin-arm64)
    platform=mac
    dp=3.13.5
    if [ -n "${DOCLING_SETUP_PYTHON_OVERRIDE:-}" ];then dp="$DOCLING_SETUP_PYTHON_OVERRIDE"; fi
    export PG_BIN="$(brew --prefix postgresql@16)/bin"
    export PATH="$PG_BIN:$PATH"
    ;;
  Linux-x86_64)
    platform=linux
    dp=3.12
    export PG_BIN=/usr/lib/postgresql/16/bin
    export PATH="$PG_BIN:$PATH"
    unset UV_TORCH_BACKEND
    ;;
  *) echo "This rehearsal covers Apple Silicon and Ubuntu x86-64 only."; exit 2;;
esac
for command in uv clamscan tesseract shasum; do command -v "$command" >/dev/null || { echo "Missing $command"; exit 2; }; done
test -x "$PG_BIN/pg_ctl" || { echo 'Install PostgreSQL 16 locally first.'; exit 2; }
"$PG_BIN/pg_ctl" --version |grep -q ' 16\.'
if [ -x "$PG_BIN/pg_config" ]; then
 test -f "$("$PG_BIN/pg_config" --sharedir)/extension/vector.control" || { echo 'pgvector must be installed for this PostgreSQL 16 build.';exit 2; }
fi
export BC_LOCK="$ROOT/locks/$platform-stagebc.txt"
test -r "$BC_LOCK" && test -r "$ROOT/locks/$platform-docling.txt" || { echo 'This platform has no validated package lock.';exit 2; }
if [ "$platform" = linux ]; then
  uv venv -p 3.12 .venvs/stagebc
  uv pip install --python .venvs/stagebc/bin/python --index-url https://download.pytorch.org/whl/cpu --no-deps "$(grep '^torch==' "$BC_LOCK")"
fi
bash setup_local.sh
source local.env
uv pip install --python "$TOOLS_PY" -r "$ROOT/locks/$platform-tools.txt"
uv venv -p "$dp" "$ROOT/docling"
if [ "$platform" = linux ]; then
  uv pip install --python "$ROOT/docling/bin/python" --index-url https://download.pytorch.org/whl/cpu --no-deps "$(grep '^torch==' "$ROOT/locks/linux-docling.txt")" "$(grep '^torchvision==' "$ROOT/locks/linux-docling.txt")"
fi
uv pip install --python "$ROOT/docling/bin/python" -r "$ROOT/locks/$platform-docling.txt"
for p in "$TOOLS_PY" "$PY" "$ROOT/docling/bin/python";do uv pip check --python "$p";done
cd "$ROOT"
if [ -d "$ROOT/models" ] && [ -d "$ROOT/bge" ]; then
  echo "Checking pre-positioned model files."
else
export HF_HUB_OFFLINE=0 TRANSFORMERS_OFFLINE=0
"$PY" - <<'PY'
from huggingface_hub import snapshot_download
snapshot_download('BAAI/bge-small-en-v1.5',revision='5c38ec7c405ec4b44b94cc5a9bb96e735b38267a',local_dir='bge',allow_patterns=['*.json','*.txt','model.safetensors','1_Pooling/*'])
PY
"$ROOT/docling/bin/docling-tools" models download layout tableformer picture_classifier -o "$ROOT/models"
fi
shasum -a 256 -c locks/weights.sha256
echo "Setup finished. Use bash local-offline.sh read with the absolute path of your email."
