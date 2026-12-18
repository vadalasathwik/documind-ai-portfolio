#!/usr/bin/env bash
set -euo pipefail

data_dir="${DOCUMIND_TEST_PG_DATA_DIR:-}"
database_name="${DOCUMIND_TEST_DATABASE_NAME:-}"
port="${DOCUMIND_TEST_PG_PORT:-55439}"

if [[ -z "$data_dir" || "$data_dir" != /private/tmp/* ]]; then
  echo "Set DOCUMIND_TEST_PG_DATA_DIR to a new absolute directory under /private/tmp." >&2
  exit 2
fi
if [[ -e "$data_dir" || -L "$data_dir" ]]; then
  echo "Refusing to initialize an existing or symbolic-link PostgreSQL directory." >&2
  exit 2
fi
if [[ ! "$database_name" =~ ^documind_test_[a-z0-9_]+$ ]]; then
  echo "DOCUMIND_TEST_DATABASE_NAME must be documind_test_<name>." >&2
  exit 2
fi
if [[ ! "$port" =~ ^[0-9]+$ ]] || (( port < 1024 || port > 65535 )); then
  echo "DOCUMIND_TEST_PG_PORT must be an unprivileged TCP port." >&2
  exit 2
fi

mkdir -m 700 "$data_dir"
initdb -D "$data_dir" -U postgres --encoding=UTF8 --no-locale --auth-local=trust --auth-host=scram-sha-256 >/dev/null
mkdir -m 700 "$data_dir/socket"
pg_ctl -D "$data_dir" -o "-h 127.0.0.1 -k $data_dir/socket -p $port" -l "$data_dir/server.log" start >/dev/null

psql -h "$data_dir/socket" -p "$port" -U postgres -d postgres -v ON_ERROR_STOP=1 \
  -v database_name="$database_name" <<'SQL' >/dev/null
CREATE ROLE documind_app LOGIN PASSWORD 'synthetic-only';
CREATE ROLE documind_migrator LOGIN SUPERUSER PASSWORD 'synthetic-only';
CREATE DATABASE :"database_name" OWNER documind_migrator;
GRANT CONNECT ON DATABASE :"database_name" TO documind_app;
SQL

echo "Synthetic PostgreSQL started: db=$database_name port=$port"
echo "Cluster path: $data_dir"
echo "Stop with: pg_ctl -D '$data_dir' stop -m fast"
