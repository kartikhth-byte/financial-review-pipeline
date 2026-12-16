#!/usr/bin/env bash
# Start/stop/status of the pipeline's own Postgres cluster.
#  Pod mode (root, default on RunPod): data on the network volume, run as the postgres user, socket /tmp/pgsock:5432.
#  Local mode (any non-root user, or PG_LOCAL=1): data under $PGDATA_ROOT, run as you, socket $PGDATA_ROOT/sock, port ${PGPORT:-55432}.
#  Local mode needs Postgres 16 with pgvector; pg_ctl/initdb are taken from PG_BIN or the PATH. setup_local.sh writes the settings.
set -eu
source "$(dirname "$0")/env.sh"
if [[ ! ${PGPORT:-5432} =~ ^[1-9][0-9]{0,4}$ || ${PGPORT:-5432} -gt 65535 ]]; then echo "Invalid PostgreSQL port" >&2; exit 2; fi
# pg_ctl passes the options to a shell. Quote the socket as a single argument.
pg_options() {
  printf -- "-p %s -k %q -c listen_addresses=''" "$PORT" "$S"
}
if [[ $(id -u) -ne 0 || -n "${PG_LOCAL:-}" ]]; then
  R=${PGDATA_ROOT:?set PGDATA_ROOT (setup_local.sh writes it to local.env)}; D=$R/pgdata; S=$R/sock; PORT=${PGPORT:-55432}
  B=${PG_BIN:-$(dirname "$(command -v pg_ctl 2>/dev/null || echo /usr/lib/postgresql/16/bin/pg_ctl)")}
  mkdir -p "$R" "$S"
  case "$1" in
    start) [[ -f $D/PG_VERSION ]] || "$B/initdb" -D "$D" -A trust -U postgres >/dev/null
           "$B/pg_ctl" -D "$D" status >/dev/null 2>&1 && { echo "database already running"; exit 0; }
           "$B/pg_ctl" -D "$D" -l "$R/postgres.log" -o "$(pg_options)" -w start ;;
    stop)  "$B/pg_ctl" -D "$D" -m fast -w stop ;;
    status) "$B/pg_ctl" -D "$D" status ;;
    *) echo "usage: pg.sh start|stop|status" ;;
  esac
  exit $?
fi
# Root provisioning is an explicit separate mode. Pass paths as arguments.
set -eu
D="$PGDATA_ROOT/pgdata"
B=${PG_BIN:-$(dirname "$(command -v pg_ctl 2>/dev/null || echo /usr/lib/postgresql/16/bin/pg_ctl)")}
S=${PG_SOCKET:-/tmp/pgsock}
PORT=${PGPORT:-5432}
as_postgres() { runuser -u postgres -- "$@"; }
case "$1" in
  start)
    for dir in "$PGDATA_ROOT" "$S"; do
      if [[ ! -e $dir ]]; then
        mkdir -p "$dir"
        chown postgres:postgres "$dir"
      fi
      as_postgres test -w "$dir" || { echo "Postgres needs a writable data root and socket directory" >&2; exit 1; }
    done
    as_postgres mkdir -p "$D"
    as_postgres chmod 700 "$D"
    [[ -f "$D/PG_VERSION" ]] || as_postgres "$B/initdb" -D "$D" -A trust -U postgres >/dev/null
    as_postgres "$B/pg_ctl" -D "$D" status >/dev/null 2>&1 && { echo "database already running"; exit 0; }
    as_postgres "$B/pg_ctl" -D "$D" -l "$PGDATA_ROOT/postgres.log" -o "$(pg_options)" -w start ;;
  stop) as_postgres "$B/pg_ctl" -D "$D" -m fast -w stop ;;
  status) as_postgres "$B/pg_ctl" -D "$D" status ;;
  *) echo "usage: pg.sh start|stop|status"; exit 2 ;;
esac
