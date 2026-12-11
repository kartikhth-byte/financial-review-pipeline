#!/usr/bin/env bash
# One-time setup on the RunPod pod: Postgres 16 + pgvector, Python env for stages B/C. Data dir lives on the volume.
set -euo pipefail
RUN=${PIPELINE_RUN:-/workspace/pipeline_run}; V=${VENVS:-/workspace/bakeoff/venvs}
apt-get update -y >/dev/null
apt-get install -y postgresql-16 postgresql-16-pgvector >/dev/null 2>&1 || {
  echo "apt pgvector not available; adding the PostgreSQL (PGDG) apt repository"
  apt-get install -y curl ca-certificates >/dev/null
  install -d /usr/share/postgresql-common/pgdg
  curl -fsS -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc https://www.postgresql.org/media/keys/ACCC4CF8.asc
  echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt $(. /etc/os-release; echo $VERSION_CODENAME)-pgdg main" > /etc/apt/sources.list.d/pgdg.list
  apt-get update -y >/dev/null && apt-get install -y postgresql-16 postgresql-16-pgvector >/dev/null; }
# Python env for B/C: system site packages give us torch from the template (for the embedding model)
[[ -x $V/stagebc/bin/python ]] || uv venv --system-site-packages $V/stagebc
LOCK="$(dirname "$0")/../locks/stagebc.txt"
if [[ -s $LOCK ]]; then uv pip install --python $V/stagebc/bin/python -r "$LOCK" >/dev/null; echo "stagebc installed from pinned lock"
else uv pip install --python $V/stagebc/bin/python "psycopg[binary]" sentence-transformers anthropic >/dev/null; echo "WARNING: no locks/stagebc.txt; installed unpinned"; fi
$V/stagebc/bin/python -c "import psycopg, sentence_transformers, anthropic; print('python env ok')"
echo "setup done"
