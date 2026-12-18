#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd "$(dirname "$0")/.." && pwd -P)"
root="${HOME}/Library/Application Support/DocuMindAIPortfolio/synthetic-development"
parent="${HOME}/Library/Application Support/DocuMindAIPortfolio"
pgdata="$root/postgres"
socket_dir="$root/pgsocket"
log_dir="$root/logs"
process_dir="$root/process"
runtime_review="$root/runtime/manual-review"
runtime_verify="$root/runtime/verification"
db_review="documind_dev_portfolio_manual_review"
db_verify="documind_dev_portfolio_verification"
service="com.documind.ai.portfolio.synthetic-development.database"
pg_ctl="${DOCUMIND_PG_BIN:-/opt/homebrew/opt/postgresql@17/bin}/pg_ctl"
initdb="${DOCUMIND_PG_BIN:-/opt/homebrew/opt/postgresql@17/bin}/initdb"
psql="${DOCUMIND_PG_BIN:-/opt/homebrew/opt/postgresql@17/bin}/psql"
keychain="$project_root/scripts/keychain_db_credential.py"

die() { echo "Synthetic development environment: $*" >&2; exit 2; }

check_root() {
  [[ -d "$parent" && ! -L "$parent" ]] || die "persistent parent missing or symlinked"
  [[ -d "$root" && ! -L "$root" ]] || die "persistent root missing or symlinked; refusing fallback"
  [[ "$(cd "$root" && pwd -P)" == "$root" ]] || die "persistent root is not canonical"
  [[ "$root" != "$project_root"* && "$root" != "$project_root/data"* ]] || die "runtime must stay outside the repository"
  for path in "$parent" "$root" "$root/runtime" "$root/postgres" "$root/logs" "$root/process"; do
    [[ -d "$path" && ! -L "$path" ]] || die "required directory missing or symlinked: $path"
    [[ "$(stat -f '%Su' "$path")" == "$(id -un)" ]] || die "directory owner mismatch: $path"
    [[ "$(stat -f '%Lp' "$path")" == 700 ]] || die "directory permissions must be 700: $path"
  done
  for path in "$runtime_review" "$runtime_verify" "$socket_dir"; do
    if [[ -e "$path" ]]; then
      [[ -d "$path" && ! -L "$path" && "$(stat -f '%Su' "$path")" == "$(id -un)" && "$(stat -f '%Lp' "$path")" == 700 ]] || die "runtime/socket path owner or permissions mismatch: $path"
    fi
  done
}

port_free() {
  local port="$1"
  if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
    die "port $port is already occupied; refusing to reuse another service"
  fi
}

read_credentials() {
  app_password="$("$project_root/.venv/bin/python" "$keychain" read app)" || die "Keychain app credential unavailable"
  migrator_password="$("$project_root/.venv/bin/python" "$keychain" read migrator)" || die "Keychain migration credential unavailable"
  [[ "$app_password" =~ ^[0-9a-f]{64}$ && "$migrator_password" =~ ^[0-9a-f]{64}$ ]] || die "Keychain credential format is invalid"
  export DATABASE_URL="postgresql://documind_app:${app_password}@127.0.0.1:55460/${selected_db}"
  export DATABASE_MIGRATION_URL="postgresql://documind_migrator:${migrator_password}@127.0.0.1:55460/${selected_db}"
}

require_pg_cluster() {
  [[ -f "$pgdata/PG_VERSION" && ! -L "$pgdata/PG_VERSION" ]] || die "PostgreSQL cluster marker missing; run init only for an empty new cluster"
  local status
  status="$("$pg_ctl" -D "$pgdata" status 2>&1)" || die "synthetic PostgreSQL is not running"
  [[ "$status" == *"$pgdata"* && "$status" == *'"-p" "55460"'* ]] || die "PostgreSQL identity/port mismatch"
  local listener pid
  pid="$(printf '%s' "$status" | sed -n 's/.*PID: \([0-9][0-9]*\)).*/\1/p')"
  listener="$(lsof -nP -iTCP:55460 -sTCP:LISTEN -t 2>/dev/null || true)"
  [[ -n "$listener" && "$listener" == "$pid" ]] || die "port 55460 listener does not match the isolated cluster PID"
}

validate_runtime() {
  local data_dir="$1"
  local db="$2"
  export APP_RUNTIME_ENV=development
  export APP_HOST=127.0.0.1
  export FRONTEND_ORIGINS=http://localhost:3127,http://127.0.0.1:3127
  export PERSONAL_DATA_DIR="$project_root/data"
  export PERSONAL_DATABASE_NAME=documind_phase3
  export RAG_ENABLED=true
  export DATA_DIR="$data_dir"
  unset DOCUMIND_CONFIG_FILE
  selected_db="$db"
  read_credentials
  PYTHONPATH="$project_root/backend" "$project_root/.venv/bin/python" - <<'PY'
from app.config import Settings
from app.runtime import validate_runtime_workspace

settings = Settings()
marker = validate_runtime_workspace(settings)
if marker is None or not marker.get("workspace_id"):
    raise SystemExit("runtime ownership marker is missing or invalid")
print("runtime marker validated")
PY
}

init_environment() {
  check_root
  unset DOCUMIND_CONFIG_FILE
  if [[ -f "$pgdata/PG_VERSION" && ! -L "$pgdata/PG_VERSION" ]]; then
    # Resume only the expected freshly initialized, not-yet-provisioned cluster.
    read_credentials_for_init
  else
    port_free 55460
    [[ -z "$(find "$pgdata" -mindepth 1 -maxdepth 1 -print -quit)" ]] || die "PostgreSQL destination is not empty; refusing overwrite"
    for role in app migrator; do
      if "$project_root/.venv/bin/python" "$keychain" read "$role" >/dev/null 2>&1; then
        die "Keychain entry already exists for $role; refusing to replace it"
      fi
    done
    app_password="$(/usr/bin/openssl rand -hex 32)"
    migrator_password="$(/usr/bin/openssl rand -hex 32)"
    printf '%s' "$app_password" | "$project_root/.venv/bin/python" "$keychain" store app >/dev/null || die "could not store application credential in Keychain"
    printf '%s' "$migrator_password" | "$project_root/.venv/bin/python" "$keychain" store migrator >/dev/null || die "could not store migration credential in Keychain"
    "$initdb" -D "$pgdata" -U postgres --encoding=UTF8 --no-locale --auth-local=trust --auth-host=scram-sha-256 >/dev/null
  fi
  chmod 700 "$root" "$root/runtime" "$pgdata" "$log_dir" "$process_dir"
  if [[ ! -e "$socket_dir" ]]; then mkdir -m 700 "$socket_dir"; fi
  [[ -d "$socket_dir" && ! -L "$socket_dir" ]] || die "PostgreSQL socket path is missing or symlinked"
  if "$pg_ctl" -D "$pgdata" status >/dev/null 2>&1; then
    require_pg_cluster
  else
    port_free 55460
    "$pg_ctl" -D "$pgdata" -o "-h 127.0.0.1 -k \"$socket_dir\" -p 55460" -l "$log_dir/postgres.log" start -w >/dev/null
  fi

  local role_count db_count
  role_count="$("$psql" -X -h "$socket_dir" -p 55460 -U postgres -d postgres -Atqc "SELECT count(*) FROM pg_roles WHERE rolname IN ('documind_app','documind_migrator')")"
  db_count="$("$psql" -X -h "$socket_dir" -p 55460 -U postgres -d postgres -Atqc "SELECT count(*) FROM pg_database WHERE datname IN ('$db_review','$db_verify')")"
  if [[ "$role_count" == 0 && "$db_count" == 0 ]]; then
    "$psql" -X -h "$socket_dir" -p 55460 -U postgres -d postgres -v ON_ERROR_STOP=1 <<SQL >/dev/null
CREATE ROLE documind_app LOGIN PASSWORD '$app_password';
CREATE ROLE documind_migrator LOGIN PASSWORD '$migrator_password';
CREATE DATABASE $db_review OWNER documind_migrator;
CREATE DATABASE $db_verify OWNER documind_migrator;
SQL
  elif [[ "$role_count" != 2 || "$db_count" != 2 ]]; then
    die "partial role/database set detected; refusing to overwrite"
  fi
  for db in "$db_review" "$db_verify"; do
    local extension_count
    extension_count="$("$psql" -X -h "$socket_dir" -p 55460 -U postgres -d "$db" -Atqc "SELECT count(*) FROM pg_extension WHERE extname='vector'")"
    if [[ "$extension_count" == 0 ]]; then
      "$psql" -X -h "$socket_dir" -p 55460 -U postgres -d "$db" -v ON_ERROR_STOP=1 -c 'CREATE EXTENSION vector' >/dev/null
    elif [[ "$extension_count" != 1 ]]; then
      die "unexpected pgvector extension state in $db"
    fi
    "$psql" -X -h "$socket_dir" -p 55460 -U postgres -d "$db" -v ON_ERROR_STOP=1 -c 'GRANT CONNECT ON DATABASE '"$db"' TO documind_app; GRANT USAGE ON SCHEMA public TO documind_app' >/dev/null
    PGPASSWORD="$app_password" "$psql" -X -h 127.0.0.1 -p 55460 -U documind_app -d "$db" -Atqc "SELECT current_user || ':' || current_database()" >/dev/null
    PGPASSWORD="$migrator_password" "$psql" -X -h 127.0.0.1 -p 55460 -U documind_migrator -d "$db" -Atqc "SELECT extversion FROM pg_extension WHERE extname='vector'" >/dev/null
  done
  unset app_password migrator_password PGPASSWORD

  for spec in "$runtime_review:$db_review" "$runtime_verify:$db_verify"; do
    data_dir="${spec%%:*}"
    selected_db="${spec##*:}"
    [[ -d "$data_dir" ]] || mkdir -m 700 "$data_dir"
    export APP_RUNTIME_ENV=development
    export APP_HOST=127.0.0.1
    export FRONTEND_ORIGINS=http://localhost:3127,http://127.0.0.1:3127
    export PERSONAL_DATA_DIR="$project_root/data"
    export PERSONAL_DATABASE_NAME=documind_phase3
    export RAG_ENABLED=true
    export DATA_DIR="$data_dir"
    read_credentials
    PYTHONPATH="$project_root/backend" "$project_root/.venv/bin/python" - <<'PY' >/dev/null
from app.config import Settings
from app.runtime import prepare_runtime_workspace, validate_runtime_workspace

settings = Settings()
marker = validate_runtime_workspace(settings)
marker = prepare_runtime_workspace(settings, marker)
if marker is None or not marker.get("workspace_id"):
    raise SystemExit("runtime ownership marker creation failed")
PY
  done
  echo "Persistent synthetic cluster initialized; credentials are stored in macOS Keychain."
}

read_credentials_for_init() {
  app_password="$("$project_root/.venv/bin/python" "$keychain" read app)" || die "Keychain app credential unavailable"
  migrator_password="$("$project_root/.venv/bin/python" "$keychain" read migrator)" || die "Keychain migration credential unavailable"
  [[ "$app_password" =~ ^[0-9a-f]{64}$ && "$migrator_password" =~ ^[0-9a-f]{64}$ ]] || die "Keychain credential format is invalid"
}

start_database() {
  check_root
  [[ -f "$pgdata/PG_VERSION" ]] || die "PostgreSQL cluster missing; refusing to initialize implicitly"
  if ! "$pg_ctl" -D "$pgdata" status >/dev/null 2>&1; then
    port_free 55460
    "$pg_ctl" -D "$pgdata" -o "-h 127.0.0.1 -k \"$socket_dir\" -p 55460" -l "$log_dir/postgres.log" start -w >/dev/null
  fi
  require_pg_cluster
}

check_ollama() {
  local listeners tags
  listeners="$(lsof -nP -iTCP:11434 -sTCP:LISTEN 2>/dev/null || true)"
  [[ -n "$listeners" ]] || die "Ollama must already be listening; refusing to start a second instance"
  printf '%s\n' "$listeners" | awk 'NR == 1 { next } $9 !~ /^(127\.0\.0\.1|localhost|\[::1\]|::1):11434$/ { bad=1 } END { if (NR < 2 || bad) exit 1 }' || die "Ollama listener is not loopback-only"
  tags="$(curl -fsS --max-time 5 http://127.0.0.1:11434/api/tags)" || die "Ollama API is unavailable"
  [[ "$tags" == *'qwen3.5:9b'* && "$tags" == *'nomic-embed-text:latest'* ]] || die "required Ollama models are unavailable"
}

run_backend() {
  local mode="$1" data_dir db pidfile
  case "$mode" in
    review) data_dir="$runtime_review"; db="$db_review" ;;
    verify) data_dir="$runtime_verify"; db="$db_verify" ;;
    *) die "usage: $0 {init|run-backend review|run-backend verify|run-frontend|stop|status}" ;;
  esac
  check_root
  start_database
  check_ollama
  port_free 8127
  [[ -f "$data_dir/.documind-runtime.json" ]] || die "runtime marker missing; refusing implicit workspace creation"
  # Medical ingestion is available only in the explicitly isolated synthetic review runtime.
  if [[ "$mode" == "review" ]]; then
    export MEDICAL_INGESTION_ENABLED=true
  fi
  validate_runtime "$data_dir" "$db" >/dev/null
  export APP_PORT=8127
  unset DOCUMIND_CONFIG_FILE
  pidfile="$process_dir/${mode}-backend.pid"
  printf '%s\n' "$$" >"$pidfile"
  chmod 600 "$pidfile"
  cd "$project_root"
  unset app_password migrator_password
  exec bash scripts/run_backend.sh development >>"$log_dir/${mode}-backend.log" 2>&1
}

run_frontend() {
  check_root
  port_free 3127
  python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["environment"]=="development" and d["isolated"] is True' < <(curl -fsS --max-time 3 http://127.0.0.1:8127/api/runtime) || die "isolated review backend is not ready"
  export NEXT_PUBLIC_API_BASE_URL=http://127.0.0.1:8127
  export NEXT_PUBLIC_RUNTIME_ENV=development
  printf '%s\n' "$$" >"$process_dir/review-frontend.pid"
  chmod 600 "$process_dir/review-frontend.pid"
  cd "$project_root"
  exec bash scripts/run_frontend.sh development --hostname 127.0.0.1 --port 3127 >>"$log_dir/review-frontend.log" 2>&1
}

stop_pid_if_owned() {
  local pidfile="$1" expected="$2" pid command attempt
  [[ -f "$pidfile" ]] || return 0
  pid="$(cat "$pidfile")"
  [[ "$pid" =~ ^[0-9]+$ ]] || die "invalid PID metadata; refusing termination"
  command="$(ps -ww -p "$pid" -o command= 2>/dev/null || true)"
  if [[ -z "$command" ]]; then rm -f "$pidfile"; return 0; fi
  [[ "$command" == *"$expected"* ]] || die "PID identity mismatch; refusing termination"
  kill -INT "$pid"
  for attempt in {1..15}; do
    kill -0 "$pid" 2>/dev/null || break
    sleep 1
  done
  kill -0 "$pid" 2>/dev/null && die "service did not stop gracefully; leaving it untouched"
  rm -f "$pidfile"
}

stop_frontend() {
  local pidfile="$process_dir/review-frontend.pid" pid command listener listener_command current parent attempt owned=false
  [[ -f "$pidfile" ]] || return 0
  pid="$(cat "$pidfile")"
  [[ "$pid" =~ ^[0-9]+$ ]] || die "invalid frontend PID metadata; refusing termination"
  command="$(ps -ww -p "$pid" -o command= 2>/dev/null || true)"
  if [[ -z "$command" ]]; then rm -f "$pidfile"; return 0; fi
  [[ "$command" == *"npm run dev"* || "$command" == *"next dev --hostname 127.0.0.1 --port 3127"* ]] || die "frontend PID identity mismatch; refusing termination"
  listener="$(lsof -nP -iTCP:3127 -sTCP:LISTEN -t 2>/dev/null || true)"
  if [[ -n "$listener" ]]; then
    listener_command="$(ps -ww -p "$listener" -o command= 2>/dev/null || true)"
    [[ "$listener_command" == *"next-server"* ]] || die "port 3127 listener is not the expected Next.js server"
    current="$listener"
    for attempt in {1..12}; do
      [[ "$current" == "$pid" ]] && { owned=true; break; }
      parent="$(ps -p "$current" -o ppid= 2>/dev/null | tr -d ' ' || true)"
      [[ "$parent" =~ ^[0-9]+$ && "$parent" != 1 ]] || break
      current="$parent"
    done
    [[ "$owned" == true ]] || die "Next.js listener is not a descendant of the recorded launcher"
    kill -INT "$listener"
  fi
  kill -0 "$pid" 2>/dev/null && kill -INT "$pid"
  for attempt in {1..20}; do
    if ! lsof -nP -iTCP:3127 -sTCP:LISTEN >/dev/null 2>&1 && ! kill -0 "$pid" 2>/dev/null; then break; fi
    sleep 1
  done
  lsof -nP -iTCP:3127 -sTCP:LISTEN >/dev/null 2>&1 && die "frontend listener did not stop gracefully"
  kill -0 "$pid" 2>/dev/null && die "frontend launcher did not stop gracefully"
  rm -f "$pidfile"
}

stop_environment() {
  check_root
  stop_frontend
  stop_pid_if_owned "$process_dir/review-backend.pid" "uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8127"
  stop_pid_if_owned "$process_dir/verify-backend.pid" "uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8127"
  for port in 3127 8127; do
    if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then die "port $port remains occupied; refusing broader process termination"; fi
  done
  if "$pg_ctl" -D "$pgdata" status >/dev/null 2>&1; then
    require_pg_cluster
    "$pg_ctl" -D "$pgdata" stop -m smart -w -t 60 >/dev/null || die "database did not stop smartly; inspect its isolated cluster"
  fi
  for port in 55460; do
    if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then die "port $port remains occupied"; fi
  done
  echo "Synthetic frontend, backend, and PostgreSQL stopped; runtime data preserved."
}

status_environment() {
  check_root
  for port in 3127 8127 55460 11434; do
    lsof -nP -iTCP:"$port" -sTCP:LISTEN || true
  done
}

action="${1:-}"
case "$action" in
  init) init_environment ;;
  run-backend) [[ $# == 2 ]] || die "usage: $0 run-backend {review|verify}"; run_backend "$2" ;;
  run-frontend) [[ $# == 1 ]] || die "usage: $0 run-frontend"; run_frontend ;;
  stop) stop_environment ;;
  status) status_environment ;;
  *) die "usage: $0 {init|run-backend review|run-backend verify|run-frontend|stop|status}" ;;
esac
