# LangGraph workflows

DocuMind compiles one `StateGraph[AgentState]` per application instance and runs one graph per Agentic RAG request. It has no checkpointer. The compiled graph is local and request-scoped state is released when the stream ends or is cancelled.

| Node | Responsibility | Next step |
|---|---|---|
| `validate` | Validate non-empty question, count, and selected-document scope | classify or safe error |
| `classify` | Deterministic question, summary, comparison, or extraction intent | route |
| `route` | Record selected workflow intent | plan |
| `plan` | Choose only registry operation names and bounded arguments | retrieve |
| `retrieve` | Call existing retrieval service inside selected IDs | assess |
| `assess` | Apply a conservative evidence-present/relevance check | reformulate, tools, generate, or insufficient |
| `reformulate` | Remove generic words or try a short bounded alternate query | retrieve |
| `execute_tools` | Validate and execute approved operations | generate |
| `generate` | Build evidence context and stream grounded Qwen answer | verify |
| `verify` | Deterministically validate citation IDs | claim support |
| `claim_support` | Ask the local model to assess claim support; allow one repair attempt | finalize |
| `insufficient` | Return the existing honest no-evidence response | end |
| `handle_error` | Emit a sanitized validation error | end |
| `finalize` | Build response and attach workflow telemetry | end |

The graph's custom stream includes only progress, answer token deltas, terminal response, or sanitized error. Client disconnect cancellation propagates through the async generator to the local inference call. The event panel does not display model chain-of-thought.

Intent classification is deliberately deterministic for predictable routing. The current routing is based on phrases such as “compare,” “summarize,” and “extract”; ambiguous requests default to question answering. This does not require an extra model call. Claim-support checks are model-assisted and explicitly marked probabilistic.
