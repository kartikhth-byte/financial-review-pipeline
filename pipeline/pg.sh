#!/usr/bin/env bash
# Start/stop/status of the pipeline's own Postgres cluster.
#  Pod mode (root, default on RunPod): data on the network volume, run as the postgres user, socket /tmp/pgsock:5432.
#  Local mode (any non-root user, or PG_LOCAL=1): data under $PGDATA_ROOT, run as you, socket $PGDATA_ROOT/sock, port ${PGPORT:-55432}.
#  Local mode needs Postgres 16 with pgvector; pg_ctl/initdb are taken from PG_BIN or the PATH. setup_local.sh writes the settings.
if [[ $(id -u) -ne 0 || -n "${PG_LOCAL:-}" ]]; then
  R=${PGDATA_ROOT:?set PGDATA_ROOT (setup_local.sh writes it to local.env)}; D=$R/pgdata; S=$R/sock; PORT=${PGPORT:-55432}
  B=${PG_BIN:-$(dirname "$(command -v pg_ctl 2>/dev/null || echo /usr/lib/postgresql/16/bin/pg_ctl)")}
  mkdir -p "$R" "$S"
  case "$1" in
    start) [[ -f $D/PG_VERSION ]] || "$B/initdb" -D "$D" -A trust -U postgres >/dev/null
           "$B/pg_ctl" -D "$D" status >/dev/null 2>&1 && { echo "database already running"; exit 0; }
           "$B/pg_ctl" -D "$D" -l "$R/postgres.log" -o "-p $PORT -k $S -c listen_addresses=''" -w start ;;
    stop)  "$B/pg_ctl" -D "$D" -m fast -w stop ;;
    status) "$B/pg_ctl" -D "$D" status ;;
    *) echo "usage: pg.sh start|stop|status" ;;
  esac
  exit $?
fi
D=${PGDATA_ROOT:-/workspace/pipeline_db}/pgdata; LOGS=${PGDATA_ROOT:-/workspace/pipeline_db}; B=/usr/lib/postgresql/16/bin
# Network volumes can refuse chown on root-made folders: make the parent usable, then let postgres create its own data folder.
mkdir -p $LOGS /tmp/pgsock; chown postgres:postgres /tmp/pgsock
chown postgres:postgres $LOGS 2>/dev/null || chmod 1777 $LOGS
su postgres -c "mkdir -p $D && chmod 700 $D"
case "$1" in
  start) su postgres -c "test -f $D/PG_VERSION" || su postgres -c "$B/initdb -D $D -A trust -U postgres >/dev/null"
         su postgres -c "$B/pg_ctl -D $D status" >/dev/null 2>&1 && { echo "database already running"; exit 0; }
         su postgres -c "$B/pg_ctl -D $D -l $LOGS/postgres.log -o '-p 5432 -k /tmp/pgsock' -w start" ;;
  stop)  su postgres -c "$B/pg_ctl -D $D -m fast -w stop" ;;
  status) su postgres -c "$B/pg_ctl -D $D status" ;;
  *) echo "usage: pg.sh start|stop|status" ;;
esac
