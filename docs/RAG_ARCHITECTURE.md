> Historical Phase 3 design notes follow. Current Document Assistant supports Auto, Quick answer and Deep analysis; see the README for the current request path.

# Phase 3 RAG architecture

Phase 4 adds an opt-in Agentic RAG path. Standard retrieval and answer behavior remain the default. See [Agentic RAG graph](AGENTIC_RAG_ARCHITECTURE.md), [workflow nodes](LANGGRAPH_WORKFLOWS.md), and tool constraints.

## Request path

`/document-chat` is the opt-in Document Chat workspace. It lists extracted documents, but does not index them automatically. A user selects one or more documents, explicitly indexes them, and asks a question. Every retrieval request contains the selected document IDs; the backend validates each ID against the local SQLite catalog and extraction status before issuing scoped PostgreSQL queries.

```mermaid
flowchart LR
  UI[Document Chat and Retrieval Playground] --> API[FastAPI RAG routes]
  API --> DOC[SQLite document catalog and extracted chunks]
  API --> IDX[Bounded indexing worker]
  IDX --> EMB[Ollama /api/embed]
  EMB --> PG[(PostgreSQL + pgvector)]
  API --> RET[Semantic, keyword, or RRF hybrid]
  RET --> CTX[Evidence context builder]
  CTX --> Q[Local Qwen /api/chat]
  Q --> VAL[Citation ID validation]
  VAL --> SSE[Provisional stream and final evidence metadata]
  SSE --> UI
```

## Source of truth

SQLite remains authoritative for document identity, filename, checksum, extraction state, extracted text, and stable chunk IDs. PostgreSQL stores only an index projection: document ID/checksum/index state, embedding model version, job state, and vectors with source metadata. The schema deliberately does not copy the document catalog or original file. There is no migration/import of existing SQLite data in Phase 3. This avoids conflicting copies of personal metadata.

PostgreSQL migrations are versioned SQL with paired down scripts. The migration connection uses a private project socket or loopback connection and is separate from the runtime `documind_app` role. Runtime grants are limited to the four RAG data tables; it cannot read the migration table. Back up the project database before applying a destructive down migration:

```bash
pg_dump --format=custom --file=documind-rag.backup "$DATABASE_URL"
```

Restore into an isolated database and verify schema plus rows before changing the active database. `rollback_latest()` is an operator utility; the app never rolls back automatically.

## Explicit indexing lifecycle

Extraction status remains independent from retrieval-index status. A user can opt in per document after extraction succeeds. The bounded worker loads stored SQLite chunks, adds Nomic's `search_document: ` prefix, embeds batches with truncation disabled, stores model digest and 768-dimensional vectors, and atomically replaces the prior chunk set after all batches succeed. Duplicate requests reuse an active job or return the existing ready state. Reindexing checks the current source checksum and model version. A document with failed, queued, stale, or missing vectors cannot be searched as ready.

Cancellation is checked between embedding batches and again inside the replacement transaction. A cancelled or failed reindex retains the previous committed index until a replacement commits, while its status prevents the new request from treating it as fresh. Deleting a document removes its PostgreSQL index projection first and then deletes the SQLite record, extracted rows, and stored file; PostgreSQL foreign keys cascade jobs and chunks.

## Retrieval strategies

- **Semantic:** embed the question with `search_query: ` and order scoped vectors by pgvector cosine distance. The configured similarity floor is an initial tuning value, not an answer-confidence score.
- **Keyword:** PostgreSQL `websearch_to_tsquery('simple', ...)` over a generated `tsvector`, with an exact case-insensitive substring signal to help preserve identifiers. The `simple` configuration does not stem words or provide language-specific morphology; punctuation and tokenization affect matching.
- **Hybrid:** fetch up to ten candidates through each path and combine 1-based ranks using reciprocal-rank fusion `1 / (k + rank)`, initially `k=60`. Exact/score tie breakers are deterministic. Duplicate and long substring-overlap passages are dropped before top-K selection.

Initial defaults are 10 semantic candidates, 10 keyword candidates, top-K 4, similarity floor 0.15, and a 2300-byte evidence budget. They require tuning against representative, user-approved corpora. No reranker is present.

## Evidence and answer contract

The context builder reserves configured generation capacity (1024 tokens by default), uses a conservative UTF-8 byte count rather than pretending to have tokenizer counts, retains recent complete history pairs within a smaller share of the budget, and packs only selected top-K passages that fit. Each prompt block carries a citation label, filename, page/section label, and an untrusted-data delimiter. The response reports retrieved candidates, included/excluded state and reason, estimated input usage, and provider token counters separately.

Qwen streams are provisional. The UI replaces the streamed text with the final response after the backend validates every citation label against passages actually included in the prompt. If no evidence fits, a fixed insufficient-evidence response is returned without generation. If there are evidence passages but the answer has no valid citation IDs, the backend returns a safe validation fallback. Citation validity confirms references resolve; it does not prove a claim is semantically supported.

Prompt instructions explicitly mark history and document passages as untrusted and tell the model to ignore embedded instructions. This is defense in depth, not a proof against prompt injection. The model receives only user-selected document chunks and the current active history sent by the UI.

## Local-only operation and current limits

All app services bind to loopback. Embeddings and answers are requested from the configured local Ollama instance; no hosted model or analytics endpoint is used. Telemetry contains timing/counter data only; query text, source text, embeddings, and answers are not written to application logs by default. PostgreSQL credentials are read from ignored `.env`; `data/`, database clusters, uploads, and build output are ignored by Git.

This is a single-user local application. It does not isolate one OS user from another, encrypt the database, authenticate browser requests, OCR images, or semantically verify answer claims. SQLite remains the file metadata boundary, so no personal library migration is part of this release. Document-chat turns remain browser-session memory only; Phase 3 does not add persistent chat history.
