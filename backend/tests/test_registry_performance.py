"""Isolated in-process dispatch timing; does not call Ollama or a database."""

import asyncio
import statistics
import time

import pytest
from pydantic import BaseModel

from app.agent_runtime.contracts import ExecutionBudget, ExecutionContext, ModelConfiguration, UsageAccounting
from app.agent_runtime.registry import default_agent_registry
from app.agent_runtime.runtime import current_execution_context
from app.agent_runtime.tool_registry import ToolDefinition, ToolRegistry


class Input(BaseModel):
    document_ids: list[str]
    query: str


class Output(BaseModel):
    status: str


@pytest.mark.asyncio
async def test_registry_resolution_and_in_process_tool_dispatch_overhead():
    context = ExecutionContext(
        request_id="synthetic-performance", owner_id="synthetic-owner", assistant_domain="document",
        workflow_id="document.agentic", conversation_id=None, active_branch_id=None,
        response_message_id=None, authorized_source_scope=("synthetic-doc",),
        runtime_identity="synthetic-performance-runtime",
        model=ModelConfiguration("synthetic", "synthetic-embedding", 1024, 128, False),
        budget=ExecutionBudget(time.monotonic() + 30, 1024, 896, 128, 1, 1000, 1000, 100),
        cancellation=asyncio.Event(), usage=UsageAccounting(), events=asyncio.Queue(), session_token="synthetic-session",
    )

    async def handler(_payload: Input, _scope: tuple[str, ...]) -> Output:
        return Output(status="ok")

    agents = default_agent_registry()
    registry = ToolRegistry((ToolDefinition(
        tool_id="hybrid_search", name="Hybrid search", description="Synthetic no-I/O handler.",
        input_schema=Input, output_schema=Output, handler=handler, allowed_assistants=("document",),
        required_capabilities=("selected_documents",), data_access="selected_document_read",
        side_effect="none", timeout_seconds=5, cancellation_supported=True,
        counts_as_retrieval=False, counts_as_tool_call=True,
    ),), agents, lambda _context: True)

    resolution_samples = []
    for _ in range(500):
        start = time.perf_counter_ns()
        agents.resolve("document", "document.agentic")
        resolution_samples.append((time.perf_counter_ns() - start) / 1_000)

    token = current_execution_context.set(context)
    dispatch_samples = []
    try:
        for _ in range(100):
            start = time.perf_counter_ns()
            await registry.execute("hybrid_search", {"document_ids": ["synthetic-doc"], "query": "synthetic"})
            dispatch_samples.append((time.perf_counter_ns() - start) / 1_000_000)
    finally:
        current_execution_context.reset(token)

    def p95(samples: list[float]) -> float:
        return sorted(samples)[int(0.95 * (len(samples) - 1))]

    print(
        "registry_overhead_us="
        f"resolve_median:{statistics.median(resolution_samples):.2f},resolve_p95:{p95(resolution_samples):.2f},"
        f"tool_dispatch_median_ms:{statistics.median(dispatch_samples):.3f},tool_dispatch_p95_ms:{p95(dispatch_samples):.3f}"
    )
    assert len(dispatch_samples) == 100
    assert context.usage.tool_calls == 100
