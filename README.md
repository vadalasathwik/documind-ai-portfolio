# DocuMind AI

A local-first AI engineering platform for streaming chat and source-grounded document question answering. Built with Next.js, FastAPI, Ollama, SQLite and PostgreSQL/pgvector.

**Technical demo video** — link to be added after recording.

## Engineering highlights

- PDF text extraction with PyMuPDF and page provenance, plus DOCX and UTF-8 text extraction.
- Bounded, overlapping chunks (default target 512, overlap 64, approximate tokens), stable IDs and source metadata.
- Local Nomic embeddings (768 dimensions), cosine search with pgvector HNSW and PostgreSQL full-text search with GIN.
- Reciprocal Rank Fusion (default k=60), deduplication and budgeted evidence prompts for local Qwen.
- Typed, request-scoped LangGraph execution, bounded reformulation, evidence checks and allowlisted operations.
- SSE responses, cancellation, resource limits, persisted conversation branches and source citations.
- Authenticated owner-scoped access, PostgreSQL row-level security and durable Medical deletion coordination.

## Screenshots

![Synthetic document evidence panel](assets/document-evidence-panel.png)

![Synthetic document answer and telemetry](assets/document-assistant-live-synthetic-2026-12-12.png)

Historical synthetic UI captures from the original implementation.

## System architecture

```mermaid
flowchart LR
  U[Browser] --> F[Next.js]
  F -->|REST / SSE| A[FastAPI]
  A --> R[Authenticated execution runtime]
  R --> C[Chat and RAG workflows]
  C --> O[Local Ollama]
  C --> S[(SQLite metadata and conversations)]
  C --> P[(PostgreSQL / pgvector)]
```

## Document ingestion

```mermaid
flowchart LR
  U[Validated upload] --> X[Local text extraction]
  X --> M[Page and section provenance]
  M --> C[Bounded overlapping chunks]
  C --> S[(SQLite source metadata and chunks)]
  S --> I[Authorized indexing job]
  I --> N[Nomic /api/embed]
  N --> P[(PostgreSQL vector and text projection)]
```

Original files remain in local storage. Indexing is a separate bounded job; SQLite holds authoritative source metadata and PostgreSQL holds the retrieval projection. Image-only PDFs require OCR, which is unsupported.

## Hybrid retrieval

```mermaid
flowchart TD
  Q[Question and selected document IDs] --> V[Validate owner and scope]
  V --> E[Nomic query embedding]
  E --> S[Cosine vector search]
  V --> K[PostgreSQL text search]
  S --> R[Reciprocal Rank Fusion]
  K --> R
  R --> D[Deduplicate and select top K]
  D --> B[Budgeted evidence with source labels]
  B --> G[Local Qwen generation]
  G --> C[Validate citation IDs]
```

Semantic-only and keyword-only retrieval are also supported. Citation IDs are checked against included evidence; this alone does not prove factual support.

## Agentic RAG

```mermaid
flowchart TD
  A[validate] -->|valid| B[classify]
  A -->|error| X[handle_error]
  B --> C[route] --> D[plan] --> E[retrieve] --> F[assess]
  F -->|reformulate| G[reformulate] --> E
  F -->|tools| H[execute_tools] --> I[generate]
  F -->|generate| I
  F -->|insufficient| J[insufficient]
  I --> K[verify] --> L[claim_support] --> M[finalize]
```

The request-scoped state tracks questions, selected sources, queries, evidence, tool results, draft and validation. Intent classification and reformulation use deterministic rules. The graph can stop for insufficient evidence or budget limits. Claim support uses a local model-assisted check and at most one repair attempt, which remains probabilistic.

### Eight allowlisted tools

`semantic_search`, `keyword_search`, `hybrid_search`, `get_document_metadata`, `get_document_section`, `summarize_document`, `compare_document_evidence`, `validate_citations`.

Summary, section and comparison operations reuse scoped retrieval. Tools cannot execute arbitrary shell commands or access arbitrary paths.

### Standard versus Agentic

| Standard | Agentic |
| --- | --- |
| Single scoped retrieval and generation path | Bounded graph with intent, assessment and optional additional retrieval |
| Quick answer | Deep analysis |

Auto uses deterministic request and evidence signals to select a path. The graph is a single request-scoped workflow. Shared cross-agent memory and unrestricted autonomous agents are outside the implementation.

## Security and controlled execution

Server-side sessions establish identity. Document IDs are checked against the owner and request scope. PostgreSQL RLS is forced on document, chunk and indexing-job tables. The runtime limits concurrency, tokens, time and tool operations; cancellation closes upstream streaming work. Medical deletion uses durable cleanup state and context epochs to exclude deleted sources from future use. These controls require correctly configured runtime roles and isolation.

## Stack

Next.js, TypeScript, React, Tailwind CSS, FastAPI, Python, Pydantic, LangGraph, SQLite, PostgreSQL, pgvector, PyMuPDF, Ollama, Qwen and Nomic.

## Verification

Historical local acceptance results for the reviewed development checkpoint

- 452 backend tests passed, 14 opt-in skipped.
- 102 frontend tests passed.
- 14 PostgreSQL integration tests passed separately.
- 24/24 synthetic Medical evaluation cases passed, with 19/19 applicable semantic citation checks manually assessed.
- TypeScript, ESLint, production build and dependency checks passed.

These small synthetic evaluations do not establish clinical correctness or production security certification. See `backend/evals/`, `docs/TESTING.md` and the consolidated completion report for methodology and limitations.

## Setup and configuration

Use macOS, Python 3.15 or later as required by the backend manifest, Node.js 22 or later, PostgreSQL 17 with pgvector, and separately installed local Ollama models. Follow `docs/RUNTIME_ISOLATION.md` and `docs/PERSISTENT_SYNTHETIC_DEVELOPMENT.md` before provisioning anything. Never reuse personal data or credentials.

```bash
cd "/path/to/documind-ai-portfolio"
python3 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.lock.txt
(cd frontend && npm ci)
```

On macOS, install PostgreSQL 17 with pgvector and ensure its binaries are on PATH. Install Ollama and separately obtain the configured local models. The lifecycle helper uses a separate portfolio namespace and macOS Keychain. Ensure PostgreSQL 17’s bin directory is on PATH for the disposable integration runners. On a fresh authorized synthetic environment, first create the empty owner-only directories described in [the setup guide](docs/PERSISTENT_SYNTHETIC_DEVELOPMENT.md), then initialize once with `bash scripts/manage_persistent_synthetic_dev.sh init`. Then run in separate terminals

```bash
bash scripts/manage_persistent_synthetic_dev.sh run-backend review
bash scripts/manage_persistent_synthetic_dev.sh run-frontend
```

Frontend `127.0.0.1:3127`, backend `127.0.0.1:8127`, synthetic PostgreSQL `127.0.0.1:55460`. Stop with `bash scripts/manage_persistent_synthetic_dev.sh stop`. Ollama is a separately managed loopback service. Do not commit credentials, runtime data or uploads.

## Repository map

- `backend/app/agent_runtime/` — execution, policy, scheduling and streaming
- `backend/app/rag/` — indexing, search, fusion, routing and LangGraph
- `backend/app/documents/` — extraction, storage and chunking
- `backend/app/medical/` — gated synthetic Medical workflows
- `backend/tests/`, `backend/evals/` — tests and synthetic evaluation fixtures
- `frontend/` — application UI and browser tests
- `docs/`, `scripts/` — architecture, runtime isolation and lifecycle helpers

## AI-assisted development

Incremental implementation used scoped phase approvals, code review, deterministic regression tests and isolated synthetic integration checks. Live model evaluation was bounded and recorded separately from unit tests. Review source and evidence before accepting generated changes.

## Limitations

Medical is synthetic-development-only, clinically unvalidated and unsuitable for real medical records or clinical use. Both historical privacy incidents remain unresolved with impact unknown. Finance is a preview. OCR, Medical Agentic RAG, shared cross-agent memory and monetary cost accounting are not implemented. Local persistence is not encrypted at rest. Semantic model assessments are probabilistic. This project is not production security certified.

## Publication and attribution

DocuMind AI is distributed under the [MIT License](LICENSE), copyright 2026 Sathwik Vadala. Third-party packages retain their respective licenses and notices. See [third-party attribution](THIRD_PARTY_NOTICES.md).
