# Tool Registry Architecture

## Registered capabilities

`backend/app/agent_runtime/tool_registry.py` contains immutable `ToolDefinition` entries and `ToolRegistry`. The existing retrieval and document-metadata handlers stay in `backend/app/rag/agentic.py`; the registry wraps them instead of replacing them.

| Tool ID | Operation | Assistant | Data classification | Side effects |
|---|---|---|---|---|
| `semantic_search` | Semantic retrieval | Document | Selected document read | None |
| `keyword_search` | Keyword retrieval | Document | Selected document read | None |
| `hybrid_search` | Combined retrieval | Document | Selected document read | None |
| `get_document_metadata` | Safe selected-document metadata | Document | Selected document read | None |
| `get_document_section` | Bounded section evidence retrieval | Document | Selected document read | None |
| `summarize_document` | Bounded evidence retrieval for summaries | Document | Selected document read | None |
| `compare_document_evidence` | Bounded comparison evidence retrieval | Document | Selected document read | None |
| `validate_citations` | Deterministic citation-ID membership check | Document | Evidence validation | None |

The definitions specify Pydantic input/output schemas, handler, allowed assistant, required capability, timeout, cancellation support, and whether the handler performs retrieval. The existing `RetrievalService` owns retrieval-operation counters. The registry owns tool-call counters, so one tool invocation is not double-counted as a retrieval.

No SQL, shell, filesystem, arbitrary Python, unrestricted network, model-inference, or side-effecting tools are registered. General model inference is a direct runtime capability, not a recursive tool.

## Execution lifecycle

```text
resolve ID → require authenticated ExecutionContext → check assistant permission
→ check live session, deadline, cancellation, budgets → validate input
→ intersect with immutable selected-document scope → run bounded handler
→ check session again → validate output → emit safe lifecycle metadata
```

The tool catalog is frozen after application initialization. An unknown tool or unsupported assistant/tool pairing fails closed. Schema errors and handler errors are normalized without echoing arguments or exception details. Document IDs are always checked against the exact request scope and remain subject to repository owner checks.

## LangGraph relationship

The current LangGraph graph deterministically chooses evidence operations from validated intent and retrieval state. It does not issue another model call to select tools, and the LLM is not currently asked to choose tool IDs. Retrieval and planned evidence operations both dispatch through `ApprovedToolRegistry`, which delegates authorization and execution to the shared `ToolRegistry`. If future model-proposed calls are added, they must enter through this same dispatcher and must not supply trusted identity, document scope, policy, or budget fields.

See Tool Execution Security for enforcement and telemetry details.
