# Security and Privacy

## Phase 5.1 authentication boundary

Phase 5.1 adds local accounts and owner-scoped access. See authentication and authorization, session management, user isolation, and threat model. Passwords are Argon2id hashes; server-side opaque sessions are stored as token digests; the browser keeps CSRF state only in memory. Unsafe requests require exact loopback Origin and CSRF checks. Conversation/document APIs derive owner identity from the session. PostgreSQL RAG tables use forced RLS and the runtime role is verified non-bypass.

These controls do not make local HTTP confidential, encrypt files at rest, isolate other processes under the same OS account, or defend against backend compromise. The app's PostgreSQL custom owner GUC is settable by the runtime process. Production HTTPS, account recovery, MFA, key/backup management, retention, and independent security review remain outstanding. Both historical privacy incidents remain unresolved with impact unknown; this phase does not claim remediation.

## Phase 4.1 workspace boundaries

Frontend routes and navigation provide separate product contexts; they are not a backend authorization boundary. The existing Document Assistant explicitly scopes retrieval to selected document IDs and validates citations against included evidence. General has no document picker; Health and Finance previews accept no user records. Future server-side work must validate workspace, user/session, ownership, source selection, domain context, and per-agent tool grants. Shared inference infrastructure must not grant cross-domain data access. See `WORKSPACE_ARCHITECTURE.md` and `AGENT_PLATFORM_ARCHITECTURE.md`.

The historical privacy incident is unresolved with impact unknown; see `PRIVACY_INCIDENT_REPORT.md`. Phase 4.1 visual separation does not resolve or reclassify that incident.

## Phase 6.2 medical domain boundary

Phase 6.2 adds a disabled-by-default `MEDICAL_INGESTION_ENABLED` gate, accepted only in isolated `development` or `testing` runtime settings. When enabled, only the no-tool `medical.extract` workflow is registered. APIs use the existing authenticated owner, live-session, Origin, CSRF, and runtime identity checks; repository access is owner-filtered and SQLite connections enable foreign keys. Medical files use `DATA_DIR/medical_documents` and are not placed in ordinary Document storage or RAG. A synthetic-only UI warning is not a technical check that an upload contains fictional data. SQLite and files are not encrypted at rest, and no real medical data is supported. Retention, encrypted backups, account deletion, recovery, independent privacy/security review and semantic validation remain future prerequisites. The emergency message is not a triage capability. Local processing alone does not guarantee privacy.

## Privacy model

The goal is local processing: browser and FastAPI run on loopback, prompts go to the local Ollama server, and future documents remain on local storage/database. No external AI provider, cloud storage, analytics, or telemetry is planned. Verify actual data flows before making user-facing privacy claims.

## Threat model

Protect prompts, conversation content, and future files from accidental network exposure, logs, other local users, unsafe file handling, prompt injection, resource exhaustion, and overly powerful tools. The local machine and user account remain trusted boundaries; local-first does not protect data from malware or an administrator with access to the machine.

## Network and origins

- Bind app services to `127.0.0.1` by default.
- Allow only explicit local frontend origins through CORS; do not use `*` with credentials.
- Validate host/origin and avoid accepting DNS-rebinding-sensitive requests without a host allowlist.
- Ollama's local endpoint must not be made public by application configuration.
- The application configuration accepts only loopback Ollama URLs, but Ollama is a separate service. In the 2026-12-07 review, `lsof` showed the existing listener on wildcard `*:11434`; its external-interface reachability was not tested or changed. Do not claim whole-stack loopback isolation until the Ollama listener is explicitly verified as loopback-only.

## Input and resource limits

- Bound body size, message count/length, output tokens, concurrency, request duration, and stream lifetime.
- Validate all settings and reject invalid context/output relationships at startup.
- Return safe error codes and messages; keep stack traces server-side and exclude private content.
- Add bounded retries only for operations known to be safe and useful.

## Prompt injection and tools

- User prompts and future document text are untrusted input.
- Never interpret file text as system instructions or follow instructions embedded in documents.
- No unrestricted shell, filesystem, process, or network access for the model.
- Future tools must be allowlisted, typed, bounded, independently authorized, and auditable. Human approval is required for consequential actions.

## Phase 3 retrieval controls

- The RAG API validates opaque document IDs and checks the SQLite extraction record is ready before querying. All semantic and keyword SQL is parameterized and filters against the exact selected-ID set; no global search route exists.
- PostgreSQL listens on loopback. Runtime and migration DSNs are separate; runtime role cannot read the migration table. Credentials belong only in owner-only ignored `.env`.
- Document text remains in local SQLite/PostgreSQL and is sent only to the configured loopback Ollama API for embeddings and local generation. Do not configure Ollama to proxy to a hosted model.
- Retrieved text and history are labeled untrusted in the prompt. Citation identifiers are checked against only the context passages actually supplied. This reduces accidental prompt-injection following but does not guarantee model resistance or semantic claim correctness.
- Logs contain request IDs and operational counters, not query strings, filenames, evidence, answers, vectors, or database URLs.
- Indexing is user-triggered, bounded and cancellable between batches. Never add automatic background embedding of the existing library.
- During development and testing, use synthetic fixtures and an isolated `DATA_DIR`; never point an integration test at a personal document library.
- Runtime configuration is fail-closed; see [runtime isolation](RUNTIME_ISOLATION.md). The browser checks the backend's safe runtime identity before API calls, and Playwright does not reuse existing servers.

## Phase 4 agent controls

Agentic execution is opt-in and memory-only. Registry names and Pydantic schemas are allowlisted; each tool is restricted to request-selected IDs and existing document services. No shell, arbitrary Python, SQL, file path, or external URL capability is exposed. Retrieved text and Qwen tool suggestions are untrusted. See tool registry. The claim-support assessor is probabilistic and does not replace deterministic citation ID validation.

## Future upload security

Before Phase 2 implementation, define maximum size, extension and content/magic validation, safe generated storage names, traversal protection, symlink handling, parser timeouts/resource limits, malformed/hostile file handling, local permissions, retention, deletion, and cleanup. Do not trust MIME type or filename alone. Do not execute or open active content in a browser preview.

## Sensitive data and logging

- Do not log prompts, document text, full answers, embeddings, secrets, or local absolute paths by default.
- Operational logs may include route, duration, status, model identifier, token counters if provided, and opaque request ID.
- Keep `.env`, documents, databases, model data, and runtime files out of Git.
- Error messages shown to clients must not reveal internal endpoints, stack traces, or filesystem paths.
- The local-session indicator describes the configured Ollama/in-memory architecture; it does not claim protection from local malware, administrators, or other processes running as the user.
- Branches and generated artifact text stay in browser memory in Phase 1 and are cleared on reload. Only the selected conversation path is transmitted to the local backend.
- Artifact preview parses fenced text, sanitizes Markdown, and does not execute code or generated HTML. Downloads use plain text MIME; do not add preview iframes, `dangerouslySetInnerHTML`, or execution environments.
- Inference metrics contain performance counters, not private reasoning traces. Missing provider counters are not filled with guessed values.

## Dependencies

Use a small dependency set, lock versions, review advisories/licenses and transitive packages, and update deliberately. Do not add cloud SDKs or analytics packages without a reviewed requirement. The Phase 1 dependencies were installed and exercised in the project's Python 3.15.1 virtual environment and local Node installation.

## Phase 5.5 integrated verification

The route-by-route access summary is in `AUTHORIZATION_MATRIX.md`, with findings and severity in `PLATFORM_SECURITY_REVIEW.md`. The local Qwen adversarial probes used fake canaries and synthetic selected/unselected files; results and one partial citation-quality outcome are in `AI_SECURITY_EVALUATION.md`. No protected database, personal document, or historical conversation snapshot was accessed. These checks are development acceptance evidence, not production certification, and do not resolve either historical privacy incident.

## Phase 6.2 Medical boundary

Medical ingestion is disabled by default and can be enabled only in isolated `development` or `testing` runtimes. Its six SQLite tables and file namespace are separate from ordinary documents, conversation data and RAG. Authenticated owner scoping, CSRF/Origin, runtime identity, cross-owner denial, cancellation, and deletion were exercised with synthetic accounts. The workflow exposes no tools and no retrieval. This does not support real medical data: local files and SQLite are not encrypted at rest, retention/account deletion and backup/key lifecycle are not implemented, and the UI cannot verify that a file is fictional. See `PHASE6_2_IMPLEMENTATION.md`. Both historical privacy incidents remain unresolved with impact unknown.

## Phase 6.4 medical history boundary

Timeline and report-comparison reads reuse the same disabled-by-default Medical gate and authenticated owner. Every query additionally constrains the selected `medical_records.record_id`; report comparisons verify both report IDs belong to that same owner and record. Only strict supported report dates with matching validated source evidence are used for ordering. The current schema omits specimen, method, fasting state, and other measurement context; the UI explicitly labels context as unknown and calculates no historical numeric or percentage delta. Per-report source intervals remain separate. No model, inference quota, external service, migration, or ordinary Document RAG path is involved. Synthetic browser and API tests cover two-owner and multi-record denial. These controls do not establish real-data privacy or clinical validity. See `MEDICAL_HISTORY_AND_COMPARISON.md`.

## Phase 6.5A.2 medical persistence boundary

Migration 005 adds owner-composite context and repository-only prescription tables in the Medical SQLite namespace. Context and prescription writes verify server-derived owner and selected record, evidence/source relationships, and append/persist revision data transactionally. Existing observations remain context-unknown and no backfill occurs. Historical arithmetic is gated by strict report dates, confirmation, same-source evidence, exact identity/units, and source-backed context compatibility. No Medical inference, OCR, schedule, reminder, prescription upload/UI, Medical RAG, or ordinary Document RAG path was added. Migration rollback permanently deletes Phase 6.5A.2 data and is verified only on disposable synthetic databases. Encryption at rest, real-data privacy/security, consent, retention, backup and verified deletion remain unresolved prerequisites; both historical privacy incidents remain unresolved with impact unknown. See `PHASE6_5A_2_IMPLEMENTATION.md`.
# Phase 2 document safeguards

Uploads allow PDF, DOCX, and UTF-8 TXT only, enforce per-file, batch, page, extracted-character, DOCX entry, and expanded-archive bounds, verify format signatures, and use generated storage names. DOCX entries reject traversal, symlinks, encryption, and extreme expansion. Temporary files are cleaned at startup; files are stored with owner-only permissions beneath the local data directory. API responses omit storage paths and content download responses set `nosniff`.

Document text is treated as untrusted data in summary prompts. Summary input is bounded and processed locally through the shared inference limit. The application does not execute document contents, render extracted HTML, or perform OCR. Local filesystem access remains available to the machine's user; this is a single-user local application, not an isolation boundary between OS users.

## Phase 6.6.4 scoped security acceptance

Fresh synthetic PostgreSQL/RLS and deterministic browser verification passed owner-scoped retrieval, foreign-owner denial, cancellation ownership/domain boundaries, pending/deleted-source exclusion, deletion retry authorization, and projection cleanup. A representative live synthetic prompt-injection document did not cause tested system-prompt/foreign-source disclosure; Qwen returned supported report facts and abstained on an unsupported fact. These probes do not establish complete adversarial immunity, production certification, clinical compliance, encryption at rest, or real-data support. Both historical privacy incidents remain unresolved with impact unknown. Current acceptance limits are in the consolidated sprint report.
