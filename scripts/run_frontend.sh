#!/usr/bin/env bash
set -euo pipefail

runtime="${1:-}"
if [[ "$runtime" != "personal" && "$runtime" != "development" && "$runtime" != "testing" ]]; then
  echo "Usage: bash scripts/run_frontend.sh personal|development|testing [Next.js args...]" >&2
  exit 2
fi
shift

if [[ -z "${NEXT_PUBLIC_API_BASE_URL:-}" || -z "${NEXT_PUBLIC_RUNTIME_ENV:-}" ]]; then
  echo "Set NEXT_PUBLIC_API_BASE_URL and NEXT_PUBLIC_RUNTIME_ENV explicitly." >&2
  exit 2
fi
if [[ "$NEXT_PUBLIC_RUNTIME_ENV" != "$runtime" ]]; then
  echo "Frontend runtime does not match the selected runtime." >&2
  exit 2
fi
if [[ ! "$NEXT_PUBLIC_API_BASE_URL" =~ ^http://(127\.0\.0\.1|localhost)(:[0-9]+)?$ ]]; then
  echo "API URL must use local HTTP on 127.0.0.1 or localhost." >&2
  exit 2
fi

export NEXT_PUBLIC_API_BASE_URL NEXT_PUBLIC_RUNTIME_ENV
cd "$(dirname "$0")/../frontend"
exec npm run dev -- "$@"
