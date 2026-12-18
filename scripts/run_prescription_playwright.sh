#!/usr/bin/env bash
set -euo pipefail

frontend_dir="$(cd "$(dirname "$0")/../frontend" && pwd -P)"
prescription_data_dir="$(mktemp -d "/private/tmp/documind-prescriptions-playwright.XXXXXX")"
chmod 700 "$prescription_data_dir"
trap 'rm -rf -- "$prescription_data_dir"' EXIT
export DOCUMIND_PRESCRIPTION_DATA_DIR="$prescription_data_dir"

cd "$frontend_dir"
npx playwright test -c playwright.prescriptions.config.ts "$@"
