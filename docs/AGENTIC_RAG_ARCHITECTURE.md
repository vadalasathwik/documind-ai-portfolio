> Historical Phase 4 design notes follow. For the current implementation and scoped acceptance results, see the README and the final evaluation section in TESTING.md.

# Phase 4 Agentic RAG architecture

Phase 4 adds an opt-in, single-agent LangGraph workflow to the existing local RAG service. Standard RAG remains the default and continues to use its existing route and answer path. Agent execution uses only in-memory state; the graph is compiled without a checkpointer and does not persist prompts, intermediate state, or traces.

```mermaid
flowchart TD
  A[Request validation] -->|valid| B[Intent classification]
  A -->|invalid| E[Safe error response]
  B --> C[Workflow routing]
  C --> D[Retrieval planning]
  D --> F[Scoped retrieval]
  F --> G[Evidence assessment]
  G -->|weak and retries remain| H[Query reformulation]
  H --> F
  G -->|insufficient after limit| I[Insufficient evidence]
  G -->|question and sufficient| J[Grounded answer generation]
  G -->|summary, comparison, extraction| K[Allowlisted tool execution]
  K --> J
  J --> L[Deterministic citation validation]
  L --> M[Local-model claim-support assessment]
  M -->|at most one repair| N[Final response construction]
  I --> N
```

The implemented graph and transitions live in `backend/app/rag/agentic.py`; `backend/app/rag/routes.py` selects it only when `mode="agentic"`. Each streamed activity event describes an operational node and never includes hidden reasoning. Token deltas use the same local `ChatService` and its inference semaphore as Standard RAG.

## State and limits

`AgentState` includes request/conversation/branch IDs, original question and history, explicitly selected document IDs, runtime identity, retrieval preferences, intent, active query, reformulations, passages and evidence references, tool plan and results, retry and model-call counts, draft, citation and support assessments, response, cancellation/error state, and timing counters. This state exists only during a request.

Limits are enforced in the service: 20 selected document IDs, 2 query reformulations, 8 approved tool operations, LangGraph recursion limit 16, 180-second wall deadline (also bounded by configured Ollama timeout), existing 4096-token context and 1024-token generation settings, and the configured shared inference concurrency semaphore. Retrieval calls have a 25–30 second per-operation timeout.

## Inference and trust boundaries

Intent selection and tool planning are application-side validated decisions. Qwen does not receive executable Python functions. If Qwen native tool calls are enabled by Ollama, their proposed name/arguments remain untrusted input and must still pass the registry. Retrieved passages are quoted as untrusted evidence. SQL, shell, arbitrary paths, and external network tools do not exist in the registry.

Citation IDs are checked deterministically against included evidence. Claim support is a separate probabilistic local-model assessment; a failed or unavailable assessment is reported as such and never relabeled as verified. One supported-answer repair attempt is permitted, after which citations are checked again by the existing answer validator.

## Known limits

At the historical Phase 4 checkpoint, the graph and tool registry were covered by deterministic unit tests. The live app's mode selector and SSE timeline are wired, but the UI has not yet completed an isolated browser run in this checkpoint. The 30-case fixture suite reports retrieval behavior only; it does not claim human-judged answer correctness. PostgreSQL integration and a complete 30-case real-model comparison remain pending.
