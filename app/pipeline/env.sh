# Portable local defaults. Existing explicit environment settings take precedence.
_pipeline_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
if [[ $(id -u) -eq 0 && -d /workspace && -z "${PG_LOCAL:-}" ]]; then
  export PIPELINE_VOLUME=${PIPELINE_VOLUME:-/workspace}
fi
if [[ -n "${PIPELINE_VOLUME:-}" ]]; then
  : "${VENVS:=$PIPELINE_VOLUME/bakeoff/venvs}" "${PGDATA_ROOT:=$PIPELINE_VOLUME/pipeline_db}" "${HF_HOME:=$PIPELINE_VOLUME/.huggingface}"
fi
export VENVS=${VENVS:-$_pipeline_root/.venvs}
export TOOLS_PY=${TOOLS_PY:-$VENVS/tools/bin/python}
export PY=${PY:-$VENVS/stagebc/bin/python}
export PGDATA_ROOT=${PGDATA_ROOT:-$_pipeline_root/.pgdata}
if [[ $(id -u) -ne 0 || -n "${PG_LOCAL:-}" ]]; then
  export PIPELINE_DSN=${PIPELINE_DSN:-"host='$PGDATA_ROOT/sock' port=${PGPORT:-55432} user=postgres dbname=postgres"}
else
  export PIPELINE_DSN=${PIPELINE_DSN:-"host='${PG_SOCKET:-/tmp/pgsock}' port=${PGPORT:-5432} user=postgres dbname=postgres"}
fi
export EMBED_BACKEND=${EMBED_BACKEND:-st:BAAI/bge-small-en-v1.5} EMBED_DIM=${EMBED_DIM:-384} HF_HOME=${HF_HOME:-$_pipeline_root/.huggingface}
unset _pipeline_root
