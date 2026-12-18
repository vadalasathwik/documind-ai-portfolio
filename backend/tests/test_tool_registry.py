import asyncio
import time
from typing import Any

import pytest
from pydantic import BaseModel, Field

from app.agent_runtime.contracts import ExecutionBudget, ExecutionContext, ModelConfiguration, UsageAccounting
from app.agent_runtime.registry import default_agent_registry
from app.agent_runtime.runtime import current_execution_context
from app.agent_runtime.tool_registry import ToolDefinition, ToolRegistry
from app.rag.errors import RagError


class ToolInput(BaseModel):
    document_ids: list[str] = Field(min_length=1, max_length=20)
    query: str = Field(min_length=1, max_length=50)


class ToolOutput(BaseModel):
    status: str


def make_context(*, assistant: str = "document", scope: tuple[str, ...] = ("synthetic-doc",),
                 max_tools: int = 2, max_retrievals: int = 2) -> ExecutionContext:
    return ExecutionContext(
        request_id="synthetic-request", owner_id="synthetic-owner", assistant_domain=assistant, workflow_id="document.agentic",  # type: ignore[arg-type]
        conversation_id=None, active_branch_id=None, response_message_id=None,
        authorized_source_scope=scope, runtime_identity="synthetic-test-runtime",
        model=ModelConfiguration("synthetic-model", "synthetic-embedding", 1024, 128, False),
        budget=ExecutionBudget(time.monotonic() + 2, 1024, 896, 128, 2, max_tools, max_retrievals, 100),
        cancellation=asyncio.Event(), usage=UsageAccounting(), events=asyncio.Queue(), session_token="synthetic-session",
    )


def make_registry(handler: Any, *, timeout: float = 1, session_valid: Any = None,
                  counts_as_retrieval: bool = False) -> ToolRegistry:
    definition = ToolDefinition(
        tool_id="hybrid_search", name="Hybrid search", description="Synthetic scoped search.",
        input_schema=ToolInput, output_schema=ToolOutput, handler=handler, allowed_assistants=("document",),
        required_capabilities=("selected_documents",), data_access="selected_document_read", side_effect="none",
        timeout_seconds=timeout, cancellation_supported=True, counts_as_retrieval=counts_as_retrieval,
        counts_as_tool_call=True,
    )
    return ToolRegistry((definition,), default_agent_registry(), session_valid or (lambda _context: True))


@pytest.mark.asyncio
async def test_tool_registry_validates_scope_schema_and_accounts_once():
    async def handler(payload: ToolInput, _scope: tuple[str, ...]) -> ToolOutput:
        payload.model_dump()
        return ToolOutput(status="ok")

    context = make_context()
    tool_context = context
    registry = make_registry(handler)
    token = current_execution_context.set(context)
    try:
        with pytest.raises(RagError, match="outside the current selection"):
            await registry.execute("hybrid_search", {"document_ids": ["other-owner-doc"], "query": "test"})
        with pytest.raises(RagError, match="input did not match"):
            await registry.execute("hybrid_search", {"document_ids": ["synthetic-doc"], "query": ""})
        result = await registry.execute("hybrid_search", {"document_ids": ["synthetic-doc"], "query": "test"})
    finally:
        current_execution_context.reset(token)
    assert result == {"status": "ok"}
    assert tool_context.usage.tool_calls == 1


@pytest.mark.asyncio
async def test_tool_registry_denies_wrong_assistant_revoked_session_and_unknown_tools():
    async def handler(_payload: ToolInput, _scope: tuple[str, ...]) -> ToolOutput:
        return ToolOutput(status="ok")

    registry = make_registry(handler)
    context = make_context(assistant="general", scope=())
    token = current_execution_context.set(context)
    try:
        with pytest.raises(RagError, match="not available"):
            await registry.execute("run_shell", {})
        with pytest.raises(RagError, match="not permitted"):
            await registry.execute("hybrid_search", {"document_ids": ["synthetic-doc"], "query": "test"})
    finally:
        current_execution_context.reset(token)

    context = make_context()
    revoked = make_registry(handler, session_valid=lambda _context: False)
    token = current_execution_context.set(context)
    try:
        with pytest.raises(RagError, match="session ended"):
            await revoked.execute("hybrid_search", {"document_ids": ["synthetic-doc"], "query": "test"})
    finally:
        current_execution_context.reset(token)


@pytest.mark.asyncio
async def test_tool_registry_enforces_cancellation_timeout_output_and_budgets():
    async def slow(_payload: ToolInput, _scope: tuple[str, ...]) -> ToolOutput:
        await asyncio.sleep(1)
        return ToolOutput(status="late")

    context = make_context()
    registry = make_registry(slow, timeout=0.01)
    token = current_execution_context.set(context)
    try:
        with pytest.raises(RagError, match="time limit"):
            await registry.execute("hybrid_search", {"document_ids": ["synthetic-doc"], "query": "test"})
    finally:
        current_execution_context.reset(token)

    context = make_context(max_tools=0)
    token = current_execution_context.set(context)
    try:
        with pytest.raises(RagError, match="tool execution limit"):
            await make_registry(slow).execute("hybrid_search", {"document_ids": ["synthetic-doc"], "query": "test"})
    finally:
        current_execution_context.reset(token)

    async def malformed(_payload: ToolInput, _scope: tuple[str, ...]) -> BaseModel:
        return BaseModel()

    context = make_context()
    token = current_execution_context.set(context)
    try:
        with pytest.raises(RagError, match="could not complete safely"):
            await make_registry(malformed).execute("hybrid_search", {"document_ids": ["synthetic-doc"], "query": "test"})
    finally:
        current_execution_context.reset(token)


@pytest.mark.asyncio
async def test_tool_registry_does_not_double_count_retrieval_operations():
    async def handler(_payload: ToolInput, _scope: tuple[str, ...]) -> ToolOutput:
        context = current_execution_context.get()
        assert context is not None
        context.usage.retrieval_operations += 1  # RetrievalService owns this counter.
        return ToolOutput(status="ok")

    context = make_context()
    token = current_execution_context.set(context)
    try:
        await make_registry(handler, counts_as_retrieval=True).execute(
            "hybrid_search", {"document_ids": ["synthetic-doc"], "query": "test"},
        )
    finally:
        current_execution_context.reset(token)
    assert context.usage.tool_calls == 1
    assert context.usage.retrieval_operations == 1


def test_tool_registry_rejects_duplicate_definitions():
    async def handler(_payload: ToolInput, _scope: tuple[str, ...]) -> ToolOutput:
        return ToolOutput(status="ok")

    definition = make_registry(handler).get("hybrid_search")
    with pytest.raises(ValueError, match="Duplicate tool"):
        ToolRegistry((definition, definition), default_agent_registry(), lambda _context: True)


@pytest.mark.asyncio
async def test_tool_registry_propagates_midflight_cancellation_and_rejects_exhausted_retrieval_budget():
    started = asyncio.Event()

    async def slow(_payload: ToolInput, _scope: tuple[str, ...]) -> ToolOutput:
        started.set()
        await asyncio.sleep(1)
        return ToolOutput(status="late")

    context = make_context()
    token = current_execution_context.set(context)
    try:
        task = asyncio.create_task(make_registry(slow).execute(
            "hybrid_search", {"document_ids": ["synthetic-doc"], "query": "test"},
        ))
        await started.wait()
        context.cancellation.set()
        with pytest.raises(RagError, match="cancelled"):
            await task
    finally:
        current_execution_context.reset(token)

    async def no_op(_payload: ToolInput, _scope: tuple[str, ...]) -> ToolOutput:
        return ToolOutput(status="ok")

    context = make_context(max_retrievals=0)
    token = current_execution_context.set(context)
    try:
        with pytest.raises(RagError, match="retrieval limit"):
            await make_registry(no_op, counts_as_retrieval=True).execute(
                "hybrid_search", {"document_ids": ["synthetic-doc"], "query": "test"},
            )
    finally:
        current_execution_context.reset(token)


@pytest.mark.asyncio
async def test_tool_registry_revalidates_session_after_handler_before_returning_result():
    session = {"valid": True}

    async def handler(_payload: ToolInput, _scope: tuple[str, ...]) -> ToolOutput:
        session["valid"] = False
        return ToolOutput(status="synthetic private result")

    context = make_context()
    token = current_execution_context.set(context)
    try:
        registry = make_registry(handler, session_valid=lambda _context: session["valid"])
        with pytest.raises(RagError, match="session ended"):
            await registry.execute("hybrid_search", {"document_ids": ["synthetic-doc"], "query": "test"})
    finally:
        current_execution_context.reset(token)
