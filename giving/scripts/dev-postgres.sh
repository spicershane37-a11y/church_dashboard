#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Start or stop a throwaway PostgreSQL 16 cluster for development and tests.
#
#   scripts/dev-postgres.sh start   # prints the GIVING_TEST_DATABASE_URL to export
#   scripts/dev-postgres.sh stop
#   scripts/dev-postgres.sh status
#
# The cluster lives in a temporary directory, listens only on 127.0.0.1 on a free port, uses
# "trust" authentication (it is reachable only from this machine and holds only fake data),
# and is deleted by "stop". PostgreSQL refuses to run as root, so when this script runs as
# root it runs the server as an unprivileged user (GIVING_PG_USER, default "postgres").
#
# You do not need this script to run the tests: when GIVING_TEST_DATABASE_URL is not set the
# test suite starts and removes its own cluster the same way. Use it when you want one
# cluster to survive across many test runs (faster), or to poke at the schema with psql.
set -euo pipefail

STATE_FILE="${GIVING_PG_STATE_FILE:-${TMPDIR:-/tmp}/giving-dev-postgres.state}"
PG_BIN="${GIVING_PG_BIN:-}"
if [[ -z "$PG_BIN" ]]; then
  if command -v pg_config >/dev/null 2>&1 && [[ -x "$(pg_config --bindir)/initdb" ]]; then
    PG_BIN="$(pg_config --bindir)"
  else
    PG_BIN="/usr/lib/postgresql/16/bin"
  fi
fi
RUN_AS="${GIVING_PG_USER:-postgres}"

as_server_user() {
  if [[ "$(id -u)" == "0" ]]; then
    runuser -u "$RUN_AS" -- "$@"
  else
    "$@"
  fi
}

free_port() {
  python3 - <<'PY'
import socket
s = socket.socket()
s.bind(("127.0.0.1", 0))
print(s.getsockname()[1])
s.close()
PY
}

cmd_start() {
  if [[ -f "$STATE_FILE" ]]; then
    echo "A cluster is already recorded in $STATE_FILE; run '$0 stop' first." >&2
    exit 1
  fi
  local version
  version="$("$PG_BIN/postgres" --version | sed -E 's/.* ([0-9]+)(\.[0-9]+)?.*/\1/')"
  if [[ "$version" -lt 16 ]]; then
    echo "PostgreSQL 16 or later is required; found $version in $PG_BIN." >&2
    exit 1
  fi
  local dir port
  dir="$(mktemp -d "${TMPDIR:-/tmp}/giving-pg.XXXXXX")"
  chmod 700 "$dir"
  if [[ "$(id -u)" == "0" ]]; then
    chown "$RUN_AS" "$dir"
  fi
  port="$(free_port)"
  as_server_user "$PG_BIN/initdb" -D "$dir/data" -U postgres --auth=trust -E UTF8 --no-locale >/dev/null
  as_server_user "$PG_BIN/pg_ctl" -D "$dir/data" -l "$dir/server.log" -w -o \
    "-p $port -k $dir -c listen_addresses=127.0.0.1 -c fsync=off -c full_page_writes=off" start >/dev/null
  printf 'DIR=%s\nPORT=%s\n' "$dir" "$port" >"$STATE_FILE"
  echo "export GIVING_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:$port/postgres"
}

cmd_stop() {
  if [[ ! -f "$STATE_FILE" ]]; then
    echo "No cluster recorded in $STATE_FILE." >&2
    exit 0
  fi
  # shellcheck disable=SC1090
  source "$STATE_FILE"
  as_server_user "$PG_BIN/pg_ctl" -D "$DIR/data" -m fast -w stop >/dev/null || true
  rm -rf "$DIR"
  rm -f "$STATE_FILE"
  echo "Stopped and removed $DIR."
}

cmd_status() {
  if [[ ! -f "$STATE_FILE" ]]; then
    echo "No cluster recorded."
    exit 0
  fi
  # shellcheck disable=SC1090
  source "$STATE_FILE"
  as_server_user "$PG_BIN/pg_ctl" -D "$DIR/data" status || true
  echo "GIVING_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:$PORT/postgres"
}

case "${1:-}" in
  start) cmd_start ;;
  stop) cmd_stop ;;
  status) cmd_status ;;
  *)
    echo "usage: $0 start|stop|status" >&2
    exit 2
    ;;
esac
