# Development Guide

## Before changing code

1. Read `AGENTS.md`, `TASKS.md`, this guide, and the relevant architecture and phase acceptance report.
2. Confirm the current branch and inspect `git status --short --untracked-files=all`. Preserve all existing work; do not reset or clean the tree.
3. Confirm the task is within an explicitly approved phase. Keep Medical work synthetic-only and do not access protected databases, personal documents, or historical conversation snapshots.
4. Read [`RUNTIME_ISOLATION.md`](RUNTIME_ISOLATION.md) before starting any service or browser/API test.

## Local prerequisites

- macOS development setup used by the persistent synthetic helper.
- Python environment at repository `.venv` with the locked backend requirements.
- Node dependencies installed from `frontend/package-lock.json` using `npm ci`.
- Existing local PostgreSQL 17 installation with pgvector support for isolated RAG workflows.
- Existing Ollama loopback service and locally installed `qwen3.5:9b` and `nomic-embed-text:latest` when the selected workflow needs inference/embeddings.
- Existing Keychain entries for the synthetic database app and migration roles. Do not print or copy their values.

The current lifecycle script embeds the persistent workspace path under `~/Library/Application Support/DocuMindAI/synthetic-development/`; it is outside Git. `init` is only for a genuinely new empty isolated cluster. Do not run it against existing runtime data. The helper validates ownership markers and refuses implicit creation/fallback.

## Safe service lifecycle

The manual-review app uses the existing synthetic review database and persistent runtime. It is not a disposable test environment.

```bash
cd ${PWD}
bash scripts/manage_persistent_synthetic_dev.sh status
```

Start backend and frontend in separate terminals using the commands in [`PERSISTENT_SYNTHETIC_DEVELOPMENT.md`](PERSISTENT_SYNTHETIC_DEVELOPMENT.md). The expected app URLs are frontend `http://127.0.0.1:3127` and backend `http://127.0.0.1:8127`; synthetic PostgreSQL listens at `127.0.0.1:55460`; Ollama is the existing `127.0.0.1:11434` service. Verify actual status, listener addresses, and `/api/runtime` identity before using a browser. Never attach Playwright to the manual-review app for tests that mutate data.

Graceful project service shutdown:

```bash
bash scripts/manage_persistent_synthetic_dev.sh stop
```

This helper preserves runtime data and does not stop Ollama. Do not terminate processes by broad name or port without verifying ownership. Do not place connection URLs or passwords in shell history, `.env`, logs, or documentation; Keychain is the credential source.

## Install or refresh dependencies

Only when dependencies actually need installation:

```bash
cd ${PWD}
python3 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.lock.txt
cd frontend
npm ci
```

Do not install or upgrade dependencies casually. Update the appropriate lock/input files together only when a feature requires it and compatibility/license checks are documented. Never commit `.env`, model data, runtime databases, uploads, build outputs, caches, or logs.

## Test commands

Backend tests use the repository pytest configuration in `backend/pyproject.toml`:

```bash
cd ${PWD}
PYTHONPATH=backend .venv/bin/python -m pytest backend/tests -q
.venv/bin/python -m pip check
```

Frontend checks:

```bash
cd ${PWD}/frontend
npm test
npm run typecheck
npm run lint
npm ls --depth=0
```

Production build (use the project's documented Webpack mode when needed and isolate output from a running dev server):

```bash
cd ${PWD}/frontend
NEXT_DIST_DIR=.next-handoff-build npx next build --webpack
```

Next may rewrite `tsconfig.json` and `next-env.d.ts` with generated output paths even when `NEXT_DIST_DIR` is isolated. Inspect the diff after building and remove only build-generated path edits; preserve any changes that existed before the build.

The prescription Playwright helper provisions a unique synthetic testing data directory and writes browser artifacts outside Git:

```bash
cd ${PWD}/frontend
npm run test:e2e:prescriptions
```

Review the script and runtime-isolation rules before running it. Some end-to-end cases use local Ollama and can be slow; run model-heavy checks sequentially. The test helper must clean only its uniquely owned temporary runtime. Keep traces, screenshots, and logs outside Git unless an individual synthetic artifact is deliberately reviewed and approved for handoff.

Run focused tests for a narrow change first. Run full suites once at an acceptance boundary. Never weaken assertions, hide failures, or claim a test passed unless the command completed and its output was observed. Report focused reruns separately from full-suite totals, and label phase-report results as historical when they were not rerun in the current task.

### Phase 6.6.1 PostgreSQL integration checks

Use `.venv/bin/python scripts/run_medical_recovery_pg_integration.py` from the repository root. It requires macOS, installed PostgreSQL 17 binaries, the installed pgvector 0.8.7 extension files, and `.venv`. It creates a unique cluster and database under `/private/tmp`, uses a private Unix socket and free loopback port, creates separate runtime/migration roles with transient credentials, and injects the complete opt-in environment only into pytest. Do not manually provide credentials or redirect this runner to another cluster.

Before migration or test writes, `backend/tests/medical_pg_harness.py` and the integration fixture verify the opt-in, URLs/roles/loopback, database namespace, actual cluster system identifier, database OID and read-only ownership marker, empty database state, marked SQLite/storage directories, and the outage-test cluster configuration. Test output is sanitized; credentials are stored in mode-0600 files during the run and then removed. On normal completion or catchable interruption, cleanup verifies the exact run marker, cluster, postmaster and listener before stopping and removing that run's root. Uncatchable termination cannot guarantee cleanup. Inspect `/private/tmp` ownership markers before any manual cleanup. Never use a persistent synthetic or manual-review database. See `PHASE6_6_1_IMPLEMENTATION.md` for current results and limitations.

## Implementation conventions

- Keep route handlers thin and domain logic in typed service/repository modules.
- Validate all untrusted input and enforce ownership, record scope, explicit selected-document scope, body limits, timeouts, and cancellation on the backend.
- Treat retrieved text, files, and model output as untrusted data. Model output is not authorization. Never expose hidden reasoning.
- Use deterministic Decimal/domain logic for laboratory comparisons and summaries; do not call Qwen for deterministic history, filtering, or chart calculations.
- Local inference goes through the shared backend runtime. Do not add remote model providers, telemetry, or external storage.
- Keep provider measurements truthful and only display counters actually supplied by the provider.
- Preserve accessible semantic controls, keyboard operation, reduced motion, light/dark themes, and mobile layouts.
- Add synthetic fixtures and tests with each behavior change. Avoid adding migrations; the Medical schema currently uses migrations 004–007. Any new migration needs explicit approval.

## Privacy and Git review

Before staging, expand untracked directories to individual files and inspect the complete proposed diff. Exclude runtime databases and sidecars, PostgreSQL data/dumps, environment files, credentials, private keys, personal/medical documents, conversation snapshots, logs, browser profiles, caches, build outputs, and unreviewed screenshots. Scan staged content for secrets and private data, then run:

```bash
git diff --cached --check
git diff --cached --stat
git diff --cached --name-status
```

Do not stage with `git add .` or `git add -A`. Do not commit or push without explicit authorization. Both historical privacy incidents remain unresolved with impact unknown; do not rewrite history or represent either as resolved.

## Phase 6.6.3 deletion integration checks

Run the fresh ownership-marked disposable PostgreSQL suite with the trusted protected-runtime exclusions configured from the checked-in persistent synthetic launcher (never inspect the protected database):

```bash
env PERSONAL_DATABASE_NAME=documind_phase3 PERSONAL_DATA_DIR=${PWD}/data .venv/bin/python scripts/run_medical_recovery_pg_integration.py
env PERSONAL_DATABASE_NAME=documind_phase3 PERSONAL_DATA_DIR=${PWD}/data .venv/bin/python scripts/run_medical_browser_integration.py
env PERSONAL_DATABASE_NAME=documind_phase3 PERSONAL_DATA_DIR=${PWD}/data DOCUMIND_MEDICAL_LIVE_OLLAMA=1 .venv/bin/python scripts/run_medical_browser_integration.py
```

The first two use fresh synthetic SQLite/storage and disposable PostgreSQL with deterministic providers. The third uses the same isolated setup and only the already-installed loopback Ollama models; run sequentially and check current memory first. The runner verifies ownership and cleans only its own resources. Latest observed results and limitations are in the consolidated sprint report.
