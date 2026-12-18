"""Authenticated lifecycle shared by direct chat and bounded RAG workflows."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import anyio
from collections.abc import AsyncIterator
from contextvars import ContextVar
from typing import Any, Callable, Protocol

from fastapi import HTTPException, Request

from ..config import Settings
from ..conversations.repository import ConversationRepository
from ..auth import AuthRepository
from .resources import ResourceController, ResourceError, current_inference_owner
from .registry import AgentRegistry, default_agent_registry
from .contracts import (
    AgentExecutionEvent,
    AnswerDelta,
    AnswerDeltaPayload,
    AssistantDomain,
    ExecutionBudget,
    ExecutionCancelled,
    ExecutionCancelledPayload,
    ExecutionCompleted,
    ExecutionCompletedPayload,
    ExecutionContext,
    ExecutionFailed,
    ExecutionFailedPayload,
    ExecutionStarted,
    ExecutionStartedPayload,
    ModelConfiguration,
    ModelInferenceStarted,
    OperationalActivity,
    OperationalActivityPayload,
    UsageAccounting,
    UsageReported,
    UsageReportedPayload,
    WorkflowUpdate,
)


current_execution_context: ContextVar[ExecutionContext | None] = ContextVar("documind_execution_context", default=None)
_END_OF_WORKFLOW = object()
logger = logging.getLogger("documind.agent_runtime")


class WorkflowExecutor(Protocol):
    workflow_id: str

    def execute(self, context: ExecutionContext, payload: Any) -> AsyncIterator[WorkflowUpdate]: ...


async def _advance_workflow(iterator: AsyncIterator[WorkflowUpdate], context: ExecutionContext) -> WorkflowUpdate:
    """Advance a workflow with request context local to this task, including cleanup."""
    from ..rag.database import current_owner_id

    execution_token = current_execution_context.set(context)
    owner_token = current_owner_id.set(context.owner_id)
    inference_token = current_inference_owner.set(context.owner_id)
    try:
        return await anext(iterator)
    finally:
        current_inference_owner.reset(inference_token)
        current_owner_id.reset(owner_token)
        current_execution_context.reset(execution_token)


async def _close_workflow(iterator: AsyncIterator[WorkflowUpdate], context: ExecutionContext) -> None:
    from ..rag.database import current_owner_id

    execution_token = current_execution_context.set(context)
    owner_token = current_owner_id.set(context.owner_id)
    inference_token = current_inference_owner.set(context.owner_id)
    try:
        await iterator.aclose()
    finally:
        current_inference_owner.reset(inference_token)
        current_owner_id.reset(owner_token)
        current_execution_context.reset(execution_token)


class WorkflowRegistry:
    """Server-registered workflows; route or model data cannot add definitions."""

    def __init__(self) -> None:
        self._workflows: dict[str, WorkflowExecutor] = {}

    def register(self, workflow: WorkflowExecutor) -> None:
        if workflow.workflow_id in self._workflows:
            raise ValueError(f"Workflow already registered: {workflow.workflow_id}")
        self._workflows[workflow.workflow_id] = workflow

    def get(self, workflow_id: str) -> WorkflowExecutor:
        try:
            return self._workflows[workflow_id]
        except KeyError as exc:
            raise HTTPException(404, "Assistant workflow is unavailable.") from exc

    @property
    def workflow_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._workflows))

    def validate(self, agents: AgentRegistry) -> None:
        agents.validate_workflows(self.workflow_ids)


class ExecutionRuntime:
    def __init__(
        self,
        settings: Settings,
        authentication: AuthRepository,
        conversations: ConversationRepository,
        workflows: WorkflowRegistry | None = None,
        agents: AgentRegistry | None = None,
        resources: ResourceController | None = None,
    ) -> None:
        self.settings = settings
        self.authentication = authentication
        self.conversations = conversations
        self.workflows = workflows or WorkflowRegistry()
        self.agents = agents or default_agent_registry()
        self.resources = resources or ResourceController(settings)
        self._active_contexts: dict[tuple[str, str], ExecutionContext] = {}

    def create_context(
        self,
        request: Request,
        *,
        assistant_domain: AssistantDomain,
        workflow_id: str,
        conversation_id: str | None = None,
        active_branch_id: str | None = None,
        response_message_id: str | None = None,
        authorized_source_scope: tuple[str, ...] = (),
        deadline_seconds: float | None = None,
        max_model_calls: int | None = None,
        max_tool_calls: int | None = None,
        max_retrieval_operations: int | None = None,
        cancellation: asyncio.Event | None = None,
    ) -> tuple[ExecutionContext, list[dict[str, str]] | None]:
        definition = self.agents.resolve(assistant_domain, workflow_id)
        principal = getattr(request.state, "principal", None)
        if principal is None or not request.state.user_id or principal.user_id != request.state.user_id:
            raise HTTPException(401, "Sign in to continue.")
        token = request.cookies.get("documind_session", "")
        verified = self.authentication.validate_session(token, touch=False) if token else None
        if verified is None or verified.user_id != principal.user_id or verified.session_hash != principal.session_hash:
            raise HTTPException(401, "Sign in to continue.")
        if bool(conversation_id) != bool(active_branch_id):
            raise HTTPException(422, "Conversation and active branch must be provided together.")
        if conversation_id and not response_message_id:
            raise HTTPException(422, "A persisted conversation turn requires its pending response message ID.")
        if response_message_id and not conversation_id:
            raise HTTPException(422, "A response message requires an authenticated conversation branch.")

        branch_messages: list[dict[str, str]] | None = None
        if conversation_id and active_branch_id:
            resolved = self.conversations.resolve_active_branch(
                principal.user_id,
                assistant_domain,
                conversation_id,
                active_branch_id,
                include_target_user=True,
            )
            if resolved is None:
                raise HTTPException(404, "Conversation branch not found.")
            branch_messages, branch_sources = resolved
            if response_message_id and not self.conversations.pending_response_belongs_to_branch(
                principal.user_id, assistant_domain, conversation_id, active_branch_id, response_message_id,
            ):
                raise HTTPException(404, "Conversation branch not found.")
            if assistant_domain == "document" and set(branch_sources) != set(authorized_source_scope):
                raise HTTPException(409, "This message's selected document scope changed. Create a new turn to use different sources.")

        policy = self.resources.policy
        duration = deadline_seconds if deadline_seconds is not None else policy.request_deadline_seconds
        duration = max(0.05, min(duration, policy.request_deadline_seconds))
        model = ModelConfiguration(
            generation_model=self.settings.ollama_model,
            embedding_model=self.settings.ollama_embedding_model,
            context_tokens=self.settings.ollama_context_length,
            reserved_output_tokens=self.settings.ollama_max_output_tokens,
            thinking_enabled=self.settings.ollama_thinking,
        )
        budget = ExecutionBudget(
            deadline_monotonic=time.monotonic() + duration,
            context_tokens=model.context_tokens,
            max_input_tokens=max(0, model.context_tokens - model.reserved_output_tokens - round(model.context_tokens * policy.context_safety_margin_percent / 100)),
            reserved_output_tokens=model.reserved_output_tokens,
            max_model_calls=min(policy.max_model_calls, max_model_calls) if max_model_calls is not None else policy.max_model_calls,
            max_tool_calls=min(policy.max_tool_calls, max_tool_calls) if max_tool_calls is not None else policy.max_tool_calls,
            max_retrieval_operations=min(policy.max_retrieval_rounds, max_retrieval_operations) if max_retrieval_operations is not None else policy.max_retrieval_rounds,
            max_queue_wait_ms=round(policy.queue_wait_seconds * 1000),
            max_cumulative_input_tokens=policy.max_cumulative_input_tokens,
            max_cumulative_output_tokens=policy.max_cumulative_output_tokens,
            max_graph_steps=policy.max_graph_steps,
            max_retrieval_rounds=policy.max_retrieval_rounds,
            max_reformulations=policy.max_reformulations,
            context_safety_margin_percent=policy.context_safety_margin_percent,
        )
        context = ExecutionContext(
            request_id=request.state.request_id,
            owner_id=principal.user_id,
            assistant_domain=assistant_domain,
            workflow_id=workflow_id,
            conversation_id=conversation_id,
            active_branch_id=active_branch_id,
            response_message_id=response_message_id,
            authorized_source_scope=tuple(authorized_source_scope),
            runtime_identity=request.app.state.runtime_id,
            model=model,
            budget=budget,
            cancellation=cancellation or asyncio.Event(),
            usage=UsageAccounting(),
            events=asyncio.Queue(),
            session_token=token,
        )
        if workflow_id not in self.workflows.workflow_ids or workflow_id not in definition.workflows:
            raise HTTPException(404, "Assistant workflow is unavailable.")
        return context, branch_messages

    def session_is_valid(self, context: ExecutionContext) -> bool:
        principal = self.authentication.validate_session(context.session_token, touch=False)
        return bool(principal and principal.user_id == context.owner_id)

    async def cancel_execution(
        self, owner_id: str, request_id: str, *, expected_domain: AssistantDomain | None = None,
    ) -> str:
        context = self._active_contexts.get((owner_id, request_id))
        if context is None or (expected_domain is not None and context.assistant_domain != expected_domain):
            return "not_found"
        async with context.lifecycle.lock:
            if context.lifecycle.phase == "cancellation_requested":
                return "accepted"
            if context.lifecycle.phase == "finalizing":
                return "finalizing"
            if context.lifecycle.phase != "running":
                return "finished"
            context.lifecycle.phase = "cancellation_requested"
            context.lifecycle.cancellation_reason = "user"
            context.cancellation.set()
            return "accepted"

    def forget_execution(self, owner_id: str, request_id: str) -> None:
        self._active_contexts.pop((owner_id, request_id), None)

    async def stream(
        self,
        context: ExecutionContext,
        workflow_id: str,
        payload: Any,
        *,
        completion_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> AsyncIterator[AgentExecutionEvent]:
        self.agents.resolve(context.assistant_domain, workflow_id)
        if workflow_id not in self.workflows.workflow_ids:
            raise HTTPException(404, "Assistant workflow is unavailable.")
        if not self.session_is_valid(context):
            yield self._failure(context, "session_expired", "Your session ended. Sign in again to continue.")
            return
        context_key = (context.owner_id, context.request_id)
        if context_key in self._active_contexts:
            raise HTTPException(409, "An execution with this request identifier is already active.")
        self._active_contexts[context_key] = context
        context.lifecycle.phase = "running"
        workflow = self.workflows.get(workflow_id)
        iterator = workflow.execute(context, payload)
        pending_update: asyncio.Task[WorkflowUpdate] | None = None
        pending_event: asyncio.Task[AgentExecutionEvent] | None = None
        quota_request_reserved = False
        final_result: dict[str, Any] | None = None
        completion_status = "failed"
        workflow_lease = None
        terminal_event: AgentExecutionEvent | None = None
        cancellation_task: asyncio.Task[bool] | None = None
        should_reraise = False
        try:
            yield ExecutionStarted(
                request_id=context.request_id,
                data=ExecutionStartedPayload(
                    assistant_domain=context.assistant_domain,
                    workflow_id=workflow_id,
                    model=context.model.generation_model,
                ),
            )
            if context.cancellation.is_set():
                raise asyncio.CancelledError
            if self.resources.workflows.would_queue(context.owner_id):
                yield OperationalActivity(request_id=context.request_id, data=OperationalActivityPayload(
                    node="workflow_admission", status="started", detail="Waiting for local workflow capacity."
                ))
            workflow_lease, workflow_wait = await self.resources.workflows.acquire(context.owner_id, context.cancellation)
            if context.cancellation.is_set():
                raise asyncio.CancelledError
            context.usage.record_queue_wait(workflow_wait)
            if workflow_wait:
                yield OperationalActivity(request_id=context.request_id, data=OperationalActivityPayload(
                    node="workflow_admission", status="completed", detail=f"Workflow admitted after {workflow_wait} ms."
                ))
            if context.cancellation.is_set():
                raise asyncio.CancelledError
            await self.resources.quotas.reserve_request(context.owner_id, context.request_id)
            quota_request_reserved = True
            if context.cancellation.is_set():
                raise asyncio.CancelledError
            if not self.session_is_valid(context):
                raise ResourceError("session_expired", "Your session ended while waiting for local capacity.", 401)
            pending_update = asyncio.create_task(_advance_workflow(iterator, context))
            pending_event = asyncio.create_task(context.events.get())
            cancellation_task = asyncio.create_task(context.cancellation.wait())
            while True:
                if context.cancellation.is_set():
                    completion_status = "cancelled"
                    terminal_event = ExecutionCancelled(request_id=context.request_id,
                        data=ExecutionCancelledPayload(reason=context.lifecycle.cancellation_reason))
                    break
                remaining = context.budget.deadline_monotonic - time.monotonic()
                if remaining <= 0:
                    context.cancellation.set()
                    context.lifecycle.cancellation_reason = "deadline"
                    completion_status = "failed"
                    terminal_event = self._failure(context, "execution_timeout", "The local assistant exceeded its execution time limit.")
                    break
                done, _ = await asyncio.wait(
                    {pending_update, pending_event, cancellation_task},
                    timeout=min(0.25, remaining),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if cancellation_task in done and context.cancellation.is_set():
                    completion_status = "cancelled"
                    terminal_event = ExecutionCancelled(request_id=context.request_id,
                        data=ExecutionCancelledPayload(reason=context.lifecycle.cancellation_reason))
                    break
                if not done:
                    if not self.session_is_valid(context):
                        context.cancellation.set()
                        context.lifecycle.cancellation_reason = "session_revoked"
                        completion_status = "failed"
                        terminal_event = self._failure(context, "session_expired", "Your session ended. Sign in again to continue.")
                        break
                    continue
                if not self.session_is_valid(context):
                    context.cancellation.set()
                    context.lifecycle.cancellation_reason = "session_revoked"
                    completion_status = "failed"
                    terminal_event = self._failure(context, "session_expired", "Your session ended. Sign in again to continue.")
                    break
                if pending_event in done:
                    yield pending_event.result()
                    pending_event = asyncio.create_task(context.events.get())
                if pending_update in done:
                    try:
                        update = pending_update.result()
                    except StopAsyncIteration:
                        break
                    if update.kind == "delta" and update.text:
                        yield AnswerDelta(request_id=context.request_id, data=AnswerDeltaPayload(text=update.text))
                    elif update.kind == "activity" and update.activity:
                        yield OperationalActivity(request_id=context.request_id, data=update.activity)
                    elif update.kind == "completed" and update.result is not None:
                        final_result = update.result
                        answer = final_result.get("answer")
                        telemetry = answer.get("telemetry") if isinstance(answer, dict) else None
                        if isinstance(telemetry, dict):
                            graph_steps = telemetry.get("graph_step_count")
                            reformulations = telemetry.get("reformulation_count")
                            if isinstance(graph_steps, int) and not isinstance(graph_steps, bool):
                                context.usage.graph_steps = max(0, graph_steps)
                            if isinstance(reformulations, int) and not isinstance(reformulations, bool):
                                context.usage.reformulations = max(0, reformulations)
                        break
                    pending_update = asyncio.create_task(_advance_workflow(iterator, context))

            if terminal_event is None:
                if not self.session_is_valid(context):
                    context.cancellation.set()
                    context.lifecycle.cancellation_reason = "session_revoked"
                    completion_status = "failed"
                    terminal_event = self._failure(context, "session_expired", "Your session ended. Sign in again to continue.")
                elif final_result is None:
                    completion_status = "failed"
                    terminal_event = self._failure(context, "workflow_incomplete", "The assistant workflow ended before a response was ready.")
                else:
                    async with context.lifecycle.lock:
                        if context.cancellation.is_set() or context.lifecycle.phase == "cancellation_requested":
                            completion_status = "cancelled"
                            context.lifecycle.phase = "cancelled"
                            terminal_event = ExecutionCancelled(request_id=context.request_id,
                                data=ExecutionCancelledPayload(reason=context.lifecycle.cancellation_reason))
                        else:
                            context.lifecycle.phase = "finalizing"
                            try:
                                if not self._persist_final_result(context, final_result):
                                    raise HTTPException(409, "The conversation changed while the response was being generated. Retry this turn.")
                                if completion_callback is not None:
                                    completion_callback(final_result)
                                completion_status = "completed"
                                context.lifecycle.phase = "completed"
                                terminal_event = ExecutionCompleted(request_id=context.request_id,
                                    data=ExecutionCompletedPayload(result=final_result))
                            except Exception as exc:
                                completion_status = "failed"
                                context.lifecycle.phase = "failed"
                                terminal_event = self._mapped_failure(context.request_id, exc)
                    if completion_status == "completed":
                        yield UsageReported(request_id=context.request_id, data=self._usage_payload(context, completion_status))
        except asyncio.CancelledError:
            context.cancellation.set()
            current_task = asyncio.current_task()
            if current_task is not None and current_task.cancelling():
                should_reraise = True
                if context.lifecycle.phase not in {"finalizing", "completed"}:
                    completion_status = "cancelled"
                    context.lifecycle.phase = "cancelled"
            else:
                completion_status = "cancelled"
                context.lifecycle.phase = "cancelled"
                terminal_event = ExecutionCancelled(request_id=context.request_id,
                    data=ExecutionCancelledPayload(reason=context.lifecycle.cancellation_reason))
        except Exception as exc:
            if context.cancellation.is_set():
                completion_status = "cancelled"
                context.lifecycle.phase = "cancelled"
                terminal_event = ExecutionCancelled(request_id=context.request_id,
                    data=ExecutionCancelledPayload(reason=context.lifecycle.cancellation_reason))
            else:
                completion_status = "failed"
                context.lifecycle.phase = "failed"
                terminal_event = self._mapped_failure(context.request_id, exc)
        finally:
            # ASGI disconnect cancellation must stop work without interrupting the
            # cleanup that releases leases, reconciles quota and removes the registry entry.
            with anyio.CancelScope(shield=True):
                for task in (pending_update, pending_event, cancellation_task):
                    if task and not task.done():
                        task.cancel()
                await asyncio.gather(*(task for task in (pending_update, pending_event, cancellation_task) if task), return_exceptions=True)
                try:
                    await _close_workflow(iterator, context)
                except Exception:
                    pass
                if completion_status == "cancelled":
                    context.lifecycle.phase = "cancelled"
                elif completion_status == "failed" and context.lifecycle.phase not in {"finalizing", "completed"}:
                    context.lifecycle.phase = "failed"
                if completion_status != "completed" and context.conversation_id:
                    try:
                        usage = self._usage_payload(context, completion_status).model_dump()
                        self.conversations.record_usage(
                            context.owner_id, context.assistant_domain, context.conversation_id, context.request_id,
                            {**usage, "model": context.model.generation_model, "strategy": context.workflow_id,
                             "assistant_domain": context.assistant_domain, "completion_status": completion_status},
                        )
                    except Exception:
                        pass
                if quota_request_reserved:
                    try:
                        await self.resources.quotas.finalize_request(context.owner_id, context.request_id, completion_status)
                    except Exception as exc:
                        # Quota reconciliation must not suppress the execution's one terminal event.
                        logger.warning("execution quota finalization failed request_id=%s error_type=%s",
                                       context.request_id, type(exc).__name__)
                try:
                    if workflow_lease is not None:
                        await workflow_lease.release()
                except Exception as exc:
                    logger.warning("workflow capacity release failed request_id=%s error_type=%s",
                                   context.request_id, type(exc).__name__)
                finally:
                    if self._active_contexts.get(context_key) is context:
                        self._active_contexts.pop(context_key, None)

        if should_reraise:
            raise asyncio.CancelledError
        if terminal_event is not None:
            yield terminal_event

    @staticmethod
    def _usage_payload(context: ExecutionContext, completion_status: str) -> UsageReportedPayload:
        usage = context.usage
        return UsageReportedPayload(
            estimated_input_tokens=usage.estimated_input_tokens,
            actual_provider_input_tokens=usage.actual_input_tokens,
            output_tokens=usage.output_tokens,
            reserved_output_tokens=context.budget.reserved_output_tokens,
            reserved_input_tokens=usage.reserved_input_tokens,
            cumulative_estimated_input_tokens=usage.estimated_input_tokens,
            cumulative_reserved_output_tokens=usage.reserved_output_tokens,
            remaining_model_calls=max(0, context.budget.max_model_calls - usage.model_calls),
            remaining_input_tokens=max(0, context.budget.max_cumulative_input_tokens - usage.consumed_input_tokens - usage.reserved_input_tokens),
            remaining_output_tokens=max(0, context.budget.max_cumulative_output_tokens - usage.consumed_output_tokens - usage.reserved_output_tokens),
            embedding_calls=usage.embedding_calls,
            estimated_embedding_input_tokens=usage.estimated_embedding_input_tokens,
            graph_steps=usage.graph_steps,
            retrieval_rounds=usage.retrieval_rounds,
            reformulations=usage.reformulations,
            cumulative_provider_tokens=usage.cumulative_provider_tokens,
            model_calls=usage.model_calls,
            tool_calls=usage.tool_calls,
            retrieval_operations=usage.retrieval_operations,
            queue_wait_duration_ms=usage.queue_wait_duration_ms,
            completion_status=completion_status,
        )

    def _persist_final_result(self, context: ExecutionContext, result: dict[str, Any]) -> bool:
        if not context.conversation_id or not context.response_message_id:
            return True
        if context.assistant_domain == "general":
            message = result.get("message", {})
            content = message.get("content") if isinstance(message, dict) else None
            rag = None
            message_metrics = result.get("metrics")
        else:
            answer = result.get("answer")
            content = answer.get("answer") if isinstance(answer, dict) else None
            rag = answer if isinstance(answer, dict) else None
            message_metrics = answer.get("telemetry") if isinstance(answer, dict) else None
        if not isinstance(content, str):
            return True
        usage_data = self._usage_payload(context, "completed").model_dump()
        return self.conversations.finalize_execution(
            owner=context.owner_id,
            assistant=context.assistant_domain,
            conversation_id=context.conversation_id,
            response_message_id=context.response_message_id,
            content=content,
            message_metrics=message_metrics if isinstance(message_metrics, dict) else None,
            rag_result=rag,
            request_id=context.request_id,
            model=context.model.generation_model,
            strategy=str(result.get("strategy", "standard")),
            usage=usage_data,
        )

    @staticmethod
    def _failure(context: ExecutionContext, code: str, message: str) -> ExecutionFailed:
        return ExecutionFailed(request_id=context.request_id, data=ExecutionFailedPayload(code=code, message=message))

    @staticmethod
    def _mapped_failure(request_id: str, exc: Exception) -> AgentExecutionEvent:
        # Keep FastAPI's existing stable provider/RAG error vocabulary.
        from ..main import mapped_error
        from ..rag.errors import RagError

        if isinstance(exc, RagError):
            return ExecutionFailed(request_id=request_id, data=ExecutionFailedPayload(code=exc.code, message=exc.message))
        if isinstance(exc, HTTPException):
            return ExecutionFailed(request_id=request_id, data=ExecutionFailedPayload(code="execution_conflict" if exc.status_code == 409 else "request_failed", message=str(exc.detail)[:240]))
        if isinstance(exc, ResourceError):
            return ExecutionFailed(request_id=request_id, data=ExecutionFailedPayload(code=exc.code, message=exc.message))

        response = mapped_error(exc, request_id)
        try:
            payload = json.loads(response.body)
            detail = payload.get("error", {})
            code = detail.get("code", "inference_failed")
            message = detail.get("message", "The assistant could not complete the request.")
        except Exception:
            code, message = "inference_failed", "The assistant could not complete the request."
        return ExecutionFailed(request_id=request_id, data=ExecutionFailedPayload(code=str(code), message=str(message)))


def encode_legacy_sse(event: AgentExecutionEvent) -> tuple[str, dict[str, Any]]:
    """Keep current browser consumers compatible while the internal contract is typed."""
    if event.type == "execution.started":
        data: dict[str, Any] = {"request_id": event.request_id, "model": event.data.model}
        if event.data.assistant_domain == "document":
            data["mode"] = event.data.workflow_id.removeprefix("document.")
        return "started", data
    if event.type == "model.inference.started":
        return "activity", {"node": "model_inference", "status": "started", "detail": f"Starting local {event.data.model} inference (call {event.data.call_index})."}
    if event.type == "answer.delta":
        return "delta", {"text": event.data.text}
    if event.type == "operation.activity":
        return "activity", event.data.model_dump()
    if event.type == "usage.reported":
        return "usage", event.data.model_dump()
    if event.type == "execution.completed":
        result = event.data.result
        if "answer" in result:
            data = {"answer": result["answer"], "request_id": event.request_id}
            for key in ("conversation_id", "record_id"):
                if isinstance(result.get(key), str):
                    data[key] = result[key]
            return "completed", data
        return "completed", {"message": result.get("message"), "metrics": result.get("metrics"), "request_id": event.request_id}
    if event.type == "execution.cancelled":
        return "cancelled", {"code": "cancelled", "message": event.data.reason, "request_id": event.request_id}
    return "error", {"code": event.data.code, "message": event.data.message, "request_id": event.request_id}


def format_sse(name: str, data: dict[str, Any]) -> bytes:
    return f"event: {name}\ndata: {json.dumps(data, separators=(',', ':'), ensure_ascii=False)}\n\n".encode()
