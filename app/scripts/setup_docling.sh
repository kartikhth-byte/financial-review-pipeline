#!/usr/bin/env bash
# Sets up the table-structure reader (stage t0_layout): Docling in its own environment, CPU only.
# Downloads three models once (layout, TableFormer, chart classifier); runs offline afterwards.
# Usage: bash scripts/setup_docling.sh [env folder] [models folder]
set -euo pipefail
ENV_DIR="${1:-$HOME/Tools/docling_env}"
MODELS_DIR="${2:-$HOME/Tools/docling_models}"
PYTHON="${DOCLING_SETUP_PYTHON:-python3}"
DOCLING_VERSION="2.159.0"

"$PYTHON" -m venv "$ENV_DIR"
"$ENV_DIR/bin/pip" install --quiet --upgrade pip
if [ "$(uname -s)" = "Linux" ]; then
  "$ENV_DIR/bin/pip" install --quiet torch torchvision --index-url https://download.pytorch.org/whl/cpu
fi
"$ENV_DIR/bin/pip" install --quiet "docling==$DOCLING_VERSION"
HF_HUB_OFFLINE=0 "$ENV_DIR/bin/docling-tools" models download layout tableformer picture_classifier -o "$MODELS_DIR"
"$ENV_DIR/bin/pip" freeze > "$ENV_DIR/docling_requirements.lock"

echo "Docling $DOCLING_VERSION ready. Before run.sh, set:"
echo "  export DOCLING_PY=$ENV_DIR/bin/python"
echo "  export DOCLING_MODELS=$MODELS_DIR"
du -sh "$ENV_DIR" "$MODELS_DIR"
