# Runtime Isolation

DocuMind requires one explicit runtime per backend process: `personal`, `development`, or `testing`. Configuration is validated before storage directories, SQLite, PostgreSQL migrations, cleanup, recovery, or background workers can be started.

## Required configuration

- `APP_RUNTIME_ENV`: required by the backend launcher.
- `DATA_DIR`: explicit absolute canonical storage root; personal mode has no default fallback.
- `PERSONAL_DATA_DIR`: protected root required in development/testing. Those modes reject overlap with it.
- `PERSONAL_DATABASE_NAME`: the protected database identity required in non-personal modes.
- `RAG_ENABLED`: explicit true/false. When enabled, runtime and migration URLs must identify the same environment-specific database (`documind_dev_*` or `documind_test_*`). When disabled, database URLs are rejected.
- `DOCUMIND_CONFIG_FILE`: optional for personal mode only; it must be explicitly named and absolute. Development/testing refuse it.

Development and testing paths reject symlink components. Non-empty synthetic roots must already carry a valid `.documind-runtime.json` ownership marker. Cleanup checks the marker and can target only that runtime's `tmp` directory. Database identity uses a read-only preflight before any migration or recovery operation.

## Medical retrieval and startup recovery

Medical document Ask AI is enabled only in the explicit isolated synthetic review/testing runtime. SQLite is authoritative for documents and extracted evidence; PostgreSQL/pgvector is a derived projection. Before retrieval, readiness checks validate both sides, including source checksum, non-empty and matching chunk counts, current index model version, and complete current-version embeddings. A missing, stale, incomplete, or unavailable projection is not advertised as ready. Startup recovery uses migration 008's SQLite round-robin owner/document cursors and reads PostgreSQL state in owner-scoped batches of at most 100 candidate documents per run. Recovery does not mark projection state successful when PostgreSQL validation fails. The current architecture assumes one backend process per runtime database; no distributed lock or multi-process coordination is implemented.

## Start isolated development

```bash
APP_PORT=8003 \
DATA_DIR=<isolated temporary path> \
PERSONAL_DATA_DIR="$PWD/data" \
PERSONAL_DATABASE_NAME=documind_phase3 \
RAG_ENABLED=false \
bash scripts/run_backend.sh development
```

The frontend requires a local API URL and matching expected environment:

```bash
NEXT_PUBLIC_API_BASE_URL=http://127.0.0.1:8003 \
NEXT_PUBLIC_RUNTIME_ENV=development \
bash scripts/run_frontend.sh development --port 3003
```

The browser verifies `/api/runtime` before making chat/document requests. Non-personal runtimes must report `isolated: true`. The endpoint contains only environment, isolation, RAG-enabled state, and an opaque workspace ID; it does not expose paths or database credentials.

## Persistent synthetic manual review

For the persistent Phase 5 development review environment, use the dedicated owner-only directory outside the repository and the fail-closed lifecycle helper documented in [`PERSISTENT_SYNTHETIC_DEVELOPMENT.md`](PERSISTENT_SYNTHETIC_DEVELOPMENT.md). It stores the runtime and PostgreSQL cluster under `~/Library/Application Support/DocuMindAI/synthetic-development/`, retrieves separate DB role credentials from macOS Keychain, and binds services to loopback. Do not use the temporary testing `DATA_DIR` flow for this manual-review environment.

## Automated testing

`npm run test:e2e` requires explicit `DOCUMIND_TEST_DATABASE_URL`, `DOCUMIND_TEST_MIGRATION_URL`, and `PERSONAL_DATABASE_NAME`. It generates a fresh temporary `DATA_DIR`, starts backend and frontend on dedicated ports with `reuseExistingServer: false`, and each browser test checks that `/api/runtime` reports `testing`, `isolated: true`, and RAG enabled. Optional `DOCUMIND_TEST_API_URL` and `PLAYWRIGHT_BASE_URL` select alternate loopback test ports without reusing a server.

Run the frontend directly only with explicit matching runtime values:

```bash
NEXT_PUBLIC_API_BASE_URL=http://127.0.0.1:8000 \
NEXT_PUBLIC_RUNTIME_ENV=testing \
bash scripts/run_frontend.sh testing --port 3002
```

Do not automate against personal runtime resources. Use invented documents and a separate synthetic PostgreSQL database. Never put private prompts, documents, identifiers, database URLs, or ownership marker contents in tests or reports.

For the Phase 6.6.1 live PostgreSQL suite, run only the disposable harness described in [`DEVELOPMENT_GUIDE.md`](DEVELOPMENT_GUIDE.md#phase-661-postgresql-integration-checks). The runner creates a fresh ownership-marked loopback cluster, database, SQLite runtime, and file-storage directory under `/private/tmp`; it verifies the actual cluster/database identity and freshness before any migration or test writes. Never point the tests at the persistent manual-review or another existing database. Cleanup is restricted to the exact run-owned cluster/root and is verified by marker, cluster identifier, postmaster PID, and listener identity.

The Phase 6.6.2-D2-A browser runner uses the same disposable PostgreSQL provisioning and ownership-checked cleanup, plus a fresh synthetic SQLite/storage runtime and an isolated Next.js output directory. Its browser-only FastAPI app injects deterministic generation and embedding providers; it does not contact Ollama or alter production provider configuration. The runner requires trusted `PERSONAL_DATABASE_NAME` and canonical `PERSONAL_DATA_DIR` identity values before creating temporary resources. **Historical D2-A result:** a supported partial PostgreSQL projection response without `progress` triggered an HTTP 500 in the Medical workspace summary, so browser acceptance was blocked at that milestone. D2-A-R corrected the response contract and accepted the deterministic browser workflow: the disposable PostgreSQL suite passed 10 tests, and four deterministic Playwright tests passed, covering all six acceptance scenarios. D2-B subsequently passed a scoped live Ollama synthetic workflow. These results do not establish persistent manual-runtime or real-data acceptance. Do not bypass readiness or reuse personal/persistent resources.

## Final deletion and Medical integration runners

`run_medical_recovery_pg_integration.py` and `run_medical_browser_integration.py` require explicit trusted `PERSONAL_DATABASE_NAME` and canonical `PERSONAL_DATA_DIR` exclusion values before creating fresh marker-owned synthetic runtimes. PostgreSQL integration and deterministic browser tests use disposable cluster/database roles, forced RLS, isolated SQLite/storage, and verified cleanup. Set `DOCUMIND_MEDICAL_LIVE_OLLAMA=1` only for the representative live test; it uses the installed models through the existing loopback-only Ollama service and should run sequentially after a memory preflight. The 2026-12-17 run reported PostgreSQL 14/14, deterministic browser 5/5, and live browser 1/1. Do not point these runners at the persistent manual-review database. See the consolidated report.
