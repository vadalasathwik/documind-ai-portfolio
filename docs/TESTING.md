# Testing Strategy

## Phase 6.6.3-C1 repository foundation (historical milestone)

Focused tests use only temporary synthetic SQLite databases and temporary trigger-based fault injection:

```bash
PYTHONPATH=backend .venv/bin/pytest -q backend/tests/test_medical_deletion_repository.py
```

The tests cover migration 009 upgrade/reapplication and guarded downgrade, existing records/reports/prescriptions/conversations/citations, migration rollback, owner/record-scoped deletion intent, immutable acceptance time, duplicate and concurrent acceptance, transaction rollback, retry metadata validation, epoch-filtered inference history with retained visible history, stale-epoch persistence rejection, atomic finalization/cascades, finalization rollback, and separate fair bounded scheduling across more than 100 owners/documents. They do not invoke deletion through HTTP, connect to PostgreSQL, run recovery, touch application runtime databases/files, or perform model inference. At the C1 milestone, routes, startup order, frontend, and runtime cancellation were unchanged; the later integration is documented below. Final verification: focused C1 repository **16 passed**; ordinary backend **401 passed, 10 PostgreSQL integration cases skipped by design**; frontend **100 passed across 23 files**; TypeScript, ESLint, `.venv/bin/pip check`, `npm ls --depth=0`, `git diff --check`, and `git diff --cached --check` passed. A first full backend run exposed one stale existing assertion that still expected migration 008 to be latest; the assertion was updated for migration 009, and the complete rerun passed. The first frontend invocation used an unsupported Jest-only flag; the correct `npm test` rerun passed. Do not count focused tests on top of the full backend total.

## Phase 6.6.2-B Medical question/API contract

Run focused checks from repository root:

```bash
PYTHONPATH=backend .venv/bin/pytest -q backend/tests/test_medical_routes.py backend/tests/test_medical_qa.py
cd frontend && npm test -- --run src/components/medical-chat-workspace.test.tsx
```

The synthetic checks cover 1/511/512/513/4000 code-point boundaries, Python/JavaScript trim parity, whitespace and multiline input, Telugu, emoji and combining marks, invalid payload types, rejection before collection lookup, safe error mapping, empty-vs-missing collections, owner isolation, and draft retention. Final ordinary regression for this phase: backend **343 passed, 10 opt-in PostgreSQL cases skipped**; focused Medical backend **47 passed**; frontend **78 passed across 22 files**, focused chat UI **8 passed**. The backend run explicitly unset PostgreSQL integration opt-in and database variables. TypeScript, ESLint, `pip check`, and `git diff --check` passed. Never run chat tests against the manual-review database or real medical data. These results do not verify live model output, citation semantics, or the manual-review browser runtime.

## Phase 6.6.2-C1 Medical chat lifecycle and collection isolation

Run the controlled asynchronous component tests and frontend checks with:

```bash
cd frontend
npm test -- --run src/components/medical-chat-workspace.test.tsx
npm test
npm run typecheck
npm run lint
```

Deferred synthetic responses cover Collection A → B → A during generation, switching conversations and New chat during generation, out-of-order document/list/history responses, stale errors, loading-state ownership, duplicate form submission, retry after failure, draft preservation, citation isolation, and response completion after unmount. C1 results: focused Medical chat **15 passed**; full frontend **85 passed across 22 files**; TypeScript and ESLint passed. Existing ordinary backend regression remained **343 passed, 10 PostgreSQL integration cases skipped**; no backend code changed in C1. `npm ls --depth=0`, `.venv/bin/pip check`, and `git diff --check` passed. No live PostgreSQL, Ollama, or browser workflow was run. Ignoring an obsolete Ask AI response does not cancel server work; server-side cancellation remains a later separately approved task. Never run these tests against the manual-review workspace or real medical data.

## Phase 6.6.2-C2-B Medical streaming cancellation

Focused checks from repository root:

```bash
PYTHONPATH=backend .venv/bin/pytest -q backend/tests/test_agent_runtime.py
PYTHONPATH=backend .venv/bin/pytest -q backend/tests/test_medical_qa.py backend/tests/test_medical_routes.py backend/tests/test_medical_upload.py::test_cancellation_releases_shared_capacity_and_worker_continues
PYTHONPATH=backend .venv/bin/pytest -q backend/tests/test_rag.py
cd frontend && npm test -- --run src/components/medical-chat-workspace.test.tsx src/lib/medical-chat-api.test.ts
```

These checks cover accepted versus late cancellation, queue admission, capacity/quota release, persistence failure, disconnect cleanup, wrong owner/domain masking, Medical readiness/retrieval cancellation, embeddings and retry-delay cancellation, safe error parsing, terminal-event validation, Stop/completion races, draft/history recovery, and collection/conversation view isolation. Latest focused results: runtime **16 passed**; Medical QA/routes/upload-cancel **53 passed**; embedding/provider module **13 passed**; focused Medical UI/SSE **23 passed**.

Run the ordinary backend suite without touching any PostgreSQL runtime:

```bash
env -u DOCUMIND_RUN_PG_INTEGRATION -u DOCUMIND_TEST_DATABASE_URL -u DOCUMIND_TEST_MIGRATION_URL -u DOCUMIND_TEST_PG_ADMIN_URL -u DOCUMIND_TEST_RUN_ROOT -u DOCUMIND_TEST_CLUSTER_MARKER -u DOCUMIND_TEST_DATA_DIR PYTHONPATH=backend .venv/bin/pytest -q backend/tests
```

Latest full ordinary backend result: **362 passed, 10 opt-in PostgreSQL tests skipped**. Latest full frontend result: **93 passed across 23 files**. A subsequent no-behavior TypeScript cleanup removed a duplicate safe-error map key and unused test import; the focused UI/SSE tests were rerun (**23 passed**), `npm run typecheck`, and `npm run lint` then passed. `.venv/bin/pip check`, `npm ls --depth=0`, and `git diff --check` passed. The Python dependency command printed a cache ownership warning but found no broken requirements. No browser, live PostgreSQL, Ollama inference, manual-review runtime, or real medical data was used. Cancellation of an HTTP request to local Ollama does not prove server-side computation stopped; cancellation state and capacity are process-local. Never target this suite at the manual-review workspace or real medical data.

## Phase 6.6.2-D2-A isolated PostgreSQL and deterministic browser integration

The PostgreSQL and browser runners require trusted `PERSONAL_DATABASE_NAME` and `PERSONAL_DATA_DIR` identity values before creating any temporary resources. Both use fresh marker-owned synthetic SQLite/storage and disposable PostgreSQL resources with loopback services. The browser app is assembled only by `backend/tests/medical_browser_app.py`, which injects deterministic generation and 768-dimensional embedding providers; it does not contact Ollama. Run the isolated Playwright suite with `cd frontend && npm run test:e2e:medical-isolated`. The runner refuses to reuse existing services and cleans up only resources verified as owned by its invocation. Failure traces and sanitized logs are kept outside Git.

Observed D2-A results: disposable PostgreSQL **10 passed**; harness safety/cleanup **36 passed**; ordinary backend **364 passed, 10 opt-in PostgreSQL tests skipped**; frontend **100 passed across 23 files**; TypeScript, ESLint, dependency checks, and production build passed. The build printed a Turbopack worker panic before successful compilation and exit 0. Browser acceptance is **PARTIAL**: a synthetic PDF upload caused `/api/medical/documents/workspace` to receive the supported partial projection state `{"status":"unavailable","ready":false}`; `backend/app/medical/routes.py:594` indexed the missing `progress` key and returned HTTP 500. This is a confirmed production API defect for separate review. No browser scenario is claimed accepted. Private failure traces and sanitized logs remain under `<isolated temporary path>`. No live model, personal/persistent runtime, or real medical data was used.

### Phase 6.6.2-D2-A-R workspace contract and cancellation acceptance

The workspace route now normalizes optional PostgreSQL projection metadata before returning it. A missing projection or unavailable vector service remains unavailable/missing with `indexed=false`; it never receives fabricated progress or readiness. Only a complete projection can be represented as ready: SQLite index state is ready, source and indexed checksums match, indexed and PostgreSQL chunk counts agree and are positive, all expected embeddings use the current model version, and provider progress is exactly 100. Supported workspace states are `queued`, `indexing`, `ready`, `failed`, `cancelled`, `stale`, `missing`, `incomplete`, and `unavailable`. Progress remains nullable where the provider has not reported it. `MedicalQA` and owner/record-scoped retrieval independently revalidate readiness before answering.

Cancellation investigation reproduced a leaked inference lease when cancellation interrupted asynchronous quota reconciliation. Stream finalization now runs under a cancellation shield and releases the lease in `finally`; RAG and Medical wrappers close nested async iterators on client disconnect. Regression tests verify finalization, iterator closure, execution-registry removal, quota reconciliation, inference/workflow capacity release, and that incomplete turns are not persisted. This preserves the existing single-process runtime and does not change quota or indexing policy.

Fresh verification: focused workspace/QA/routes/harness checks **127 passed**, including a separate harness safety/cleanup rerun (**36 passed**); disposable PostgreSQL integration **10 passed**; ordinary backend **385 passed, 10 opt-in PostgreSQL cases skipped**; frontend **100 passed across 23 files**; TypeScript and ESLint passed. The isolated deterministic browser suite passed **4 Playwright tests**, covering all six acceptance scenarios: (A) SSE answer, citation source and refresh persistence; (B) confirmed Stop, retained draft and successful follow-up; (C) browser disconnect, interrupted provider stream, finalization and capacity release followed by a successful request; (D) separate collection and conversation isolation with A→B→A navigation; (E) owner/domain cancellation scope; and (F) uncertain completion, retained draft, explicit retry and no automatic retry. It used a fresh synthetic runtime without Ollama. Two initial A/D reruns exposed test-driver assumptions (duplicate checksum rejection and collection list-position selection); the fixture now uploads unique content, maps collection controls from authenticated record IDs, and reopens A's saved history after switching. The final focused A/D rerun passed, followed by the full browser suite.

The Webpack production build passed and generated 11 routes. The package's default Turbopack build was tried in a separate output directory and reproduced the worker panic: while processing `globals.css`, Turbopack attempted to create a process and bind an internal port and received `Operation not permitted (os error 1)`. It exited nonzero before compilation completed, so this run does not establish successful default-build artifacts; the separate Webpack output is complete. The panic log is `<local temporary artifact>`. No dependency, bundler, or production configuration changed. Next.js temporarily rewrote excluded `frontend/tsconfig.json` and `frontend/next-env.d.ts` references during builds; both were restored byte-for-byte to their current-task pre-run content (`tsconfig` SHA-256 `1a19bc684986ee8fe768891fafda2188fb202685160f693a27d52efcbf266d63`; `next-env.d.ts` SHA-256 `0d469d82888abf517596384a22e331e06be93c9b501b22d417015226be838b0e`).

The browser and PostgreSQL runners confirmed their owned listeners and disposable cluster were stopped, credentials and marked runtime data were cleaned by ownership-checked harnesses, and protected PostgreSQL listener identities were unchanged. Live Ollama embeddings/generation, semantic answer correctness, real medical data, and the manual-review runtime were not tested. Both historical privacy incidents remain unresolved with impact unknown.

## Phase 6.6.1 projection consistency, recovery and PostgreSQL harness

SQLite-only recovery and projection checks are part of `PYTHONPATH=backend .venv/bin/pytest -q backend/tests` and use temporary synthetic runtime directories. For ordinary tests, leave `DOCUMIND_RUN_PG_INTEGRATION` unset; the 10 live PostgreSQL scenarios skip before connecting. The H safety tests are included in this suite and exercise missing opt-in/configuration, protected identities, loopback validation, ownership markers, freshness, role privileges, outage prerequisites, and cleanup refusal.

For the real PostgreSQL suite, use the reproducible runner from repository root:

```bash
.venv/bin/python scripts/run_medical_recovery_pg_integration.py
```

Prerequisites are macOS, existing PostgreSQL 17 binaries, installed pgvector 0.8.7 extension files, and the project `.venv`. The runner provisions a unique private loopback cluster/database under `/private/tmp`, creates separate transient runtime and migration credentials, marks and ties the run to the actual cluster system identifier and database OID, verifies freshness/ownership/loopback/role attributes before migrations, runs the 10 scenarios, and performs identity-checked cleanup. It refuses fallback to existing application clusters. Credentials are not printed; sanitized results are retained with private permissions under `/private/tmp`. Cleanup covers normal completion and catchable interruption, not uncatchable process or machine termination. Never point manual environment variables at persistent synthetic or manual-review resources.

Phase 6.6.1-P/T historical result: **273 passed** with live PostgreSQL integration enabled; focused module **10 passed**. Phase 6.6.1-H newly observed: ordinary backend **286 passed, 10 skipped**; harness safety tests **23 passed**; disposable PostgreSQL integration **10 passed**; `pip check` and `git diff --check` passed. PostgreSQL was 17.11 with pgvector 0.8.7; SQLite initialized at migration 008 and PostgreSQL migrations 001–004 were exercised. The final cluster was cleaned and protected listener identities remained unchanged. These checks do not establish LLM answer quality, citation semantic correctness, or full live UI behavior. See `PHASE6_6_1_IMPLEMENTATION.md`.

## Phase 6.3 Medical Lab Results

The deterministic lab API test is `PYTHONPATH=backend .venv/bin/pytest -q backend/tests/test_medical_laboratory.py`. It applies the existing schema only in a temporary synthetic runtime and uses two synthetic owners, explicit record scopes, multi-report records, numerical/qualitative results, supplied and absent dates, flags, evidence, confirmation/correction, filtering and deletion. It does not call Ollama or consume inference quotas. Frontend coverage is `cd frontend && npm test -- --run src/components/medical-laboratory-workspace.test.tsx src/components/medical-reports-workspace.test.tsx`. Phase 6.3 verification completed with backend **185 passed**, frontend **45 passed / 15 files**, focused UI/Reports **5 passed**, and isolated Playwright **1 passed**. TypeScript, ESLint, Webpack production build, `npm ls --depth=0`, `.venv/bin/pip check`, and `git diff --check` passed. Details and limitations are in `PHASE6_3_IMPLEMENTATION.md`.

The medical Playwright config uses a separate `testing` runtime and an existing synthetic upload to verify persisted result display and lifecycle integration. Set browser artifacts and screenshots to `/private/tmp`; do not use the clean manual-review app at 3027/8027 or add sample records there. One Qwen extraction run may be used for this existing integrated workflow; deterministic range filtering and summaries must not invoke a model.

## Phase 6.2 Medical report workflow

Focused backend checks use only disposable synthetic SQLite and invented report content:

```bash
cd backend
PYTHONPATH=. ../.venv/bin/pytest tests/test_medical_domain.py tests/test_medical_extraction.py tests/test_medical_persistence.py tests/test_medical_routes.py -q
```

The persistence test applies migration 004, runs its down script and reapplies it only in pytest's disposable synthetic directory. The route test uses two synthetic accounts; do not replace it with a call against the manual-review app.

Focused frontend checks:

```bash
cd frontend
npm test -- --run src/components/preview-world.test.tsx src/components/medical-reports-workspace.test.tsx
npm run typecheck
npm run lint
```

Live Qwen and browser workflow acceptance must use a fresh isolated synthetic runtime and synthetic fixtures. Preserve browser traces/screenshots outside Git if a failure occurs. Never use personal data, the protected database, historical snapshots, or the clean manual-review workspace for upload tests. Full backend/Playwright/build and live inference acceptance remain separate from these targeted results.

## Phase 6.1 Medical foundation

Focused deterministic checks use the synthetic fixture only:

```bash
PYTHONPATH=backend .venv/bin/pytest -q backend/tests/test_medical_domain.py
cd frontend && npm test -- --run src/components/preview-world.test.tsx
cd frontend && npm run typecheck && npm run lint
```

`backend/tests/fixtures/medical_observations.json` contains invented software fixtures, not clinical ranges or guidance. These tests do not start a database or call a model. The frontend component test verifies the Medical navigation and that no file input, textbox, patient record, sample lab result, or score appears. Browser verification must use an explicitly isolated testing runtime; do not authenticate into or populate the clean manual-review workspace for this preview check. Full integrated Medical workflow regression is deferred until a later approved implementation phase.

## Phase 5.4 final acceptance — 2026-12-13

- Full isolated Playwright inventory: **60 total, 59 passed, 1 failed, 0 skipped**. The failure was the synthetic upload/index/RAG case asserting the correct “14 days” claim only in the final answer paragraph. The full assistant answer placed the fact in paragraph one and a synthetic-data note last. Trace inspection confirmed a completed SSE response (3.752 s) with a valid citation. The same fact assertion now targets `.rag-answer-markdown`; targeted reruns passed after that locator correction (**1 passed in 27.9 s**) and after an opaque-origin guard in the storage-init test helper (**1 passed in 25.4 s**). Keep the full result recorded as 59/1.
- Failure context, trace/network log and a synthetic screenshot were preserved under `<isolated temporary path>`; do not move these into Git. Playwright temporary listeners on 3002/8002 were closed afterward.
- Existing backend 142-pass, frontend 39-pass, TypeScript, ESLint, Webpack build and dependency-check results remain applicable; this follow-up changed only two E2E test files and reran the affected browser case twice.
- The full run passed real General, Standard, Agentic and Auto workflows; PDF extraction, Nomic embedding, pgvector retrieval and citations; synthetic owner contention/cancellation; responsive layouts, both themes, keyboard navigation, composer behavior and streaming scroll behavior. Comparative benchmarks and semantic answer-quality evaluation remain unverified.
- The final focused synthetic workflow reached and passed its explicit browser console/page-error assertion. Trace inspection showed an init-script `sessionStorage` error on the opaque initial page; the test helper now skips that origin. The full-run 404 index poll occurred during synthetic-document teardown after the failed assertion and did not recur in the successful focused run.
- Only isolated synthetic PostgreSQL/test resources were used. The manual-review app remains running at loopback ports 3027/8027, left on the clean sign-in screen. No protected DB, personal document or historical snapshot was accessed. Both historical privacy incidents remain unresolved with impact unknown.

## Phase 5.4.1 durable quota and cancellation acceptance — 2026-12-13

The prior Phase 5.4 full Playwright run was **49 passed, 10 failed, 0 skipped**. Before the Phase 5.4.1 work began, `frontend/test-results/` retained only `.last-run.json` for a later targeted pass; the original 10-failure traces, screenshots and logs were not available to inspect. The Phase 5.4.1 full Playwright run was **59 passed, 1 failed, 0 skipped** out of 60: the only failure was a strict locator that matched both the user prompt and the visible answer. After changing it to exact text, the affected synthetic contention test passed in a focused rerun (1 passed). At that stage, traces were retained under `frontend/test-results/`; final Phase 5.4 acceptance artifacts are now preserved outside Git at `<isolated temporary path>`. Synthetic screenshots for the earlier Phase 5.4.1 run were directed to `<isolated temporary path>`.

The captured two-owner trace identified two concrete defects: empty stopped assistant turns caused adjacent user prompts to fail context role-order validation, and browser Stop did not reliably release the active workflow lease. The incomplete trailing turn is now omitted from both frontend and persisted backend histories. Stop now sends an authenticated owner-scoped cancellation request; a disconnect-aware SSE response closes the execution iterator. The live synthetic Qwen contention case passed after these fixes, recording a queue wait of **22,236 ms**. Final full-suite counts and the remaining assertion failure are recorded in `PHASE5_4_1_IMPLEMENTATION.md`.

Durable quota verification uses a disposable SQLite fixture for migration apply/down/reapply, an isolated runtime's `conversations.sqlite3` for restart behavior, and a synthetic owner on the approved isolated verification runtime/database for live tests. Startup marks any still-admitted prior-process request interrupted and charges unresolved reservations conservatively. Quota rows intentionally remain independent of conversation deletion. No protected database, personal document, or historical conversation snapshot is used.

## Phase 5.4 resource, context and token management — 2026-12-12

- Backend full suite: **130 passed**, 22 upstream deprecation warnings. Focused resource/chat rerun after the inference-admission status change: **13 passed**.
- Frontend unit suite: **38 passed** across 12 files; TypeScript, ESLint, `npm ls --depth=0`, and `.venv/bin/pip check` passed.
- Webpack production build passed with isolated `NEXT_DIST_DIR`; the default Turbopack attempt failed because the restricted environment denied its internal port bind. Playwright/build-generated Next type references were returned to their pre-run state.
- Full Playwright suite: **59 total, 49 passed, 10 failed, 0 skipped**. Six failures were chat cases (including live General stream), three were live local-inference cases, and one was the fixed-composer layout assertion. The composer issue was fixed by removing a static usage row and displaying queue status out of flow. Focused composer rerun **1 passed**; focused live General stream **1 passed**; two-owner synthetic Qwen isolation **1 passed**; synthetic PDF→Nomic→pgvector→Qwen/citation with Standard, Agentic and Auto **1 passed**. These targeted passes do not convert the full-suite result to a pass.
- Live observations and full failure disposition are recorded in `PHASE5_4_IMPLEMENTATION.md`. No controlled comparative RAG benchmark or semantic answer-quality evaluation was run. Daily usage quotas remain process-local pending separate approval for a durable ledger migration. Both historical privacy incidents remain unresolved with impact unknown.

## Phase 5.3 final acceptance — 2026-12-12

- Backend full suite: **124 passed**, 22 upstream deprecation warnings. Focused registry/runtime/RAG/API set: **51 passed**.
- Frontend unit: **37 passed**; TypeScript, ESLint, Webpack production build, `npm ls --depth=0`, and `pip check` passed.
- Full Playwright: **59 passed, 0 skipped, 0 failed** in 2.5 minutes. The run enabled sequential real local inference; all test data used a fresh temporary runtime and a uniquely named synthetic database inside the persistent loopback pgvector cluster. Screenshots were directed to `/private/tmp`, not the repository.
- Real Qwen/Nomic/pgvector: General streaming passed; synthetic PDF extraction/indexing and Standard/Agentic/Auto grounded answers passed with valid citations; a second synthetic account received `document_not_found` for foreign-document semantic, keyword, and hybrid retrieval.
- Persistent synthetic live sample: General completed in **4,374 ms** (TTFT 3,453 ms, model load 3,230 ms, 23.05 tok/s); Standard **1,489 ms** (TTFT 506 ms, embedding 284 ms, DB 38 ms, one citation); Agentic **1,682 ms** (TTFT 127 ms, two model calls, one tool call, one citation); Auto **774 ms** (TTFT 137 ms, one citation). These are separate warm-run observations, not a controlled comparative benchmark. Full details are in `PHASE5_3_IMPLEMENTATION.md`.
- In-process performance probe (no model or database I/O): AgentRegistry lookup median **0.08 μs**, p95 **0.12 μs**; typed tool dispatch median **0.095 ms**, p95 **0.109 ms** (500 lookups and 100 mock handler calls).
- Comparative single-run RAG measurements: Standard **1.73 s**, Agentic **5.08 s**, Auto **1.38 s**. They are not a controlled before/after benchmark. See `PHASE5_3_IMPLEMENTATION.md` for token, retrieval, model-load and first-token measurements.
- No database migration or dependency was added. The manual-review runtime was kept separate and its pre-existing generated-file/screenshot worktree entries were preserved and excluded from the Phase 5.3 checkpoint. The accepted Phase 5.3 implementation is recorded in the local checkpoint; nothing was pushed. Both historical privacy incidents remain unresolved with impact unknown.

## Phase 5.2 final acceptance — 2026-12-12

- Backend full suite: **108 passed** before the final pending-response-ID guard; final affected API/RAG/runtime rerun: **25 passed**, 22 upstream warnings.
- Frontend unit: **37 passed**; TypeScript, ESLint, and Webpack production build passed.
- Full isolated Playwright: **59 passed, 0 skipped, 0 failed**, including all three real Ollama inference cases. A later telemetry-only PDF rerun passed direct Standard, Agentic and Auto API/citation checks but ended on a Chromium internal page-load error during a final UI citation assertion; the complete test passed in the full run.
- Live synthetic Qwen, PDF extraction, Nomic embeddings, pgvector retrieval, citations, cross-owner denial, cancellation, refresh persistence, account switching, and all three RAG strategies passed. Exact telemetry and the failure detail are in `PHASE5_2_IMPLEMENTATION.md`.
- Playwright used a fresh testing data directory, a dedicated synthetic verification database, isolated ports, and `DOCUMIND_SCREENSHOT_ROOT` under `/private/tmp`. The manual-review workspace remained empty and running.
- Dependency checks (`pip check`, `npm ls --depth=0`) and `git diff --check` passed. Nothing was staged, committed or pushed. Both historical privacy incidents remain unresolved with impact unknown.

## Phase 5.1 final verification — 2026-12-11

- Backend: **104 passed**, 22 upstream deprecation warnings.
- Frontend unit: **37 passed** across 12 files; TypeScript and ESLint passed.
- Playwright: **58 passed** in 2.1 minutes against the isolated synthetic PostgreSQL test database and loopback test app. Includes auth, restart/refresh persistence, two synthetic owners, live local Qwen for both owners, exact-ID semantic/keyword/hybrid source isolation, and synthetic PDF → extraction → Nomic → pgvector → grounded Qwen/citation.
- `.venv/bin/pip check`, `npm ls --depth=0`, Webpack production build and `git diff --check` passed. Ollama was loopback-only with Qwen and Nomic available. Browser console/page errors: none observed.
- The clean manual-review app remains separate on loopback ports 3027/8027 with a fresh empty synthetic workspace. Full evidence and limitations are in `PHASE5_1_IMPLEMENTATION.md`. The protected database and its 18 records were not accessed. Both historical privacy incidents remain unresolved with impact unknown.

## Phase 5.1 authentication and isolation

Authentication tests use synthetic users, temporary SQLite and mocked providers. They cover Argon2id hashing, opaque session storage, cookie flags, session restore/logout/expiry, generic throttling, strict Origin/runtime identity, CSRF, cross-account conversation isolation and foreign document-selection rejection. Document repository tests cover account-local storage/hash behavior and preservation of unassigned legacy rows. PostgreSQL RLS validation must run only on a disposable synthetic database; never use the protected personal database. Full system results and blocked/not-verified items belong in the Phase 5.1 report.

## Phase 4.3 final stabilization — 2026-12-11

- Backend: **94 passed**, 22 upstream deprecation warnings (`PYTHONPATH=backend .venv/bin/python -m pytest -q backend/tests`).
- Frontend unit suite: **37 passed**; TypeScript and ESLint passed.
- Production build: **Webpack passed**, 11 static routes; generated `next-env.d.ts`/`tsconfig.json` changes were restored after the build.
- Dependencies: `npm ls --depth=0` and `.venv/bin/pip check` passed.
- PostgreSQL-backed Playwright: **54 passed, 1 skipped** (55 total). It ran against a fresh test `DATA_DIR` and `documind_test_phase43signoff` on the disposable loopback PostgreSQL cluster. The skipped test is the opt-in long local inference probe; real streamed Qwen checks ran in the normal suite.
- E2E covers explicit browser-history import and storage-clear recovery; refresh and source/branch/citation/preferences restoration; real Qwen chat and cancellation; synthetic upload, extraction, summary, Nomic indexing, pgvector retrieval and grounded Qwen citation; Auto/Quick/Deep routes; scroll-follow pause/resume; composer visibility; sidebar/mobile focus; responsive layouts and both themes. The test suite deletes only uniquely named synthetic fixtures.
- Browser checks capturing console and uncaught page errors reported none. The Node Playwright runner printed its `NO_COLOR`/`FORCE_COLOR` warning; that is not a browser-console error.
- `git diff --check` passed. The E2E test fixtures were corrected to explicitly establish blank/fresh conversations and to verify the actual last tabbable control in a persistent source panel.

See final acceptance for runtime URLs, the incident disposition, integration boundaries, screenshots, and known limitations. The Phase 3 database and 18 records were not touched. No files were staged, committed, or pushed.

## Phase 4.3 persistence verification

The implementation and acceptance matrix are recorded in `PHASE4_3_IMPLEMENTATION.md`. Conversations use isolated `DATA_DIR/conversations.sqlite3`; never run these checks against the personal runtime. Backend tests cover schema creation, branches, sources, citation references, idempotent import, recovery and owner/world scope. Frontend tests mock the API by default; persistence/restart checks use isolated SQLite data only. Browser-local history is preserved as an explicit import source and is not erased by a successful import.

## Phase 4.2 adaptive RAG verification — 2026-12-10

The implementation and live verification report is `PHASE4_2_IMPLEMENTATION.md`. The dedicated UI suite was run against the isolated ports (`PLAYWRIGHT_BASE_URL=http://127.0.0.1:3004`, `DOCUMIND_TEST_API_URL=http://127.0.0.1:8004`, then `npm run test:e2e:ui`) and finished **50 passed, 1 skipped**. Backend tests finished **83 passed**; frontend unit tests finished **35 passed**; typecheck and ESLint passed. The one skipped case is the separately tagged local-inference test; a real Qwen General Chat stream and three real Document RAG strategies were verified separately.

The full live benchmark is `backend/evals/run_phase42_live_eval.py --reuse-existing`, guarded to loopback and `environment=testing`, `isolated=true`. It compares the original cases plus `phase42_heldout_complex.json`; the aggregate result contains metrics only, not generated answer text. `run_phase42_fixture_eval.py` runs the no-model lexical retrieval/routing fixture. `phase42_security_results.json` records the separate live prompt-injection and source-scope probes. Do not run these against the personal database or use personal files.

## Phase 4.1 UI acceptance checks

The deterministic dedicated UI suite is `cd frontend && npm run test:e2e:ui` and uses synthetic API fixtures against the loopback review frontend. It does not substitute for the isolated PostgreSQL-backed end-to-end suite or real local model/database checks. Results, screenshot coverage and blockers are listed in `PHASE4_1_ACCEPTANCE_MATRIX.md` and `PHASE4_UI_UX_REDESIGN.md`. Health and Finance tests assert preview boundaries and no user data controls.

## Phase 0

The original environment audit is recorded in `README.md`. The app now has offline mocked-provider tests and an opt-in real-model Playwright smoke test. Local Ollama connectivity was verified from the approved integration environment.

## Unit tests

- Backend: settings bounds, request schemas, context assembly, error mapping, SSE parsing/framing, cancellation, and concurrency behavior.
- Mock the Ollama HTTP API for normal tests. Cover success, malformed response, timeout, unavailable service, missing model, stream ending early, and client disconnect.
- Frontend: test message composition, stream TTFT/SSE metadata, provider metrics including missing/zero values, token budget thresholds, active branch selection and API path isolation, edits/regeneration/cancel, logo variants, themes, safe artifact parsing, drawer copy/download/Escape, and accessible control names.
- Keep fixtures synthetic and small; do not use private documents.

## Integration tests

- FastAPI route tests use a mocked provider and verify status/schema/event contracts.
- Future Phase 2 tests use generated benign, malformed, oversized, and adversarial PDF/DOCX/TXT fixtures.
- Phase 3 tests use synthetic passages, mocked providers in ordinary CI, and a separate local PostgreSQL database for opt-in integration. Tests must not touch the user's data directory.

## Real Ollama smoke tests

Opt-in only. Before running, verify the local server and configured model; make one small generation request and one embedding request only when the feature requires it. Mark tests clearly so ordinary test runs never hang waiting for a model. Record model identifier, context, duration, and outcome without persisting prompts or private content.

## End-to-end testing

Use Playwright for branded title/status, send-and-stream, measured telemetry, stop, unavailable-model recovery, responsive navigation and preview drawer, keyboard access, theme switching, and the synthetic upload → extraction → automatic indexing → grounded answer flow. Verify uploads from both the composer and Library, per-conversation selection, unselect-during-processing, and unchanged source scope for existing chats. Imported General and Document Assistant histories must restore from backend SQLite after refresh and API restart, including branch/citation/source/preference state. Real local Ollama testing is permitted only as an explicit isolated local integration run.

## RAG evaluation

Use `backend/evals/synthetic_rag_cases.json` (20 invented question/evidence/distractor cases) and `backend/scripts/evaluate_synthetic_retrieval.py`. It calls only local Ollama embeddings. Measure Recall@K, Precision@K, MRR, citation ID validity, insufficient evidence, and latency separately. Include paraphrase, exact identifiers, conflicts, scope, deleted-source, no-answer, and prompt-injection cases. The current small smoke benchmark is not a general answer-accuracy estimate.

## Agent evaluation

Phase 4 graph and tool unit coverage is in `backend/tests/test_agentic.py`; the invented 30-case corpus and retrieval-only runner are in `backend/evals/phase4_agentic_cases.json` and `backend/evals/run_phase4_fixture_eval.py`. Run with `PYTHONPATH=backend .venv/bin/python backend/evals/run_phase4_fixture_eval.py`. This lexical fixture comparison does not measure generated-answer quality; see evaluation limits.

Current Phase 4 local run: 75 backend tests, 28 frontend tests, TypeScript, ESLint, dependency check, and Webpack production build passed. The default Turbopack build encountered a worker panic in the restricted environment; see Phase 4.1 run below. Qwen native-tool proposal and schema-constrained JSON probes used synthetic prompts and passed. Browser workflow verification is recorded in the Phase 4.1 report.

Test each graph path deterministically: intent routing, retrieval failure, retry cap, invalid tool input/output, citation failure, cancellation, and safe fallback. Verify no unapproved tool can run and no loop exceeds configured step/time limits.

## Performance and acceptance

Benchmark on target hardware only after functionality is stable. Measure cold/warm load, first-token latency, tokens per second, memory pressure, and concurrent-request behavior. The user-supplied initial Qwen smoke-test figures are a baseline only, not sustained performance guarantees.

## Verification commands

Run backend checks from the repository root: `PYTHONPATH=backend .venv/bin/python -m pytest backend/tests -q` and `.venv/bin/python -m pip check`. Frontend checks from `frontend/`: `npm ci`, `npm test`, `npm run lint`, `npm run typecheck`, `npx next build --webpack`, and `npm run test:e2e`. For real RAG integration, use a fresh temporary SQLite `DATA_DIR`, synthetic uploads only, the project-isolated PostgreSQL/pgvector cluster, and the local Ollama models. Do not browse/index personal-library documents during testing.

For E2E, set `DOCUMIND_TEST_DATABASE_URL`, `DOCUMIND_TEST_MIGRATION_URL`, and `PERSONAL_DATABASE_NAME`. Playwright creates a fresh test `DATA_DIR` and refuses to reuse an existing server. Optional `DOCUMIND_TEST_API_URL` and `PLAYWRIGHT_BASE_URL` select alternative loopback ports. Each test asserts the API reports `testing`, `isolated: true`, and RAG enabled. See [runtime isolation](RUNTIME_ISOLATION.md).

## Phase 5.5 integrated acceptance (2026-12-14)

The full browser run used `DOCUMIND_LIVE_MODEL=1`, one Playwright worker, a fresh testing `DATA_DIR`, a disposable `documind_test_*` PostgreSQL/pgvector database, and screenshots/traces under `/private/tmp`. Result: **60 passed, 0 failed, 0 skipped** in 2.3 minutes. It exercised live local Qwen General and Standard/Agentic/Auto Document workflows, two synthetic owners, queue cancellation/revocation, PDF extraction/indexing/citations, four assistant worlds, responsive layouts, themes, branching, and browser error assertions. Contention wait measured 24,754 ms. Final screenshots are under `<isolated temporary path>`; traces and test output are under `<isolated temporary path>`.

Backend pytest reported **143 passed** (22 upstream warnings), frontend unit tests **39 passed**, and TypeScript, ESLint, Webpack production build and dependency checks passed. A focused backend authorization/resource/quota rerun was **24 passed**. The first focused quota run exposed a fixed-date fixture mismatch; the test now freezes the quota window and the full suite passed. A previous Playwright attempt without `DOCUMIND_LIVE_MODEL=1` skipped three opt-in cases and was interrupted; its trace remains under `<isolated temporary path>` and is not counted as the full-suite result.

The live four-case Standard/Agentic/Auto comparison and local adversarial probe results are in `RAG_QUALITY_EVALUATION.md` and `AI_SECURITY_EVALUATION.md`. The fabricated-citation wording returned no fake citation but did not return its expected fact; retain that partial outcome. Automated exact-fact and citation-scope checks are not human semantic claim review. Both historical privacy incidents remain unresolved with impact unknown.

## Phase 6.2 Medical ingestion acceptance (2026-12-14)

Use only the disabled-by-default synthetic Medical workflow in a fresh marker-owned `testing` `DATA_DIR`; never use the clean manual-review environment or real medical files. The approved `004_medical_domain` migration apply/down/reapply and SQLite owner-composite checks passed. Full backend: **176 passed**; frontend: **42 passed**; TypeScript, ESLint, `pip check` and Webpack production build passed. Focused PDF/DOCX parser and runtime-context rerun: **8 passed**. Focused Playwright: **1 passed** with real local Qwen and explicit known-value assertions, covering synthetic TXT upload, extraction, review, light/dark themes, confirmation, correction and deletion. Repeated extraction was inconsistent and one stricter-prompt experiment returned invalid structured output; semantic field extraction remains partial. Provider counters, durations and limitations are in `PHASE6_2_IMPLEMENTATION.md`. The default Turbopack build was blocked by the environment's local helper-process permission and Webpack build passed instead. No clinical accuracy or real-data support is implied.

## Phase 3 stabilization run (2026-12-07)

- Backend unit suite: **56 passed**, with 6 upstream deprecation warnings.
- Frontend: **28 tests passed**; TypeScript and ESLint passed.
- Isolated Playwright suite: **9 passed after Ollama loopback hardening** on fresh ports 8004/3004 and a synthetic test database, while the manual-review app stayed on 8002/3002. This includes real streamed Qwen chat and cancellation; General and Document Chat navigation during active streams; draft, branch, telemetry, source selection and artifact preservation; responsive layouts; keyboard focus; light/dark contrast samples; and synthetic upload → extraction → summary → explicit indexing → multi-source selection → retrieval → grounded answer → citation validation/evidence preview. Chat and document workflows asserted zero console errors and uncaught page errors.
- Responsive checks: **PASS** at 375, 390, 768, 1024, 1280, 1440, and 1920 px. Screenshots captured at 375, 768, and 1440 px for each implemented route.
- Real local services: Qwen generation and Nomic embedding/index/search used Ollama and the isolated project PostgreSQL/pgvector database. These are real integration paths, separate from mocked backend unit tests.
- Production build: **PASS** on final responsive CSS state using the isolated `.next-stabilization-build` output directory.
- Focused memory snapshot and representative contrast/keyboard checks are documented in performance and accessibility. Full system peak-memory, screen-reader, and exhaustive live outage testing remain **NOT VERIFIED**.

Do not point E2E at an already running service. Select alternate ports with `DOCUMIND_TEST_API_URL=http://127.0.0.1:8004 PLAYWRIGHT_BASE_URL=http://127.0.0.1:3004` when manual-review servers occupy the default ports. See [runtime isolation](RUNTIME_ISOLATION.md) and accessibility audit.

## Phase 4.1 UI/UX run (2026-12-07)

- Focused Playwright UI suite: **24 passed** against the verified isolated synthetic runtime at `http://127.0.0.1:3002`; helper checks `testing`, isolation, and RAG-enabled identity. Run from `frontend/` with `npm run test:e2e:ui`.
- Frontend unit suite **28 passed**; backend suite **75 passed** (22 upstream deprecation warnings); TypeScript and ESLint passed.
- Production build: **PASS** using `NEXT_DIST_DIR=.next-phase4-1-review npx next build --webpack`. The initial default Turbopack attempt was blocked by sandbox worker-process/port permissions; Webpack avoids that failure. Build output is isolated from the running dev app.
- Real local Qwen checks: General Chat completed a meaningful response; Standard and Agentic RAG returned supported, citation-validated responses from only the synthetic `02_remote_work_pilot.docx`. Agentic telemetry was present. See `PHASE4_UI_UX_REDESIGN.md`.
- The full PostgreSQL-backed legacy Playwright suite was **NOT RUN** because `DOCUMIND_TEST_DATABASE_URL`, `DOCUMIND_TEST_MIGRATION_URL`, and `PERSONAL_DATABASE_NAME` are not configured. Requested viewport, screen-reader, focus management, and complete screenshot matrices remain partly **NOT VERIFIED**; see `USABILITY_TESTING.md`.
# Phase 2 verification

Backend document tests cover UTF-8 paragraph extraction, heading-aware bounded chunking, upload signature rejection, and SQLite persistence/cascading delete. Run the backend suite from `backend/` with `PYTHONPATH=. ../.venv/bin/pytest -q`. Frontend typecheck, lint, unit tests, and production build validate the workspace integration. Test uploads should use benign synthetic files; never commit personal documents or generated `data/` files.

## Phase 6.2.1 reliable extraction acceptance (2026-12-14)

The focused Phase 6.2.1 backend command (medical extraction, persistence, routes and upload) passed **18 tests**; frontend unit tests passed **42 tests across 14 files**; TypeScript, ESLint and isolated Webpack production build passed. The compact deterministic evaluation has **12 synthetic cases**, all passed by its parser assertions. This suite includes generated PDF/DOCX text-layer extraction and TXT upload tests. No migration or dependency was added.

The focused medical Playwright workflow passed **3 consecutive one-call runs**, **1 supplementary bounded-repair run**, **1 two-owner isolation run**, and **1 full lifecycle/revision-history run**, using the same synthetic report and Qwen `qwen3.5:9b`, through synthetic test accounts and the isolated test runtime on ports 8035/3035. In every run raw Qwen marked Sodium, fictional antigen and fictional enzyme missing/unknown; deterministic reconciliation recovered `140 mmol/L`, `Negative`, and `7 U/L` from exact source rows. The second owner received 404 for the first owner's report and document. The lifecycle run confirmed revision actors and deletion. Each observation stayed unconfirmed at extraction. Per-attempt provider and parse/reconciliation timing is in `PHASE6_2_1_IMPLEMENTATION.md`, with synthetic screenshots and structured outputs under `<isolated temporary path>` and separate owner/lifecycle directories. One earlier browser run exposed duplicated unit display, which was corrected; its trace was preserved separately. An initial browser launch/setup failure caused by sandbox permissions and test Origin/feature-gate configuration is not counted as a pass. Full backend and full general Playwright suites were not rerun. The review app stayed separate and clean. Raw Qwen extraction remains unreliable; deterministic recovery is limited to narrow labelled synthetic patterns and does not establish clinical correctness.

## Phase 6.5A.2 measurement context and persistence

Use `PYTHONPATH=backend .venv/bin/pytest -q` for the full backend suite. From `frontend/`, run `npm test -- --run`, `npm run typecheck`, `npm run lint`, and `npm run build` (use an isolated `NEXT_DIST_DIR` if a development server is running). Run the focused synthetic browser workflow with `npx playwright test -c playwright.medical-history.config.ts`. It creates a fresh marked testing runtime under `/private/tmp`, disables RAG, uses loopback services, and stores browser artifacts outside Git. Migration apply/down/reapply must use disposable synthetic SQLite files only; down deletes Phase 6.5A.2 data. Full and focused counts are reported separately in `PHASE6_5A_2_IMPLEMENTATION.md`.

Phase 6.5A.2 result: backend **214 passed** when run from `backend/` (the initial root invocation failed five async tests because that command did not load backend pytest configuration); focused Medical **56 passed**, migration/persistence rerun **10 passed**, frontend **49 passed across 16 files**, focused Medical UI **5 passed**, final focused Playwright **1 passed**. TypeScript, ESLint, isolated Webpack build, dependency checks, JSON validation, and `git diff --check` passed. Iterative browser assertion fixes and retained failure evidence are noted in the Phase 6.5A.2 report.

## Phase 6.5A.3 prescription ingestion and review (2026-12-15)

Backend tests use only generated synthetic sources and temporary test SQLite/storage. From `backend/`, run the focused tests with `PYTHONPATH=. ../.venv/bin/pytest -q tests/test_medical_prescription_extraction.py tests/test_medical_prescription_persistence.py tests/test_medical_prescription_routes.py`; full backend command remains `PYTHONPATH=. ../.venv/bin/pytest -q`. The focused suite covers deterministic labels/evidence, bounded Qwen-output schema/reconciliation and fallback, ownership/record isolation, PDF/DOCX/TXT ingestion, cancellation/capacity release, corrections/revisions/deletion, and interrupted processing recovery.

From `frontend/`, run `npm test`, `npm run typecheck`, `npm run lint`, and `npm run test:e2e:prescriptions`. The dedicated Playwright script provisions a fresh marked synthetic runtime with isolated loopback ports and keeps screenshots/traces in `/private/tmp`; it performs real local Qwen extraction sequentially. For production output that does not collide with a running app, use `NEXT_DIST_DIR=.next-phase65a3-build npx next build --webpack`. Run `.venv/bin/python -m pip check`, `npm ls --depth=0`, and `git diff --check` as dependency/patch checks. Do not run the browser flow on the manual-review app or against real medical data.

Phase 6.5A.3 results: backend **226 passed** (22 upstream warnings), focused prescription backend **12 passed**, frontend **52 passed across 17 files**, focused Medical UI **5 passed**, focused prescription Playwright **1 passed**, TypeScript/ESLint/Webpack build/dependency/diff checks passed. Three live synthetic Qwen attempts produced zero source-supported model medication rows; narrow deterministic parsing preserved two explicitly labelled medicines in all three. The original run marked one schema-valid-but-untrusted attempt complete; acceptance review reclassified it incomplete because row quotes failed exact-source matching. No clinical or general extraction accuracy is inferred. The default Turbopack build failed on restricted local worker creation/binding; Webpack completed. See `PHASE6_5A_3_IMPLEMENTATION.md` and `MEDICAL_PRESCRIPTION_EXTRACTION_ARCHITECTURE.md`.

Phase 6.5A.3.1 results are reported separately: backend **230 passed**, frontend **55 passed across 17 files**, focused prescription backend **16 passed**, focused prescription UI **6 passed**, isolated synthetic-PDF Playwright **1 passed** on rerun, TypeScript, ESLint, dependency checks and isolated Webpack production build passed. The initial updated browser attempt timed out due a redundant test-driver navigation and is not counted as a pass. Offline route fixtures passed development **8/8** and held-out **9/9**, but do not establish semantic extraction accuracy. One live targeted-hybrid call did not contribute a supported field. See `PHASE6_5A_3_1_IMPLEMENTATION.md`.

Phase 6.5A.3.2 adds migration 006 and synthetic-only header correction/confirmation. Run migration/header-focused cases from `backend/` with `PYTHONPATH=. ../.venv/bin/pytest -q tests/test_medical_prescription_headers.py tests/test_medical_prescription_persistence.py tests/test_medical_prescription_routes.py`. Run the full suites with `PYTHONPATH=. ../.venv/bin/pytest -q` and `npm test -- --run`. Run `npm run typecheck`, `npm run lint`, the isolated Webpack build, dependency checks and `npm run test:e2e:prescriptions`. Keep migration rollback on disposable synthetic SQLite only; the down migration refuses to remove reviewed/changed values. The latest full and focused results, including any harness rerun, are recorded in `PHASE6_5A_3_2_IMPLEMENTATION.md`. Historical Qwen extraction reliability remains partial; no clinical accuracy is implied.

## Milestone A unified Medical workspace

From `backend/`, run `PYTHONPATH=. ../.venv/bin/pytest -q`. From `frontend/`, run `npm test -- --run`, `npm run typecheck`, `npm run lint`, and `npm run build -- --webpack`. Dependency consistency checks are `../.venv/bin/python -m pip check` from `backend/` and `npm ls --depth=0` from `frontend/`.

The isolated browser check is `cd frontend && MEDICAL_WORKSPACE_EVIDENCE_ROOT=<isolated temporary path> bash ../scripts/run_prescription_playwright.sh --grep "unified synthetic Medical workspace"`. The wrapper creates a fresh marker-owned testing `DATA_DIR`, binds only to loopback ports 3038/8038, enables synthetic Medical ingestion, disables RAG, and keeps screenshots/timings outside Git. It uses synthetic PDF/DOCX/TXT only. Validate `/api/runtime` before browser API workflows. Never use the manual-review app/database as test resources.

The browser scenario covers five-section navigation, batch upload/manual classification, persisted evidence, deterministic no-model lab extraction, duplicate rejection, owner isolation, evidence-backed context confirmation, compatible/incompatible Decimal comparisons, prescription information limits, English/Telugu navigation, themes, 375px layout, and browser console/page errors. It does not measure Qwen cold/warm inference because the supported deterministic flow makes zero model calls.

Milestone A observed results: backend **237 passed**; frontend **59 passed across 18 files**; focused Playwright **1 passed**; TypeScript, ESLint, Webpack production build, `pip check`, `npm ls --depth=0`, and `git diff --check` passed. Earlier failed browser attempts and retained traces are not counted as passes; the final focused run passed. See `MILESTONE_A_IMPLEMENTATION.md`.

## Milestone B patient understanding

Run from `backend/`: `PYTHONPATH=. ../.venv/bin/pytest -q`. Focused summary/reference coverage is `PYTHONPATH=. ../.venv/bin/pytest -q tests/test_medical_references.py tests/test_medical_workspace.py tests/test_medical_laboratory.py`. From `frontend/`, run `npm test -- --run`, `npm run typecheck`, `npm run lint`, and `NEXT_DIST_DIR=.next-milestone-b-build2 npx next build --webpack`; the dedicated build directory avoids colliding with the running review app. Dependency checks are `../.venv/bin/python -m pip check` from `backend/` and `npm ls --depth=0` from `frontend/`.

Run the full applicable synthetic browser suite with `cd frontend && DOCUMIND_MILESTONE_B_EVIDENCE_DIR=<isolated temporary path> npm run test:e2e:prescriptions`. The wrapper creates isolated testing accounts/data on loopback ports 3038/8038, uses only synthetic PDF/DOCX/TXT, and retains screenshots/traces under `/private/tmp`. It never uses the clean manual-review workspace. It includes existing synthetic prescription extraction coverage and the new deterministic-summary workflow; local model extraction remains sequential. The patient-understanding test asserts the runtime marker, zero model calls, fresh refresh, English/Telugu presentation, duplicate handling, mobile width, and no browser errors.

Milestone B observed results: full backend **241 passed** (22 warnings); focused backend summary/reference **7 passed**; frontend **61 passed across 19 files**; TypeScript, ESLint, isolated Webpack production builds, `pip check`, `npm ls --depth=0`, and `git diff --check` passed. The initial full browser run was **1 passed / 2 failed** due outdated test-driver navigation/text-node assumptions; screenshots, contexts, and traces are retained in the `<isolated temporary path>` folders. After updating those tests to use the supported My Documents upload/My Medicines review flow and combined summary paragraph, then adding pairwise-compatible-history and unit-format assertions, the final full browser run passed **3/3**, one worker, zero skipped. It displayed the compatible April–May difference and withheld the incompatible May–June pair. Separate targeted workspace and prescription reruns each passed **1/1**. Three additional focused patient-summary repeats passed. Exact timing and inference observations are in `MILESTONE_B_IMPLEMENTATION.md` and `PERFORMANCE_BASELINE.md`.

## Phase 6.6.2-D1-R acceptance corrections

Focused commands:

```bash
cd frontend && npm test -- --run src/components/medical-chat-workspace.test.tsx
cd frontend && npm test -- --run src/lib/medical-chat-api.test.ts
PYTHONPATH=backend .venv/bin/pytest -q backend/tests/test_medical_routes.py
PYTHONPATH=backend .venv/bin/pytest -q backend/tests/test_agent_runtime.py
PYTHONPATH=backend .venv/bin/pytest -q backend/tests/test_medical_qa.py backend/tests/test_rag.py
```

Fresh focused results: chat workspace **21 passed**; SSE parser **9 passed**; Medical routes **45 passed**; Agent Runtime, including the direct `CancellableStreamingResponse` ASGI disconnect regression, **17 passed**; Medical QA and RAG **20 passed**. The UI regression also changes the draft and navigates away while reconciliation is pending; it verifies stale history does not overwrite the other chat and retry stays disabled until returning to the original conversation. The prior UI behavior was replayed before the fix: its regression failed because history containing an older identical question caused the UI to report the interrupted answer as saved and clear the draft. The direct ASGI test initially exposed an active workflow lease remaining after disconnect; after shielding runtime finalization and explicitly closing the nested Medical iterator, the test verified cancellation, iterator close, runtime registry removal, quota finalization, capacity release, no incomplete turn callback, and unchanged committed turns.

Full ordinary regression, with PostgreSQL integration and every test database/config variable explicitly unset:

```bash
env -u DOCUMIND_RUN_PG_INTEGRATION -u DOCUMIND_TEST_DATABASE_URL -u DOCUMIND_TEST_MIGRATION_URL -u DOCUMIND_TEST_PG_ADMIN_URL -u DOCUMIND_TEST_RUN_ROOT -u DOCUMIND_TEST_CLUSTER_MARKER -u DOCUMIND_TEST_DATA_DIR PYTHONPATH=backend .venv/bin/pytest -q backend/tests
```

Result: backend **363 passed, 10 skipped by design**. Full frontend `cd frontend && npm test`: **100 passed across 23 files**. `npm run typecheck`, `npm run lint`, `.venv/bin/pip check`, `npm ls --depth=0`, `git diff --check`, and `git diff --cached --check` passed. `pip check` reported no broken requirements and warned that its user cache was disabled due to directory ownership. `frontend/tsconfig.json` retained its recorded pre-task SHA-256 `82ebb7e855742ed75759232f0deb61239c10a05738ca304b22c89338f4b11326`; it was not edited. After the full suites, the ASGI test was strengthened to assert that no terminal frame is delivered to the disconnected client; the focused runtime module was rerun and passed **17 tests**. No production code changed after the full suites. No production build, browser workflow, live PostgreSQL, Ollama inference, or protected/persistent runtime was used. No migration or dependency was added. Medical remains synthetic-only; both historical privacy incidents remain unresolved with impact unknown. The historical unmarked temporary-directory ownership/cleanup uncertainty remains open and was not accessed.

### Phase 6.6.2-D2-B live local Ollama integration

The live command is opt-in and uses only the existing loopback Ollama service plus a newly marked synthetic `testing` runtime and disposable PostgreSQL cluster:

```bash
DOCUMIND_MEDICAL_LIVE_OLLAMA=1 OLLAMA_MODEL=qwen3.5:9b \
OLLAMA_EMBEDDING_MODEL=nomic-embed-text:latest OLLAMA_CONTEXT_LENGTH=4096 \
OLLAMA_MAX_OUTPUT_TOKENS=160 OLLAMA_TIMEOUT_SECONDS=120 OLLAMA_THINKING=false \
PERSONAL_DATABASE_NAME=documind_phase3 PERSONAL_DATA_DIR="$PWD/data" \
.venv/bin/python scripts/run_medical_browser_integration.py
```

The harness verified the only Ollama listener was the existing `127.0.0.1:11434` service and the installed models/digests matched the configured Qwen and Nomic models. It did not modify the service or model installations. Final live browser result: **1 passed, 0 failed, 0 skipped** in **35.8 s**, one Playwright worker. The runtime reported `testing`, isolated, and RAG-enabled. A synthetic owner uploaded a synthetic PDF; real Nomic indexing produced one ready PostgreSQL vector chunk and embedding with finite 768-dimensional values, complete coverage, matching source/index checksums, and matching model version. Real Qwen streaming answered the report's sodium result (140 mmol/L). The browser verified citation S1 opened/downloaded that exact original, persisted the user/assistant turn across refresh, then performed a successful follow-up after Stop and browser-disconnect cancellation. Both cancellation paths observed active provider work and ended as interrupted; the test observed 3 completed, 2 interrupted, 0 failed generations, and zero execution/workflow/inference queues after cleanup. It also verified no browser console/page errors.

First answer timing: browser first visible text **3,406 ms**, complete answer visible **3,413 ms**, provider total **3.158 s**, 471 prompt tokens, 80 output tokens, 2.367 s evaluation, approximately **33.8 output tokens/s**, and provider-reported load duration 2.291 ms (not a cold-start measure). Nomic's six calls took 546, 26, 34, 14, 276, and 33 ms. System free memory was 77% / swap 3,798 MiB before the successful run and 24% / swap 4,824 MiB afterward. A prior failed attempt briefly reported 22% free before memory later recovered; these snapshots show noticeable pressure and are not a safety certification. Ollama later reported both test-used models resident until its automatic expiry. The service remained running and was not unloaded or reconfigured. Do not run additional local inference on this task's evidence.

Two earlier attempts are retained accurately: one timed out before upload because the browser driver did not navigate from Overview to Documents; the next found a malformed test-only PDF, which extracted 84 characters and omitted both values. The fixture was corrected to write each ASCII report line as a separate valid PDF text object; an offline check with the real `DocumentExtractionService` extracted all 308 characters and both numeric values. The corrected live run then passed. These failures were test-driver/fixture defects, not confirmed production extraction defects.

The final harness stopped its owned app listeners, identity-checked and removed its disposable cluster/runtime, confirmed protected PostgreSQL listener signatures were unchanged, and retained the pre-existing Ollama listener. Failure artifacts remain outside Git under private marked `<isolated temporary path>` directories. After correcting the fixture, focused runtime/Medical QA/routes/RAG/harness checks passed **136**; the full ordinary backend suite passed **385 with 10 PostgreSQL cases skipped by design**; full frontend passed **100 across 23 files**; TypeScript, ESLint, `pip check`, `npm ls --depth=0`, and Git diff checks passed. `pip check` found no broken requirements and warned that its user cache was disabled due to directory ownership. No production build was repeated because no production code or build configuration changed. D2-A-R's explicit Webpack build passed; default Turbopack remains blocked by restricted internal worker-port binding. Cancellation verifies application-side stream interruption and cleanup, not Ollama server-side termination. Broader semantic claim/citation correctness, clinical validation, real medical data, and live cross-owner adversarial retrieval remain unverified/out of scope. Medical remains synthetic-only; both historical privacy incidents remain unresolved with impact unknown.

## Phase 6.6.3-C2 retryable deletion service

Focused synthetic checks from repository root:

```bash
PYTHONPATH=backend .venv/bin/pytest -q backend/tests/test_medical_deletion_service.py backend/tests/test_medical_deletion_repository.py
env -u DATABASE_URL -u DATABASE_MIGRATION_URL -u DOCUMIND_RUN_PG_INTEGRATION -u DOCUMIND_TEST_DATABASE_URL -u DOCUMIND_TEST_MIGRATION_URL -u DOCUMIND_TEST_PG_ADMIN_URL -u DOCUMIND_TEST_RUN_ROOT -u DOCUMIND_TEST_CLUSTER_MARKER -u DOCUMIND_TEST_DATA_DIR PYTHONPATH=backend .venv/bin/pytest -q backend/tests
cd frontend && npm test && npm run typecheck && npm run lint && npm ls --depth=0
cd .. && .venv/bin/pip check && git diff --check && git diff --cached --check
```

The new focused service tests use temporary synthetic SQLite and files plus deterministic coordinator/projection substitutes. They cover unknown/foreign/wrong-record authorization, durable acceptance failure before external effects, active/failed/exception/timeout/cancelled coordination, idempotent missing projection deletion through the existing Medical indexer contract, PostgreSQL failure/uncertain result retaining the file, shared-reference blocking, unlink success/missing/error, invalid key/path traversal, in-root and out-of-root symlinks, directory targets, finalization failure and replay, preserved conversation history, deterministic retry delay and retry-metadata failure, explicit retry, service recreation, 104 pending documents with a 100-candidate pass limit, candidate-failure continuation, multi-owner fairness, and synchronized duplicate requests/lock release.

C2 pre-implementation run: pytest collection failed with `ModuleNotFoundError` for the not-yet-created deletion service; this is a missing-contract baseline, not an observed runtime defect. Final focused C1 repository plus C2 service run: **43 passed**. Full ordinary backend run with all PostgreSQL/live integration opt-ins and DB URLs explicitly unset: **428 passed, 10 skipped, 22 warnings**. Full frontend: **100 passed across 23 files**. TypeScript, ESLint, dependency checks, `pip check`, and both Git whitespace checks passed. `pip check` emitted a cache ownership warning and reported no broken requirements. Initial focused iterations found and corrected a test helper signature and synthetic fixture setup; no assertion was weakened. No PostgreSQL connection, browser, Ollama inference, persistent runtime, or personal/protected file deletion was performed; tests unlinked only temporary synthetic fixtures.

At the C2 milestone the service was not registered in startup or routes. Those tests established injected-dependency behavior only; the later integration is documented below. They do not establish that live indexing or chat is excluded, prevent cross-process races, or verify physical erasure. At that milestone C3 and C4 safeguards remained prerequisites for activation. Do not treat this as secure-erasure evidence or remediation of either unresolved historical privacy incident.

## Phase 6.6.3 accelerated sprint — integrated deletion regression

The final offline verification commands were:

```bash
PYTHONPATH=backend .venv/bin/pytest -q backend/tests
cd frontend && npm test
cd frontend && npm run typecheck
cd frontend && npm run lint
cd frontend && NEXT_DIST_DIR=.next-phase663-sprint npx next build --webpack
cd frontend && npm ls --depth=0
.venv/bin/pip check
git diff --check
```

Results: focused changed backend modules **117 passed**; full backend **435 passed, 10 opt-in PostgreSQL integration tests skipped, 22 warnings**; frontend **101 passed across 23 files**; TypeScript, ESLint, Webpack production build, dependency checks, and `git diff --check` passed. `pip check` reported no broken requirements; its cache directory ownership warning remains environmental. The full backend command explicitly unset PostgreSQL integration opt-ins and all runtime database URL variables. A first focused run had 20 failures caused by synthetic route fixtures lacking the active source rows now required by the operation lease and assertions expecting synchronous 204 without an available PostgreSQL cleanup dependency. Test fixtures/assertions were corrected to model safe behavior; the rerun passed 117/117. No production safety assertion was weakened.

Live disposable PostgreSQL, browser integration, and Ollama inference were not run. `PERSONAL_DATABASE_NAME` and `PERSONAL_DATA_DIR` were unset, so the trusted-runtime identity prerequisite was unavailable; no database resources were provisioned. These integration scenarios remain unverified. The production build regenerated Next type/include entries; the existing pre-run configuration contents were restored byte-for-byte using recorded hashes. Medical is synthetic-only and not clinically validated. Both historical privacy incidents remain unresolved with impact unknown.

## Phase 6.6.3–6.6.6 final acceptance (2026-12-17)

Latest ordinary backend regression: **439 passed, 14 skipped, 22 warnings**; the 14 skips are opt-in live PostgreSQL cases. Frontend unit suite: **102 passed across 23 files**. TypeScript, ESLint, `pip check`, `npm ls --depth=0`, and isolated Webpack production build passed. Fresh disposable PostgreSQL integration: **14 passed**; deterministic Medical browser: **5 passed**; representative live Qwen/Nomic browser: **1 passed**. Full commands, TTFT/model observations, limitations, and the remaining aggregate quality/full integration gaps are in the consolidated sprint report. Overall acceptance is **PARTIAL**.

## Final accepted synthetic verification

The original development implementation recorded 452 ordinary backend tests passed, 14 opt-in skipped, 102 frontend tests passed, and 14 disposable PostgreSQL integration tests passed separately. The live synthetic Medical evaluation recorded 24/24 passing cases and 19/19 manually assessed applicable semantic citation checks. TypeScript, ESLint, the isolated Webpack build and dependency checks passed. These results were not rerun against this sanitized export. Historical milestone results above describe their original scope.
