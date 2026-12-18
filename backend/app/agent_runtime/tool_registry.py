"""Typed tool catalog and centralized policy enforcement for agent workflows."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from .contracts import ExecutionContext
from .registry import AgentRegistry
from .runtime import current_execution_context


DataAccess = Literal["selected_document_read", "evidence_validation"]
SideEffect = Literal["none", "read_only"]
ToolHandler = Callable[[BaseModel, tuple[str, ...]], Awaitable[BaseModel]]
current_authorized_citation_ids: ContextVar[tuple[str, ...] | None] = ContextVar("documind_authorized_citation_ids", default=None)


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    tool_id: str
    name: str
    description: str
    input_schema: type[BaseModel]
    output_schema: type[BaseModel]
    handler: ToolHandler
    allowed_assistants: tuple[str, ...]
    required_capabilities: tuple[str, ...]
    data_access: DataAccess
    side_effect: SideEffect
    timeout_seconds: float
    cancellation_supported: bool
    counts_as_retrieval: bool
    counts_as_tool_call: bool


class ToolRegistry:
    """Frozen registry; all execution passes through one authorization gate."""

    def __init__(
        self,
        definitions: tuple[ToolDefinition, ...],
        agents: AgentRegistry,
        session_is_valid: Callable[[ExecutionContext], bool],
    ) -> None:
        indexed: dict[str, ToolDefinition] = {}
        for definition in definitions:
            if definition.tool_id in indexed:
                raise ValueError(f"Duplicate tool definition: {definition.tool_id}")
            if not definition.allowed_assistants or definition.timeout_seconds <= 0:
                raise ValueError(f"Tool {definition.tool_id} has an invalid execution policy")
            for assistant in definition.allowed_assistants:
                agent = agents.resolve(assistant)
                if definition.tool_id not in agent.allowed_tool_ids:
                    raise ValueError(f"Assistant {assistant} is missing permission for {definition.tool_id}")
                if not set(definition.required_capabilities).issubset(set(agent.input_capabilities)):
                    raise ValueError(f"Assistant {assistant} is missing required capabilities for {definition.tool_id}")
            indexed[definition.tool_id] = definition
        self._definitions = MappingProxyType(indexed)
        self._agents = agents
        self._session_is_valid = session_is_valid

    @property
    def tool_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._definitions))

    def get(self, tool_id: str) -> ToolDefinition:
        definition = self._definitions.get(tool_id)
        if definition is None:
            from ..rag.errors import RagError
            raise RagError("tool_not_allowed", "The requested capability is not available.", 403)
        return definition

    async def execute(self, tool_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        from ..rag.errors import RagError
        definition = self.get(tool_id)
        context = current_execution_context.get()
        if context is None:
            raise RagError("authentication_required", "Sign in before using assistant capabilities.", 401)
        def reject(code: str, message: str, status: int) -> None:
            self._activity(context, definition, "rejected", error_category=code)
            raise RagError(code, message, status)

        if context.assistant_domain not in definition.allowed_assistants:
            reject("tool_not_allowed", "This assistant is not permitted to use the requested capability.", 403)
        try:
            self._agents.authorize_tool(context.assistant_domain, definition.tool_id)
        except Exception as exc:
            try:
                reject("tool_not_allowed", "This assistant is not permitted to use the requested capability.", 403)
            except RagError as error:
                raise error from exc
        if not context.owner_id or not context.runtime_identity or not self._session_is_valid(context):
            reject("session_expired", "Your session ended. Sign in again to continue.", 401)
        if context.cancellation.is_set():
            reject("tool_cancelled", "The assistant operation was cancelled.", 499)
        remaining = context.budget.deadline_monotonic - time.monotonic()
        if remaining <= 0:
            reject("execution_timeout", "The assistant operation exceeded its time limit.", 504)
        if definition.counts_as_tool_call and context.usage.tool_calls >= context.budget.max_tool_calls:
            reject("execution_budget_exceeded", "The assistant reached its tool execution limit.", 429)
        if definition.counts_as_retrieval and context.usage.retrieval_operations >= context.budget.max_retrieval_operations:
            reject("execution_budget_exceeded", "The assistant reached its retrieval limit.", 429)

        try:
            parsed = definition.input_schema.model_validate(arguments)
        except ValidationError as exc:
            try:
                reject("invalid_tool_input", "The requested capability input did not match its schema.", 422)
            except RagError as error:
                raise error from exc
        scope = context.authorized_source_scope
        payload = parsed.model_dump(exclude_none=True)
        if tool_id == "validate_citations":
            authorized_citations = current_authorized_citation_ids.get()
            if authorized_citations is None:
                reject("citation_scope_unavailable", "Citation validation requires server-included evidence.", 403)
            payload["allowed_citation_ids"] = list(authorized_citations)
        requested_scope = payload.get("document_ids")
        if definition.data_access == "selected_document_read":
            if context.assistant_domain != "document" or not scope:
                reject("document_scope_violation", "This operation requires an authorized document selection.", 403)
            if requested_scope is not None and not set(requested_scope).issubset(set(scope)):
                reject("document_scope_violation", "The operation cannot access documents outside the current selection.", 403)
            if requested_scope is None and "document_ids" in definition.input_schema.model_fields:
                payload["document_ids"] = list(scope)

        if definition.counts_as_tool_call:
            context.usage.tool_calls += 1
        self._activity(context, definition, "started")
        started = time.perf_counter()
        execution = asyncio.create_task(definition.handler(definition.input_schema.model_validate(payload), scope))
        cancellation = asyncio.create_task(context.cancellation.wait())
        timeout = min(definition.timeout_seconds, remaining)
        try:
            done, _ = await asyncio.wait({execution, cancellation}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            if cancellation in done and cancellation.result():
                execution.cancel()
                await asyncio.gather(execution, return_exceptions=True)
                raise RagError("tool_cancelled", "The assistant operation was cancelled.", 499)
            if execution not in done:
                execution.cancel()
                await asyncio.gather(execution, return_exceptions=True)
                raise RagError("tool_timeout", "The assistant capability exceeded its time limit.", 504)
            if not self._session_is_valid(context):
                raise RagError("session_expired", "Your session ended. Sign in again to continue.", 401)
            result = definition.output_schema.model_validate(execution.result())
        except RagError as exc:
            self._activity(context, definition, "cancelled" if exc.code == "tool_cancelled" else "failed",
                           duration_ms=round((time.perf_counter() - started) * 1000), error_category=exc.code)
            raise
        except asyncio.CancelledError:
            context.cancellation.set()
            self._activity(context, definition, "cancelled", duration_ms=round((time.perf_counter() - started) * 1000), error_category="cancelled")
            raise
        except Exception as exc:
            self._activity(context, definition, "failed", duration_ms=round((time.perf_counter() - started) * 1000), error_category="tool_execution_failed")
            raise RagError("tool_execution_failed", "The assistant capability could not complete safely.", 502) from exc
        finally:
            cancellation.cancel()
            await asyncio.gather(cancellation, return_exceptions=True)

        duration_ms = max(0, round((time.perf_counter() - started) * 1000))
        self._activity(context, definition, "completed", duration_ms=duration_ms)
        return result.model_dump()

    @staticmethod
    def _activity(context: ExecutionContext, definition: ToolDefinition, status: str, *,
                  duration_ms: int | None = None, error_category: str | None = None) -> None:
        from .contracts import OperationalActivity, OperationalActivityPayload

        detail = f"{status.title()} {definition.name.lower()}"
        if duration_ms is not None:
            detail += f" in {duration_ms} ms"
        if error_category:
            detail += f" ({error_category.replace('_', ' ')})"
        context.events.put_nowait(OperationalActivity(
            request_id=context.request_id,
            data=OperationalActivityPayload(
                node="tool_execution", status=status, detail=detail[:240],
                assistant_id=context.assistant_domain, workflow_id=context.workflow_id,
                tool_id=definition.tool_id, duration_ms=duration_ms, error_category=error_category,
                tool_budget_used=context.usage.tool_calls,
                retrieval_budget_used=context.usage.retrieval_operations,
            ),
        ))

    def public_capabilities(self, assistant_id: str) -> tuple[dict[str, str], ...]:
        agent = self._agents.resolve(assistant_id)
        return tuple({"id": item.tool_id, "name": item.name, "description": item.description}
                     for item in self._definitions.values() if assistant_id in item.allowed_assistants and item.tool_id in agent.allowed_tool_ids)
