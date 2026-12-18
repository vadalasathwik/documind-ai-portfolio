> This document includes historical milestone notes. The README describes the current platform and its final synthetic acceptance scope.

# Architecture

## Product workspace layer

The Next.js App Router hosts a central Home page and workspace routes. A reusable `WorkspaceShell` supplies workspace identity, scoped navigation, settings/theme, Back to Home, collapsed desktop navigation, and mobile navigation. General Chat and Document Chat retain their own conversation/retrieval implementations. Document Chat adds an optional source/activity/evidence/technical panel. Medical is an operational synthetic-development-only workspace with five sections: Overview, My Documents, Lab Results, My Medicines, and Ask AI. Finance remains a static preview. Route separation is presentation architecture only and does not enforce authorization. See `WORKSPACE_ARCHITECTURE.md` and `MEDICAL_ASSISTANT_ARCHITECTURE.md`.

The backend has one local shared inference runtime, a typed server-controlled Agent Registry, and a policy-enforcing Tool Registry. General and Document workflows are executable. Medical extraction and document chat are enabled only by explicit isolated development/testing configuration; Finance remains a preview. See [`SHARED_AGENT_RUNTIME_ARCHITECTURE.md`](SHARED_AGENT_RUNTIME_ARCHITECTURE.md), `AGENT_REGISTRY_ARCHITECTURE.md`, and [`TOOL_REGISTRY_ARCHITECTURE.md`](TOOL_REGISTRY_ARCHITECTURE.md).

## System boundaries

The first implementation is a local web UI plus local API plus the user's Ollama server. The browser never calls Ollama directly, so provider details, limits, and error handling stay on the backend. No external AI service is part of the application.

```mermaid
flowchart LR
  U[User's browser] -->|REST and SSE, loopback| F[Next.js UI]
  F -->|REST and SSE| A[FastAPI application]
  A --> S[Settings and validation]
  A --> C[Chat service]
  C --> O[Ollama provider]
  O -->|HTTP /api/chat and /api/tags| L[Local Ollama]
  L --> Q[Local Qwen model]
```

```mermaid
flowchart TD
  B[Browser prompt] --> V[Validate request]
  V --> H[Build bounded conversation context]
  H --> P[Async Ollama provider]
  P -->|JSON chunks| E[Map chunks to SSE events]
  E --> UI[Render stream]
  UI -->|stop/disconnect| X[Close response and cancel work]
```

## Component responsibilities

- **Next.js frontend:** accessible chat experience, backend-managed conversation history, markdown display, SSE client, cancellation and retry controls.
- **Conversation tree:** message nodes have parent/child IDs and selected-child links. The UI derives the selected path and sends only that path to the API. Editing a user message and regenerating an assistant response append persisted sibling alternatives. Runtime-scoped SQLite remains local and is not encrypted at rest.
- **Context reporting:** backend health exposes configured context/output limits and estimated system prompt size. The UI estimates UTF-8 bytes for the selected path and current draft. Backend keeps recent whole turns within the usable input budget or rejects the latest prompt if it cannot fit.
- **Artifact previews:** fenced code and eligible structured output are parsed from assistant text and rendered in a sanitized, non-executable drawer associated with its message ID.
- **FastAPI routes:** REST contract, validation, health/model discovery, SSE framing, safe HTTP errors. Keep routes thin.
- **Settings:** parse environment configuration once and validate bounds.
- **Chat service:** enforce context/input/output/concurrency budgets and coordinate provider calls.
- **Ollama provider:** one async HTTP client with configured base URL, timeout, streaming, and Ollama response parsing.
- **Ollama:** separate local runtime and model service; it owns model loading and inference.

## API contracts

- `GET /api/health`: application status and Ollama reachability/model status, without sensitive data.
- `GET /api/models`: local model names and capability metadata returned by Ollama, filtered to safe public fields.
- `POST /api/chat`: `{messages: [{role, content}], stream: boolean}`. Roles are `user` or `assistant`; the latest message must be a user message. `stream=false` returns `{message, metrics}` JSON. `stream=true` returns SSE: `started` carries request ID and model, `delta` carries text, `completed` carries the assistant message and metrics, and `error` carries a safe error code/message/request ID. Stop closes the browser request; the backend closes the upstream Ollama response and releases the inference slot. A disconnected browser cannot receive a terminal cancellation event.
- `/api/rag/status`, `/api/rag/documents/{id}/index`, `/api/rag/search`, and `/api/rag/chat` expose opt-in index state/jobs, retrieval-only inspection, and citation-validated streaming answers. Retrieval requests require explicit selected document IDs; see [RAG architecture](RAG_ARCHITECTURE.md).
- Completion metrics carry Ollama evaluation counters when present; backend inference and end-to-end durations are separate. The browser uses `performance.now()` to measure request-to-first-visible-text TTFT.

Error responses use a stable code, user-safe message, and request ID; they do not return tracebacks or prompt contents. Stream completion carries measured duration, time-to-first-token, generated token count, and throughput when Ollama supplies the underlying counters.

## Document and RAG data flow

General and Document conversation history, branches, citations, selections, preferences and quota accounting live in runtime-scoped SQLite. For the general Document Assistant, SQLite is authoritative for source metadata/extraction and PostgreSQL/pgvector holds the retrieval projection. Medical records, review state, prescription history, source metadata, and Medical chat history are owner/record-scoped in runtime SQLite. Migration 007 also stores Medical index metadata and chunk text locally so source provenance can be associated with the separate PostgreSQL/pgvector index. This duplicates derived Medical chunk text across the local stores; deletion and index cleanup must remain coordinated. See [database schema](DATABASE_SCHEMA.md), [RAG architecture](RAG_ARCHITECTURE.md), and [Medical document-first assistant](MEDICAL_DOCUMENT_FIRST_ASSISTANT.md).

```mermaid
flowchart LR
  F[Validated local file] --> X[PDF/DOCX/TXT extraction]
  X --> M[Page and section metadata]
  M --> K[Bounded chunking]
  K --> E[Nomic embeddings]
  E --> DB[(PostgreSQL + pgvector)]
  U[Question] --> QE[Query embedding]
  QE --> R[Top-K retrieval]
  DB --> R
  R --> B[Budgeted evidence]
  B --> Q[Local Qwen answer]
  Q --> C[Validated citations]
```

## Frontend and backend boundary

Frontend types should mirror documented API schemas but must not duplicate business policy. Backend enforces limits even if the UI also guides users. Frontend only receives model identifiers and operational status needed for the UI; no local filesystem paths are exposed.

## Database design

SQLite is authoritative for document metadata and extraction. PostgreSQL tables are `embedding_model_versions`, `rag_documents`, `indexing_jobs`, and `document_chunks`, with FKs, deletion cascades, a 768-dimensional vector, HNSW cosine index, generated full-text vector and GIN index. The schema is implemented with paired up/down migrations.

## Phase 5.3 agent and tool registries

`AgentRegistry` resolves the authenticated server-routed assistant to fixed workflow IDs. General uses direct inference; Document resolves Standard, Agentic, or Auto. Medical extraction and document chat are enabled only by explicit isolated development/test configuration; Finance remains preview-only. `ToolRegistry` wraps the existing Document handlers and validates identity, assistant permissions, session, scope, input/output schemas, timeout, cancellation, and budgets. Registry lookup is in-process and deterministic and makes no model calls. No database schema change is part of Phase 5.3. See tool execution security.

## Phase 5.4 resource management

`ResourceController` centralizes process-local scheduling policy and shares one fair inference scheduler between Qwen generation, RAG and Nomic embeddings. Authenticated workflow admission, bounded per-user/global queues, context safety margins, cumulative input/output/model/tool/graph/retrieval limits, durable runtime-scoped UTC-day quotas, and cancellation are enforced server-side. Existing 4096 context and 1024 output settings remain. The quota ledger is stored in the runtime conversation SQLite database by numbered migration 002; scheduler state remains process-local and one backend process per runtime database is supported. See resource management, context budgets, and quota accounting.

### Medical Ask AI cancellation

`POST /api/medical/chat/stream` is the Medical-specific SSE path; the JSON `POST /api/medical/chat` contract remains available. The server creates each execution ID and keys active work by authenticated owner plus ID. `POST /api/medical/executions/{request_id}/cancel` checks that owner and the `medical` domain; unknown, foreign-owner, and wrong-domain IDs receive the same 404. A successful cancellation request returns 202 to mean it was accepted, while the execution stream reports whether cancellation or completion won.

The lifecycle is `created → running → cancellation_requested → cancelled`, or `running → finalizing → completed/failed`. One execution-local async lock is the cancellation linearization point: the worker acquires it before Medical's synchronous, owner/record-scoped SQLite turn transaction and completion callback; the cancellation route acquires the same lock before accepting a stop. If cancellation acquires the lock first, persistence is skipped. Once `finalizing` owns the lock, the stop route reports that the execution is already finishing; the stream remains authoritative. The terminal event follows workflow cancellation, quota reconciliation, capacity release, and active-registry cleanup. The medical turn uses its own atomic `append_chat_turn` transaction; it does not enter the General/Document conversation-branch store.

Medical retrieval checks cancellation before work, while waiting for shared inference capacity, around the embedding HTTP request and retry waits, and between projection checks, retrieval and answer generation. The frontend keeps reading SSE after Stop and renders a complete answer only after a matching terminal completion confirms persistence; `delta` events are intentionally not rendered incrementally. If the stream outcome is uncertain, authorized history may be refreshed, but conversation existence or matching question text cannot prove that this request's turn persisted. The submitted draft remains intact and the UI requires an explicit retry decision, warning that a retry could duplicate an answer. Retry acknowledgment is bound to the original record and conversation; after navigation, the user must return to that destination before retry can be enabled, so the question cannot be accidentally sent into a different chat. A new-chat destination is never guessed. SSE start and completion identities are checked against the initiating record and the request lifecycle before they can affect UI state. A finished/finalizing cancel conflict uses neutral wording; the original stream remains authoritative. Collection/conversation navigation does not transfer or implicitly cancel an execution. Cancellation maps and resource admission are process-local, so a backend restart or another backend process cannot control an in-flight execution. ASGI disconnect cleanup is shielded so workflow iterators, quota finalization, capacity leases, and active registry entries can finish cleanup; a disconnected client still cannot receive terminal-event confirmation, and this does not prove that Ollama stopped server-side computation. See [Medical document-first assistant](MEDICAL_DOCUMENT_FIRST_ASSISTANT.md).

## Phase 5.5 integrated acceptance

Authentication, owner authorization, shared streaming/non-streaming execution, registries, ingestion, quota accounting, runtime isolation, and browser workflows were reviewed together against synthetic resources. The authorization matrix maps routes and owners. The Phase 5.5 report records exact verification and residual limits. The latest 60-test Playwright run passed; one live fabricated-citation probe was partial, and the small synthetic comparison is not a general quality benchmark.

## Phase 6 Medical workspace

The current branch extends the Phase 6.1 foundation through synthetic Medical ingestion, report and prescription evidence review/correction, laboratory organization, compatible historical comparisons, patient summary, and document-scoped Medical Ask AI. SQLite migrations 004–009 provide Medical records, reports, observations, evidence, prescription/revision, header-review, document-chat/index metadata, and durable recovery cursors/deletion intent; PostgreSQL/pgvector stores the Medical retrieval projection. SQLite is authoritative for source and evidence state. Medical indexing readiness compares source checksums, chunk counts, current embedding model identity, and all expected embeddings across both stores; retrieval fails closed when any check fails. Startup projection recovery uses durable owner/document round-robin cursors and validates projections in owner-scoped batches, capped at 100 candidates per run. It is startup-only and supports one backend process per runtime database; it is not a multi-process distributed scheduler. Deterministic Decimal calculations do not call a model. Bounded local Qwen extraction/answer generation is used only where configured, with source evidence and human review retained. The Medical feature flag is enabled only by the explicit isolated synthetic `review` runtime or a synthetic testing runtime. See `PHASE6_6_1_IMPLEMENTATION.md`.

Migration 009's retryable deletion service is integrated for the supported single-process Medical runtime. It durably accepts owner/record/document-scoped intent, uses an operation registry to cancel and drain affected Medical extraction, indexing and chat work, invokes the existing owner-scoped projection deletion path, checks shared storage references, unlinks only a validated no-follow Medical storage key, and finalizes SQLite cascades last. Pending documents remain visible only as owner-scoped deletion status; Medical content reads, indexing and inference exclude them. Chat inference uses the record epoch and persists only if that epoch and every selected source remain active. Cleanup failure leaves intent pending with bounded retry delay (5, 15, 30, 60, 120, 300, 600, 1800, then 3600 seconds); DELETE can retry explicitly. Startup performs one fair deletion-recovery pass of at most 100 candidates before Medical indexing/extraction workers, then projection recovery continues to exclude all pending documents, including those beyond that batch. Duplicate cleanup is serialized per document in one service instance; this is not a distributed lock. An absent/unconfigured PostgreSQL cleanup dependency fails closed and keeps intent pending. Protection against external local actors changing SQLite/storage concurrently is outside the guarantee. This is application-level deletion, not secure physical erasure or historical privacy remediation.

**Acceptance boundary:** the deterministic synthetic browser integration passed four Playwright tests covering six scenarios, and the scoped live Ollama synthetic integration passed one browser test covering upload, Nomic indexing, Qwen generation, citation opening, refresh persistence, cancellation, and disconnect cleanup. These runs used isolated synthetic resources. The composite flow against the persistent manual-review runtime, including collection-scope behavior and live second-owner adversarial retrieval denial, remains outstanding. Broad semantic answer and citation correctness are unverified. Real medical data, OCR/scanned documents, clinical decision support, and clinical use are unsupported. Both historical privacy incidents remain unresolved with impact unknown. See [`MEDICAL_DOCUMENT_FIRST_ASSISTANT.md`](MEDICAL_DOCUMENT_FIRST_ASSISTANT.md), `MILESTONE_A_IMPLEMENTATION.md`, `MILESTONE_B_IMPLEMENTATION.md`, and `MILESTONE_C_DEMO.md`.

## Decisions and tradeoffs

## Phase 4: optional Agentic RAG

Document Chat can opt into a single non-persistent LangGraph workflow. The standard RAG path remains independent and default. See [the actual graph and limits](AGENTIC_RAG_ARCHITECTURE.md) and [workflow details](LANGGRAPH_WORKFLOWS.md). No graph checkpoint or conversation state is stored.

- **REST + SSE:** simple browser streaming and cancellation semantics; SSE is one-way, so prompts and controls remain ordinary HTTP requests.
- **Backend-managed local persistence:** supports authenticated ownership and refresh/restart continuity while keeping conversation and quota data in the selected runtime's SQLite store. This remains local-profile authentication, not an external identity or multi-device service.
- **Backend-owned Ollama client:** centralizes timeouts, concurrency, prompt assembly, and privacy-safe error handling.
- **One inference request at a time by default:** protects memory on the target 16 GB machine; revisit using measured workload benchmarks.
- **Conservative 4096 context:** follows the supplied hardware-aware baseline instead of relying on advertised maximum context.
- **SQLite plus PostgreSQL projection:** preserves the existing document source of truth while supporting vector and full-text retrieval; avoiding a full metadata migration limits duplicate-state risk.
- **LangGraph later:** adds workflow complexity only after direct RAG behavior and evaluation are established.
# Phase 2 implementation

The local document subsystem uses `DocumentController` HTTP routes, `DocumentService`, `DocumentRepository` (SQLite), `FileStorageService`, `DocumentExtractionService`, `DocumentChunkingService` logic, `DocumentSummaryService`, and `DocumentProcessingJobService`. Uploads receive generated storage IDs; original names are display metadata only. SQLite foreign keys cascade section, chunk, summary, and job cleanup on document deletion. Data files live beneath ignored `DATA_DIR`.

The job queue is bounded and workers default to concurrency one, sharing the existing ChatService semaphore with chat. Startup marks interrupted processing as failed and resumes persisted queued ingestion and summary work. Summary jobs persist their mode. Chunks preserve section/page/heading provenance and use a conservative UTF-8 byte estimate rather than a model tokenizer. No vector store, embedding generation, retrieval, or document chat is implemented in Phase 2.

## Phase 6.6.3–6.6.6 acceptance update

Medical deletion uses durable SQLite intent and context-epoch advancement, owner/record-scoped operation leases, fail-closed pending-source exclusion, projection cleanup, safe file unlink, SQLite finalization, authorized retry, and one bounded startup recovery pass. The owner/document scheduler remains bounded to 100 candidates per run in the existing single-process runtime. Fresh disposable PostgreSQL acceptance passed 14 cases. See the consolidated sprint report for exact scope and remaining gaps. No distributed deletion coordinator or secure physical erasure is claimed.
