# Shared Agent Runtime Architecture

**Status:** Phase 5.3 implementation and acceptance verification complete on `codex/phase5-agent-platform`. Phase 5.2 General and Document behavior remains the compatibility baseline.

## Request lifecycle

```text
authenticated session
  → server-resolved AgentDefinition
  → approved workflow ID
  → immutable owner/conversation/source ExecutionContext
  → shared chat/provider services and (Document only) ToolRegistry
  → validated response, persistence, and safe operational events
```

Routes choose fixed workflow IDs from their server-owned route and validated request mode. They do not accept an assistant workflow identifier or owner identifier from the model. `ExecutionRuntime.create_context` resolves the assistant and workflow together before execution, constructs an immutable context with the workflow ID, authenticated owner, runtime identity, selected document scope, deadline, cancellation event, and request budgets. `ExecutionRuntime.stream` rechecks that the assistant/workflow pairing is allowed and that the session remains valid.

## Assistant definitions

`backend/app/agent_runtime/registry.py` contains frozen `AgentDefinition` records and an immutable `AgentRegistry`. Startup consistency checks ensure that registered workflows belong to an enabled definition and that the direct General workflow exists.

| ID | State | Workflows | Modes | Data boundary |
|---|---|---|---|---|
| `general` | Enabled | `general.direct` | Direct | Owner-scoped conversation and local prompt |
| `document` | Enabled when RAG services are configured | `document.standard`, `document.agentic`, `document.auto` | Standard, Agentic, Auto | Exact owner-scoped selected document IDs |
| `medical` | Preview | None executable | None | Medical workflows unavailable |
| `financial` | Preview | None executable | None | Financial workflows unavailable |

The public `GET /api/assistants` response contains only ID, name, short description, enabled/preview status, and execution modes. It does not expose system instruction IDs, tool policy, handlers, credentials, or internal workflow details. Existing Home cards remain the UI source for the four product worlds; Medical and Financial continue to be previews.

## Workflow resolution

General requests use `GeneralAssistantWorkflow` and the existing `ChatService` direct inference path. They do not run LangGraph or a classification model call. Document requests map the existing user answer mode to one of the three server-registered adapters. Standard and Auto keep the existing `RagChatService`; Agentic keeps the existing bounded `AgenticRagService` graph. No retrieval implementation is duplicated.

The Agentic graph's intent planner and retrieval routing are deterministic server operations. It currently does not ask the LLM to select a registered tool. Every graph evidence operation nevertheless goes through the same ToolRegistry so a future model-proposed operation cannot bypass the authorization boundary.

## Trusted context and accounting

`ExecutionContext` is created only after session validation. It carries the workflow ID, assistant domain, owner ID, exact selected-document scope, request/runtime IDs, cancellation event, monotonic deadline, model configuration, and model/tool/retrieval budgets. ContextVars make this context available only while the shared executor is advancing the workflow. The model never supplies or mutates these fields.

`UsageAccounting` counts tool invocations once in the registry. Existing `RetrievalService` remains the owner of retrieval-operation accounting, avoiding duplicate increments when a registered tool delegates to retrieval. Model calls continue to be counted by `ChatService` and its provider response counters. Missing provider counters remain null.

## Error handling and cancellation

Unknown, disabled, and preview assistants cannot resolve. Unsupported assistant/workflow pairs fail before model execution. Tool input and output schema errors become stable, safe `RagError` responses. Tool timeouts, cancellation, revoked sessions, owner/scope violations, and exhausted budgets stop the operation; no raw tool arguments or exception content are sent to browser events. LangGraph's existing step/reformulation/tool limits and deadline remain in force.

The registry is initialized in process from source definitions. It does not load plugins, remote policy, or executable configuration. No database migration is added; workflow state remains request-scoped and LangGraph has no checkpointer.

## Phase 5.4 resource admission

One `ResourceController` is created at application startup and injected into the execution runtime, chat service, document processing and embedding provider. Workflow leases cap active workflows per owner; inference leases share one active Ollama call across generation and Nomic embeddings. Both schedulers use bounded per-owner and global queues, round-robin owner promotion, deadlines and cancellation. `ChatService` reserves per-call input/output and cumulative workflow capacity before every provider call, then reconciles provider-reported counters when available. Background summaries use the same model queue and their own bounded model-call/token budget. The UTC-day user quota is persisted in the runtime-scoped conversation SQLite database by migration 002. Startup conservatively marks prior-process admitted work interrupted. Only one backend process per runtime database is supported; schedulers remain process-local.

## Extension guide

Future assistant definitions must be added as frozen typed source definitions, with an explicit preview/enabled state, workflow IDs, input/output capabilities, data-domain boundary, prompt configuration reference, model requirements, and policy references. A future assistant must not become executable until its owner-scoped repositories, authorization boundaries, safety policy, workflow tests, and separate phase approval exist. Do not register Health/Medical or Finance/Financial workflows in this phase.

See Agent Registry Architecture, [Tool Registry Architecture](TOOL_REGISTRY_ARCHITECTURE.md), and Tool Execution Security.
