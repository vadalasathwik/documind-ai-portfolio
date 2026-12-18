# Phase 3 database schema

## Phase 5.1 ownership additions

The current SQLite and PostgreSQL ownership model and migration behavior are documented in Phase 5.1 data migration and user isolation. `auth.sqlite3` stores accounts, hashed opaque session identifiers, CSRF values, expiry/revocation timestamps and throttling counters. `conversations.sqlite3` scopes conversation/message/branch/citation/preferences/selection/usage/import/dedup rows by owner. `documents.sqlite3` has nullable `owner_id` on documents, extraction sections/chunks, summaries and jobs, with parent-owner consistency triggers. Existing unknown rows remain unassigned.

PostgreSQL migration `004_owner_scope` adds `owner_id` to RAG documents, chunks and indexing jobs and enables/forces row-level security. The runtime role must be non-superuser and `NOBYPASSRLS`; a separate migration role runs schema changes. The app sets `documind.owner_id` for each connection from the authenticated request or explicit background-job owner. Because the runtime role can set this custom GUC itself, RLS protects against accidental missing filters, not compromise of the backend runtime.

## Conversation database (Phase 4.3)

Conversation persistence is deliberately isolated from both the document catalog and PostgreSQL/pgvector. Each runtime uses `DATA_DIR/conversations.sqlite3`, with a versioned `schema_migrations` table. The initial migration creates:

| Table | Purpose |
| --- | --- |
| `local_profiles` | Server-created single-device owner row; not an authenticated principal |
| `conversations` | Assistant-scoped snapshot, title, lifecycle state, preferences cache, draft and timestamps |
| `messages` | Normalized message nodes, role/content/state and parent relation with per-conversation foreign keys |
| `message_branches` | Parent/child edges and selected child state |
| `document_selections` | Explicit selected document ID references; no FK into the separate document DB |
| `conversation_preferences` | Retrieval mode, strategy and top-K settings snapshot |
| `citations` | Per-message citation/evidence references; deleted sources remain display-only references |
| `usage_records` | Per-operation request ID and reported/estimated metrics, unique by owner/request ID |
| `import_records` | Browser import idempotency ledger, with no browser fingerprint or secret |
| `request_dedup` | Accepted assistant operation idempotency key, cascaded on conversation deletion |

Conversation deletion cascades these records only. Document metadata/files and their derived PostgreSQL index are independent. SQLite files are stored under the runtime-private `DATA_DIR`; this application does not encrypt them at rest.

## Ownership boundary

SQLite remains the single source of truth for uploaded document records, checksums, extraction state, original display names, source files, extracted sections, and stable chunk IDs. PostgreSQL is a derived retrieval index. Existing local libraries are not bulk copied, migrated, embedded, or rewritten. An index request for one explicitly selected ID reads that record's extracted chunks and writes only its RAG projection.

## Tables

| Table | Purpose | Key constraints and indexes |
| --- | --- | --- |
| `schema_migrations` | Applied migration versions | Version primary key; runtime role has no access |
| `embedding_model_versions` | Model name/digest, dimension, context, Nomic prefixes | Unique model/digest/dimension; dimension check is 768 |
| `rag_documents` | Index checksum and lifecycle projection for a SQLite document ID | ID primary key; state/progress checks; model FK |
| `indexing_jobs` | Queued, processing, terminal state, retry count and cancellation request | UUID primary key; FK to RAG document with cascade; queue index |
| `document_chunks` | Stable extracted chunk ID, source metadata, text, embedding and generated FTS vector | FK to RAG document with cascade; unique document/ordinal; `VECTOR(768)`; HNSW cosine; GIN tsvector; scoped ordinal index |

Chunk rows preserve the SQLite chunk ID and document ID, source checksum at document scope, ordinal, content hash, page, heading, display source label, character offsets in JSON metadata, embedding model version, and indexed timestamp. Original files and user library metadata are not duplicated.

## Migrations and grants

`backend/app/rag/migrations/001_rag_schema.up.sql` creates pgvector and core tables/indexes. `002_runtime_grants.up.sql` initially grants runtime DML, and `003_limit_runtime_privileges.up.sql` removes migration-table access and broad default grants. The app applies missing migrations at startup using `DATABASE_MIGRATION_URL`; the service role uses `DATABASE_URL`. The runtime role can perform DML only on `embedding_model_versions`, `rag_documents`, `indexing_jobs`, and `document_chunks`.

Each migration has a paired `.down.sql`. A down migration that drops data must only be run after a verified backup. The app does not automatically roll back.

## Local database setup

PostgreSQL and pgvector were already present on the target machine; no system package was installed for Phase 3. The review environment uses a separate ignored project cluster and private socket so it cannot touch the machine's default PostgreSQL cluster. It listens on loopback only. `documind_app` has a generated local password in the ignored `.env`; the migration URL uses the private socket and a privileged migration role. Never print or commit `.env`.

The repository runtime validates database endpoints as loopback-only. The migration URL accepts only loopback or the dedicated ignored project socket. Do not expose PostgreSQL to a LAN or internet interface.

## Recovery and deletion

Before destructive schema changes, take a custom-format dump, restore it into a new isolated database, and validate both the migration table and synthetic row counts. Reindexing replaces document chunks in one PostgreSQL transaction after all embeddings have completed. A cancellation before commit keeps the previous committed chunk set. A document delete removes its `rag_documents` row and cascades through jobs/chunks, then removes SQLite metadata and the stored file.

Medical document metadata, extracted evidence, local Medical chunks, and indexing status are authoritative in runtime SQLite `documents.sqlite3`; PostgreSQL/pgvector is a derived projection. SQLite migration 007 adds Medical index/chunk and chat tables. Migration 008 (`medical_recovery_scheduler` and `medical_recovery_owner_cursors`) persists projection-recovery continuation; its paired down migration removes only those recovery tables/index and its migration ledger entry. Recovery candidates are selected deterministically by owner and document ID, one round-robin candidate at a time, and the cursor transaction is committed before PostgreSQL validation. The global maximum is 100 candidates per startup run. Projection reads remain batched per owner, and failed validation leaves SQLite's index state unchanged.

Migration 009 (`009_durable_document_deletion`) adds nullable pending-deletion state and retry metadata to the existing `medical_documents` row. That row retains its owner, record, document ID, and storage key until a later approved cleanup protocol finalizes it. Separate `medical_deletion_scheduler` and `medical_deletion_owner_cursors` tables reserve bounded, fair deletion-recovery candidates; they do not share or modify migration 008 cursors. `deletion_requested_at` is immutable after acceptance, retry error codes are constrained to a finite safe set, and SQLite migration transactions make the schema upgrade atomic. Existing records and messages receive context epoch zero. A record-wide context epoch and per-message `context_epoch` provide repository foundations for excluding pre-deletion turns from future model context while preserving visible history.

Migration 009 is the durable schema for the integrated deletion protocol. Routes accept intent through the deletion service, startup performs one bounded recovery pass, and repository content access excludes pending documents. Medical chat uses epoch-filtered history and transactional epoch/source validation before persistence. Existing records and committed historical messages remain preserved. The paired downgrade remains guarded: it refuses pending deletion or any record/message epoch greater than zero. It uses SQLite `DROP COLUMN`, so SQLite 3.35 or later is required. Older binaries must not run against a version-9 database.

The integrated deletion endpoints return 204 only after application-side cleanup finishes, 202 while accepted cleanup remains pending, 404 for unknown/foreign resources, and safe failure/conflict responses. Without a configured projection cleanup dependency, accepted deletion stays pending; the service does not skip PostgreSQL projection cleanup. This is retryable application-level deletion, not secure physical erasure, retention enforcement, or remediation of either unresolved historical privacy incident.

The projection-recovery scheduler is durable across process restarts but is not a distributed lease: the supported runtime is a single backend process per `DATA_DIR`. Projection recovery is startup-only, so a transient PostgreSQL outage is retried on a later service restart rather than by a periodic worker. A single large owner may require multiple startups to cover more than 100 documents.

### Phase 6.6.3-C2/C3/C4 deletion orchestration (integrated)

The service is connected to application startup, document/prescription DELETE routes, and Medical UI retry/status actions. It requires projection cleanup and an explicit operation coordinator; a missing projection is idempotent, but unavailable PostgreSQL cleanup leaves intent pending. A delete request first commits C1's owner/record-scoped pending intent and context-epoch increment. No external side effect occurs if that transaction fails. Once accepted, cleanup order is: operation registry cancels and drains affected Medical work; the existing Medical indexer removes the owner-scoped RAG projection; SQLite checks metadata references to the persisted storage key; the file helper validates the stored key and opens root/owner components without following symlinks before unlink; then C1 atomically cascades SQLite document metadata. No SQLite write transaction remains open across awaited coordination or PostgreSQL operations. Historical conversation rows are preserved.

Incomplete/failed/timed-out coordination prevents both PostgreSQL and file cleanup. PostgreSQL errors or uncertain outcomes leave the intent pending and prevent file unlink. Unsafe paths and shared references return a safe blocked outcome and preserve the intent. File cleanup tolerates absence, but rejects traversal, symlink aliases, non-regular files and unlink failures. A later finalization failure is replayable: projection deletion and missing-file handling are idempotent. Public/internal outcomes contain only fixed dispositions and safe error codes; exception strings, storage paths, credentials and Medical text are not persisted. Failed attempts use delays of 5, 15, 30, 60, 120, 300, 600, 1800, then 3600 seconds (capped); explicit owner-authorized retry can bypass the scheduling delay. No continuous retry worker is started.

Recovery uses the separate C1 deletion scheduler/cursors, selects at most 100 candidates in one startup pass, commits cursor progress before cleanup, and continues after individual candidate failure. Pending documents are excluded independently of recovery selection from SQLite content reads, indexing/retry, chunk persistence, projection recovery, retrieval, summary and inference. In-process coordination is per service instance and document; it does not provide distributed or cross-process locking. The unique `storage_key` and pre-unlink reference check protect application-managed references, but do not claim safety against another local actor concurrently changing the database or storage tree. This protocol is not proof of secure physical erasure, retention compliance, or remediation of either unresolved historical privacy incident.

## Why SQLite remains authoritative

Phase 2 already stores page/section extraction and stable chunk IDs in SQLite. Copying all of that into a second database would create two authoritative document catalogs and require a reconciliation protocol. The Phase 3 projection contains only the minimum state necessary for vector and keyword retrieval. A future metadata migration needs its own approved plan, backup, checksums, duplicate-ID handling, and rollback test.

## Medical deletion and recovery (migration 009)

Migration `009_durable_document_deletion` adds durable Medical deletion state and retry metadata, a Medical context epoch used to reject stale chat persistence, and fair bounded recovery cursors. Migration 008 remains unchanged. Deletion intent and epoch advancement commit before cross-store cleanup; pending sources are excluded while their PostgreSQL projection, storage object, and SQLite-derived rows are cleaned. Final row removal occurs only after required cleanup succeeds. The down migration is guarded and must be tested only against disposable synthetic databases. Fresh disposable PostgreSQL verification passed 14 integration cases; see the consolidated sprint report. This is application-level deletion, not proof of physical erasure.
