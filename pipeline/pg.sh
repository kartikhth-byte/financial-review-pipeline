#!/usr/bin/env bash
# Start/stop/status of the pipeline's own Postgres cluster (data on the network volume, so it survives restarts).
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
