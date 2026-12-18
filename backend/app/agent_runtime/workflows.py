"""Adapters that keep current chat and LangGraph semantics behind one executor."""

from __future__ import annotations

import time
from contextlib import aclosing
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from ..chat import ChatService, StreamTrace
from ..config import Settings
from ..errors import InvalidProviderResponse
from ..rag.agentic import AgenticRagService
from ..rag.chat import PreparedRag, RagChatService
from ..rag.errors import RagError
from ..rag.routing import RouteDecision, choose_adaptive_route, with_route_telemetry
from ..rag.schemas import RagAnswer, RagChatRequest
from ..schemas import ChatMessage
from .contracts import ExecutionContext, OperationalActivityPayload, WorkflowUpdate


class GeneralAssistantWorkflow:
    workflow_id = "general.direct"

    def __init__(self, chat: ChatService, settings: Settings) -> None:
        self.chat, self.settings = chat, settings

    async def execute(self, context: ExecutionContext, payload: dict[str, Any]) -> AsyncIterator[WorkflowUpdate]:
        messages = [ChatMessage.model_validate(item) for item in payload["messages"]]
        trace = StreamTrace()
        started = time.perf_counter()
        assembled = ""
        async for delta, _chunk in self.chat.stream(messages, trace):
            if delta:
                assembled += delta
                yield WorkflowUpdate(kind="delta", text=delta)
        response = trace.final_response
        if not response or "done" not in response:
            raise InvalidProviderResponse
        metrics = self.chat._metrics(response, trace.inference_duration_ms or 0, trace.first_token_ms).model_copy(
            update={"queue_wait_duration_ms": trace.queue_wait_duration_ms}
        )
        metrics.end_to_end_request_duration_ms = round((time.perf_counter() - started) * 1000)
        yield WorkflowUpdate(kind="completed", result={
            "message": {"role": "assistant", "content": assembled},
            "metrics": metrics.model_dump(),
            "strategy": "standard",
        })


@dataclass(frozen=True, slots=True)
class DocumentWorkflowServices:
    settings: Settings
    standard: RagChatService
    agentic: AgenticRagService | None


class DocumentWorkflowBase:
    def __init__(self, services: DocumentWorkflowServices, workflow_id: str) -> None:
        self.services, self.workflow_id = services, workflow_id

    def _body(self, payload: RagChatRequest, context: ExecutionContext) -> RagChatRequest:
        return payload.model_copy(update={
            "document_ids": list(context.authorized_source_scope),
            "conversation_id": context.conversation_id,
            "active_branch_id": context.active_branch_id,
        })

    async def _prepare(self, body: RagChatRequest, history: list[ChatMessage]) -> PreparedRag:
        return await self.services.standard.prepare(body.question, history, body.document_ids, body.strategy, body.top_k)

    async def _standard(
        self,
        body: RagChatRequest,
        prepared: PreparedRag,
        decision: RouteDecision,
        routing_duration_ms: int,
    ) -> AsyncIterator[WorkflowUpdate]:
        yield WorkflowUpdate(kind="activity", activity=OperationalActivityPayload(
            node="retrieval", status="completed", detail="Retrieved evidence within the selected source scope."
        ))
        route_label = "Auto selected" if body.mode == "auto" else "Manual override selected"
        yield WorkflowUpdate(kind="activity", activity=OperationalActivityPayload(
            node="adaptive_routing", status="completed",
            detail=f"{route_label} {decision.reason.replace('_', ' ')}; using Quick answer.",
        ))
        request_started = time.perf_counter()
        answer: RagAnswer | None = None
        async with aclosing(self.services.standard.stream(prepared)) as answer_stream:
            async for delta, final in answer_stream:
                if delta:
                    yield WorkflowUpdate(kind="delta", text=delta)
                if final is not None:
                    answer = final
        if answer is None:
            raise InvalidProviderResponse
        answer.telemetry = answer.telemetry.model_copy(update={
            "total_request_duration_ms": round((time.perf_counter() - request_started) * 1000),
        })
        answer = with_route_telemetry(
            answer, decision, body.mode, self.services.settings.ollama_max_output_tokens, routing_duration_ms,
        )
        yield WorkflowUpdate(kind="completed", result={
            "answer": answer.model_dump(),
            "strategy": answer.telemetry.execution_mode,
        })

    async def _agentic(
        self,
        context: ExecutionContext,
        body: RagChatRequest,
        decision: RouteDecision,
        routing_duration_ms: int,
        prepared: PreparedRag | None,
    ) -> AsyncIterator[WorkflowUpdate]:
        if self.services.agentic is None:
            raise RagError("agentic_unavailable", "Document analysis is unavailable.", 503)
        answer: RagAnswer | None = None
        async for delta, result in self.services.agentic.stream(
            question=body.question,
            history=[ChatMessage.model_validate(item) for item in body.history],
            document_ids=list(context.authorized_source_scope),
            strategy=body.strategy,
            top_k=body.top_k,
            request_id=context.request_id,
            conversation_id=context.conversation_id,
            active_branch_id=context.active_branch_id,
            runtime_identity=context.runtime_identity,
            cancelled=context.cancellation,
            initial_prepared=prepared,
            requested_mode=body.mode,
            routing_reason=decision.reason,
            routing_complexity=decision.complexity,
            evidence_coverage=decision.evidence_coverage,
        ):
            if delta:
                yield WorkflowUpdate(kind="delta", text=delta)
            if isinstance(result, dict) and "activity" in result:
                activity = result["activity"]
                yield WorkflowUpdate(kind="activity", activity=OperationalActivityPayload(
                    node=str(activity.get("node", "workflow")),
                    status=activity.get("status", "completed"),
                    detail=str(activity.get("detail", ""))[:240],
                ))
            elif isinstance(result, dict) and "error" in result:
                error = result["error"]
                raise RagError(str(error.get("code", "agent_workflow_failed")),
                               str(error.get("message", "The document workflow could not complete safely.")), 504)
            elif isinstance(result, dict) and "answer" in result:
                answer = RagAnswer.model_validate(result)
        if answer is None:
            raise InvalidProviderResponse
        answer = with_route_telemetry(
            answer, decision, body.mode, self.services.settings.ollama_max_output_tokens, routing_duration_ms,
        )
        yield WorkflowUpdate(kind="completed", result={
            "answer": answer.model_dump(),
            "strategy": answer.telemetry.execution_mode,
        })


class StandardDocumentWorkflow(DocumentWorkflowBase):
    workflow_id = "document.standard"

    async def execute(self, context: ExecutionContext, payload: RagChatRequest) -> AsyncIterator[WorkflowUpdate]:
        body = self._body(payload, context)
        history = [ChatMessage.model_validate(item) for item in body.history]
        prepared = await self._prepare(body, history)
        decision = RouteDecision("standard", "manual_override_quick_answer", "low", None)
        async for update in self._standard(body, prepared, decision, 0):
            yield update


class AgenticDocumentWorkflow(DocumentWorkflowBase):
    workflow_id = "document.agentic"

    async def execute(self, context: ExecutionContext, payload: RagChatRequest) -> AsyncIterator[WorkflowUpdate]:
        body = self._body(payload, context)
        decision = RouteDecision("agentic", "manual_override_deep_analysis", "high", None)
        async for update in self._agentic(context, body, decision, 0, None):
            yield update


class AdaptiveDocumentWorkflow(DocumentWorkflowBase):
    workflow_id = "document.auto"

    async def execute(self, context: ExecutionContext, payload: RagChatRequest) -> AsyncIterator[WorkflowUpdate]:
        body = self._body(payload, context)
        history = [ChatMessage.model_validate(item) for item in body.history]
        prepared = await self._prepare(body, history)
        routing_started = time.perf_counter()
        decision = choose_adaptive_route(
            body.question,
            list(context.authorized_source_scope),
            prepared,
            context_limit=context.budget.context_tokens,
            reserved_output_tokens=context.budget.reserved_output_tokens,
            time_budget_seconds=max(1, min(round(context.budget.deadline_monotonic - time.monotonic()), 180)),
        )
        routing_duration_ms = round((time.perf_counter() - routing_started) * 1000)
        if decision.strategy == "agentic":
            async for update in self._agentic(context, body, decision, routing_duration_ms, prepared):
                yield update
        else:
            async for update in self._standard(body, prepared, decision, routing_duration_ms):
                yield update
