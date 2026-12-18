#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd "$(dirname "$0")/.." && pwd -P)"
mode="${1:-}"
if [[ "$mode" != "personal" && "$mode" != "development" && "$mode" != "testing" ]]; then
  echo "Usage: bash scripts/run_backend.sh {personal|development|testing}" >&2
  exit 2
fi

export APP_RUNTIME_ENV="$mode"
export APP_HOST="127.0.0.1"
export APP_PORT="${APP_PORT:-8000}"

if [[ "$mode" == "personal" ]]; then
  : "${DATA_DIR:?Set DATA_DIR to the explicit personal document directory}"
  : "${PERSONAL_DATA_DIR:?Set PERSONAL_DATA_DIR to the protected personal document directory}"
  : "${RAG_ENABLED:?Set RAG_ENABLED explicitly to true or false}"
else
  if [[ -n "${DOCUMIND_CONFIG_FILE:-}" ]]; then
    echo "DOCUMIND_CONFIG_FILE is not allowed for development/testing; use isolated environment variables." >&2
    exit 2
  fi
  if [[ -z "${DATA_DIR:-}" ]]; then
    DATA_DIR="$(mktemp -d "/private/tmp/documind-${mode}.XXXXXX")"
    export DATA_DIR
  fi
  export PERSONAL_DATA_DIR="${PERSONAL_DATA_DIR:-$project_root/data}"
  : "${PERSONAL_DATABASE_NAME:?Set PERSONAL_DATABASE_NAME so non-personal runtimes can reject that database}"
  export RAG_ENABLED="${RAG_ENABLED:-false}"
fi

if [[ "$RAG_ENABLED" == "true" ]]; then
  : "${DATABASE_URL:?RAG requires an environment-specific DATABASE_URL}"
  : "${DATABASE_MIGRATION_URL:?RAG requires an environment-specific DATABASE_MIGRATION_URL}"
elif [[ "$RAG_ENABLED" == "false" ]]; then
  unset DATABASE_URL DATABASE_MIGRATION_URL
else
  echo "RAG_ENABLED must be true or false." >&2
  exit 2
fi

export DATA_DIR PERSONAL_DATA_DIR RAG_ENABLED
cd "$project_root"
exec .venv/bin/python -m uvicorn app.main:app --app-dir backend --host "$APP_HOST" --port "$APP_PORT"
