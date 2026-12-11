# Environment shared by run.sh, ask.sh and the demos. Paths match the RunPod volume used so far; override if needed.
export VENVS=${VENVS:-/workspace/bakeoff/venvs}
export TOOLS_PY=${TOOLS_PY:-$VENVS/tools/bin/python}      # stage A (intake, render, Claude readers)
export PY=${PY:-$VENVS/stagebc/bin/python}                # stages B and C
export PGDATA_ROOT=${PGDATA_ROOT:-/workspace/pipeline_db}   # one database for all runs (so repeat delivery can be shown)
export PIPELINE_DSN=${PIPELINE_DSN:-"host=/tmp/pgsock port=5432 user=postgres dbname=postgres"}
export EMBED_BACKEND=${EMBED_BACKEND:-st:BAAI/bge-small-en-v1.5} EMBED_DIM=384 HF_HOME=${HF_HOME:-/workspace/.huggingface}
