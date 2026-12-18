import asyncio
import time
from dataclasses import replace
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.types import Message

from app.agent_runtime.contracts import (
    ExecutionBudget, ExecutionContext, ModelConfiguration, UsageAccounting, WorkflowUpdate,
)
from app.agent_runtime.runtime import ExecutionRuntime, WorkflowRegistry, current_execution_context, encode_legacy_sse, format_sse
from app.agent_runtime.resources import FairLimiter, current_inference_owner
from app.agent_runtime.registry import default_agent_registry
from app.agent_runtime.streaming import CancellableStreamingResponse
from app.rag.database import current_owner_id
from runtime_test_helpers import make_test_settings


class AuthStub:
    def validate_session(self, _token: str, touch: bool = False) -> object:
        return SimpleNamespace(user_id="synthetic-owner")


class ConversationStub:
    def finalize_execution(self, **_kwargs: object) -> bool:
        return True


class SyntheticWorkflow:
    workflow_id = "general.direct"

    async def execute(self, context: ExecutionContext, _payload: object) -> AsyncIterator[WorkflowUpdate]:
        yield WorkflowUpdate(kind="delta", text="Synthetic answer")
        yield WorkflowUpdate(kind="completed", result={"message": {"content": "Synthetic answer"}, "strategy": "standard"})


def make_context() -> ExecutionContext:
    return ExecutionContext(
        request_id="synthetic-request",
        owner_id="synthetic-owner",
        assistant_domain="general",
        workflow_id="general.direct",
        conversation_id=None,
        active_branch_id=None,
        response_message_id=None,
        authorized_source_scope=(),
        runtime_identity="synthetic-runtime",
        model=ModelConfiguration("qwen3.5:9b", "nomic-embed-text:latest", 4096, 512, False),
        budget=ExecutionBudget(time.monotonic() + 5, 4096, 3584, 512, 3, 2, 2, 1000),
        cancellation=asyncio.Event(),
        usage=UsageAccounting(),
        events=asyncio.Queue(),
        session_token="synthetic-token",
    )


@pytest.mark.asyncio
async def test_shared_runtime_emits_typed_lifecycle_and_compatible_sse(tmp_path: Path) -> None:
    registry = WorkflowRegistry()
    registry.register(SyntheticWorkflow())
    runtime = ExecutionRuntime(make_test_settings(data_dir=tmp_path / "runtime"), AuthStub(), ConversationStub(), registry)  # type: ignore[arg-type]

    events = [event async for event in runtime.stream(make_context(), "general.direct", {})]

    assert [event.type for event in events] == ["execution.started", "answer.delta", "usage.reported", "execution.completed"]
    assert encode_legacy_sse(events[1]) == ("delta", {"text": "Synthetic answer"})
    assert encode_legacy_sse(events[-1])[0] == "completed"


@pytest.mark.asyncio
async def test_workflow_context_variables_are_scoped_to_each_advance_task(tmp_path: Path) -> None:
    class ContextAwareWorkflow:
        workflow_id = "general.direct"

        async def execute(self, context: ExecutionContext, _payload: object) -> AsyncIterator[WorkflowUpdate]:
            assert current_execution_context.get() is context
            assert current_owner_id.get() == context.owner_id
            assert current_inference_owner.get() == context.owner_id
            yield WorkflowUpdate(kind="delta", text="Scoped")
            assert current_execution_context.get() is context
            yield WorkflowUpdate(kind="completed", result={"message": {"content": "Scoped"}})

    registry = WorkflowRegistry()
    registry.register(ContextAwareWorkflow())
    runtime = ExecutionRuntime(make_test_settings(data_dir=tmp_path / "runtime"), AuthStub(), ConversationStub(), registry)  # type: ignore[arg-type]
    events = [event async for event in runtime.stream(make_context(), "general.direct", {})]
    assert events[-1].type == "execution.completed"
    assert current_execution_context.get() is None
    assert current_owner_id.get() is None
    assert current_inference_owner.get() is None


@pytest.mark.asyncio
async def test_execution_cancel_is_owner_scoped_and_idempotently_signals_context(tmp_path: Path) -> None:
    registry = WorkflowRegistry()
    registry.register(SyntheticWorkflow())
    runtime = ExecutionRuntime(make_test_settings(data_dir=tmp_path / "runtime"), AuthStub(), ConversationStub(), registry)  # type: ignore[arg-type]
    context = make_context()
    context.lifecycle.phase = "running"
    runtime._active_contexts[(context.owner_id, context.request_id)] = context

    assert await runtime.cancel_execution("other-synthetic-owner", context.request_id) == "not_found"
    assert not context.cancellation.is_set()
    assert await runtime.cancel_execution(context.owner_id, context.request_id, expected_domain="medical") == "not_found"
    assert not context.cancellation.is_set()
    assert await runtime.cancel_execution(context.owner_id, context.request_id, expected_domain="general") == "accepted"
    assert await runtime.cancel_execution(context.owner_id, context.request_id, expected_domain="general") == "accepted"
    assert context.cancellation.is_set()


def test_workflow_registry_rejects_duplicate_definitions() -> None:
    registry = WorkflowRegistry()
    registry.register(SyntheticWorkflow())
    with pytest.raises(ValueError):
        registry.register(SyntheticWorkflow())


@pytest.mark.asyncio
async def test_already_cancelled_execution_cannot_take_immediately_available_capacity() -> None:
    limiter = FairLimiter(
        active_limit=1, active_per_owner=1, queue_limit=2, queue_per_owner=1,
        queue_timeout_seconds=1, busy_code="busy", busy_status=503,
    )
    cancellation = asyncio.Event()
    cancellation.set()

    with pytest.raises(asyncio.CancelledError):
        await limiter.acquire("synthetic-owner", cancellation)

    assert limiter.active_count == 0


@pytest.mark.asyncio
async def test_execution_cancelled_before_stream_starts_emits_only_cancelled_terminal(tmp_path: Path) -> None:
    registry = WorkflowRegistry()
    registry.register(SyntheticWorkflow())
    runtime = ExecutionRuntime(make_test_settings(data_dir=tmp_path / "runtime"), AuthStub(), ConversationStub(), registry)  # type: ignore[arg-type]
    context = make_context()
    context.cancellation.set()

    events = [event async for event in runtime.stream(context, "general.direct", {})]

    assert [event.type for event in events if event.type in {"execution.completed", "execution.cancelled", "execution.failed"}] == ["execution.cancelled"]
    assert runtime.resources.workflows.active_count == 0
    assert not runtime._active_contexts


@pytest.mark.asyncio
async def test_active_request_identifier_collision_does_not_replace_registered_execution(tmp_path: Path) -> None:
    registry = WorkflowRegistry()
    registry.register(SyntheticWorkflow())
    runtime = ExecutionRuntime(make_test_settings(data_dir=tmp_path / "runtime"), AuthStub(), ConversationStub(), registry)  # type: ignore[arg-type]
    existing = make_context()
    replacement = make_context()
    runtime._active_contexts[(existing.owner_id, existing.request_id)] = existing

    with pytest.raises(HTTPException, match="already active"):
        await anext(runtime.stream(replacement, "general.direct", {}))

    assert runtime._active_contexts[(existing.owner_id, existing.request_id)] is existing


@pytest.mark.asyncio
async def test_user_cancellation_emits_one_terminal_event_and_skips_completion(tmp_path: Path) -> None:
    class WaitingWorkflow:
        workflow_id = "general.direct"

        async def execute(self, context: ExecutionContext, _payload: object) -> AsyncIterator[WorkflowUpdate]:
            await context.cancellation.wait()
            raise asyncio.CancelledError
            yield WorkflowUpdate(kind="completed", result={"message": {"content": "must not persist"}})

    registry = WorkflowRegistry()
    registry.register(WaitingWorkflow())
    runtime = ExecutionRuntime(make_test_settings(data_dir=tmp_path / "runtime"), AuthStub(), ConversationStub(), registry)  # type: ignore[arg-type]
    context = make_context()
    persisted: list[dict[str, object]] = []
    execution = runtime.stream(context, "general.direct", {}, completion_callback=lambda result: persisted.append(result))

    started = await anext(execution)
    assert started.type == "execution.started"
    assert await runtime.cancel_execution(context.owner_id, context.request_id) == "accepted"
    events = [event async for event in execution]

    terminal = [event.type for event in events if event.type in {"execution.completed", "execution.cancelled", "execution.failed"}]
    assert terminal == ["execution.cancelled"]
    assert persisted == []
    assert context.request_id not in {key[1] for key in runtime._active_contexts}


@pytest.mark.asyncio
async def test_cancellation_while_queued_removes_waiter_without_releasing_other_owner_capacity() -> None:
    limiter = FairLimiter(
        active_limit=1, active_per_owner=1, queue_limit=2, queue_per_owner=1,
        queue_timeout_seconds=5, busy_code="busy", busy_status=503,
    )
    held_lease, _ = await limiter.acquire("synthetic-owner-a")
    cancellation = asyncio.Event()
    queued = asyncio.create_task(limiter.acquire("synthetic-owner-b", cancellation))
    while limiter.queued_count() != 1:
        await asyncio.sleep(0)
    cancellation.set()
    with pytest.raises(asyncio.CancelledError):
        await queued
    assert limiter.queued_count() == 0
    assert limiter.active_count == 1
    assert limiter.active_count_for_owner("synthetic-owner-a") == 1
    await held_lease.release()


@pytest.mark.asyncio
async def test_disconnected_stream_cancels_work_and_releases_local_state(tmp_path: Path) -> None:
    workflow_started = asyncio.Event()
    workflow_closed = asyncio.Event()

    class DisconnectWorkflow:
        workflow_id = "general.direct"

        async def execute(self, _context: ExecutionContext, _payload: object) -> AsyncIterator[WorkflowUpdate]:
            workflow_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                workflow_closed.set()
            yield WorkflowUpdate(kind="completed", result={"message": {"content": "must not persist"}})

    registry = WorkflowRegistry()
    registry.register(DisconnectWorkflow())
    runtime = ExecutionRuntime(make_test_settings(data_dir=tmp_path / "runtime"), AuthStub(), ConversationStub(), registry)  # type: ignore[arg-type]
    context = make_context()
    execution = runtime.stream(context, "general.direct", {})
    assert (await anext(execution)).type == "execution.started"
    consumer = asyncio.create_task(anext(execution))
    await workflow_started.wait()
    consumer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await consumer

    await asyncio.wait_for(workflow_closed.wait(), timeout=1)
    assert context.cancellation.is_set()
    assert context.lifecycle.phase == "cancelled"
    assert runtime.resources.workflows.active_count == 0
    assert not runtime._active_contexts


@pytest.mark.asyncio
async def test_asgi_disconnect_closes_medical_runtime_and_releases_quota_and_capacity(tmp_path: Path) -> None:
    workflow_started = asyncio.Event()
    workflow_closed = asyncio.Event()
    committed_turns = ["previous committed synthetic turn"]
    newly_persisted: list[dict[str, object]] = []

    class MedicalDisconnectWorkflow:
        workflow_id = "medical.chat"

        async def execute(self, _context: ExecutionContext, _payload: object) -> AsyncIterator[WorkflowUpdate]:
            workflow_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                workflow_closed.set()
            yield WorkflowUpdate(kind="completed", result={"answer": {"answer": "must not persist"}})

    workflows = WorkflowRegistry()
    workflows.register(MedicalDisconnectWorkflow())
    runtime = ExecutionRuntime(
        make_test_settings(data_dir=tmp_path / "runtime"), AuthStub(), ConversationStub(), workflows,
        agents=default_agent_registry(medical_ingestion_enabled=True, medical_chat_enabled=True),
    )  # type: ignore[arg-type]
    context = replace(make_context(), request_id="synthetic-medical-disconnect", assistant_domain="medical", workflow_id="medical.chat",
                      conversation_id="synthetic-medical-conversation", active_branch_id="synthetic-medical-branch")

    async def body() -> AsyncIterator[bytes]:
        execution = runtime.stream(context, "medical.chat", {}, completion_callback=newly_persisted.append)
        try:
            async for event in execution:
                event_name, payload = encode_legacy_sse(event)
                yield format_sse(event_name, payload)
        finally:
            await execution.aclose()
            runtime.forget_execution(context.owner_id, context.request_id)

    response = CancellableStreamingResponse(body(), context.cancellation, media_type="text/event-stream")
    receive_count = 0

    async def receive() -> Message:
        nonlocal receive_count
        receive_count += 1
        if receive_count == 1:
            return {"type": "http.request", "body": b"", "more_body": False}
        await workflow_started.wait()
        return {"type": "http.disconnect"}

    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "http", "path": "/api/medical/chat/stream", "raw_path": b"/api/medical/chat/stream",
        "query_string": b"", "headers": [], "client": ("127.0.0.1", 12345), "server": ("127.0.0.1", 8000),
    }
    await asyncio.wait_for(response(scope, receive, send), timeout=2)

    await asyncio.wait_for(workflow_closed.wait(), timeout=1)
    assert context.cancellation.is_set()
    assert context.lifecycle.phase == "cancelled"
    assert not runtime._active_contexts
    assert runtime.resources.workflows.active_count == 0
    assert newly_persisted == []
    assert committed_turns == ["previous committed synthetic turn"]
    usage = runtime.resources.quotas._usage[context.owner_id]
    assert usage.request_status[context.request_id] == "cancelled"
    assert usage.reserved_tokens == 0
    assert not any(
        message.get("type") == "http.response.body"
        and any(marker in message.get("body", b"") for marker in (b"event: completed", b"event: cancelled", b"event: error"))
        for message in sent
    )

    # The same bounded workflow slot is available to a subsequent request.
    lease, _wait_ms = await runtime.resources.workflows.acquire(context.owner_id)
    await lease.release()
    assert runtime.resources.workflows.active_count == 0


@pytest.mark.asyncio
async def test_cancellation_after_admission_releases_capacity_before_terminal_event(tmp_path: Path) -> None:
    registry = WorkflowRegistry()
    registry.register(SyntheticWorkflow())
    runtime = ExecutionRuntime(make_test_settings(data_dir=tmp_path / "runtime"), AuthStub(), ConversationStub(), registry)  # type: ignore[arg-type]
    context = make_context()
    limiter = runtime.resources.workflows
    original_acquire = limiter.acquire

    async def acquire_then_cancel(owner_id: str, cancellation: asyncio.Event | None = None):
        lease, wait_ms = await original_acquire(owner_id, cancellation)
        assert cancellation is not None
        cancellation.set()
        return lease, wait_ms

    limiter.acquire = acquire_then_cancel  # type: ignore[method-assign]
    events = [event async for event in runtime.stream(context, "general.direct", {})]
    assert [event.type for event in events if event.type.startswith("execution.")][-1] == "execution.cancelled"
    assert limiter.active_count == 0
    assert context.request_id not in {key[1] for key in runtime._active_contexts}


@pytest.mark.asyncio
async def test_completion_callback_is_atomic_boundary_for_late_cancellation(tmp_path: Path) -> None:
    registry = WorkflowRegistry()
    registry.register(SyntheticWorkflow())
    runtime = ExecutionRuntime(make_test_settings(data_dir=tmp_path / "runtime"), AuthStub(), ConversationStub(), registry)  # type: ignore[arg-type]
    context = make_context()
    late_cancel: list[asyncio.Task[str]] = []
    persisted: list[dict[str, object]] = []

    def persist(result: dict[str, object]) -> None:
        persisted.append(result)
        late_cancel.append(asyncio.create_task(runtime.cancel_execution(context.owner_id, context.request_id, expected_domain="general")))

    events = [event async for event in runtime.stream(context, "general.direct", {}, completion_callback=persist)]
    assert [event.type for event in events if event.type.startswith("execution.")] == ["execution.started", "execution.completed"]
    assert len(persisted) == 1
    assert await late_cancel[0] == "finished"


@pytest.mark.asyncio
async def test_accepted_cancellation_before_finalization_prevents_persistence(tmp_path: Path) -> None:
    workflow_started = asyncio.Event()
    finish_workflow = asyncio.Event()

    class LateCompletionWorkflow:
        workflow_id = "general.direct"

        async def execute(self, _context: ExecutionContext, _payload: object) -> AsyncIterator[WorkflowUpdate]:
            workflow_started.set()
            await finish_workflow.wait()
            yield WorkflowUpdate(kind="completed", result={"message": {"content": "late answer"}})

    registry = WorkflowRegistry()
    registry.register(LateCompletionWorkflow())
    runtime = ExecutionRuntime(make_test_settings(data_dir=tmp_path / "runtime"), AuthStub(), ConversationStub(), registry)  # type: ignore[arg-type]
    context = make_context()
    persisted: list[dict[str, object]] = []
    execution = runtime.stream(context, "general.direct", {}, completion_callback=lambda result: persisted.append(result))
    assert (await anext(execution)).type == "execution.started"
    advance = asyncio.create_task(anext(execution))
    await workflow_started.wait()
    assert await runtime.cancel_execution(context.owner_id, context.request_id) == "accepted"
    finish_workflow.set()
    terminal_event = await advance
    events = [terminal_event]
    events.extend([event async for event in execution])

    assert [event.type for event in events if event.type in {"execution.completed", "execution.cancelled", "execution.failed"}] == ["execution.cancelled"]
    assert persisted == []
    assert not runtime._active_contexts


@pytest.mark.asyncio
async def test_completion_persistence_failure_emits_only_failure_and_releases_registry(tmp_path: Path) -> None:
    registry = WorkflowRegistry()
    registry.register(SyntheticWorkflow())
    runtime = ExecutionRuntime(make_test_settings(data_dir=tmp_path / "runtime"), AuthStub(), ConversationStub(), registry)  # type: ignore[arg-type]
    context = make_context()

    def fail_persist(_result: dict[str, object]) -> None:
        raise RuntimeError("sensitive detail must not escape")

    events = [event async for event in runtime.stream(context, "general.direct", {}, completion_callback=fail_persist)]
    terminal = [event.type for event in events if event.type in {"execution.completed", "execution.cancelled", "execution.failed"}]
    assert terminal == ["execution.failed"]
    assert "sensitive detail" not in str(events[-1])
    assert not runtime._active_contexts


@pytest.mark.asyncio
async def test_quota_finalizer_failure_does_not_suppress_terminal_or_leak_capacity(tmp_path: Path) -> None:
    registry = WorkflowRegistry()
    registry.register(SyntheticWorkflow())
    runtime = ExecutionRuntime(make_test_settings(data_dir=tmp_path / "runtime"), AuthStub(), ConversationStub(), registry)  # type: ignore[arg-type]

    async def reserve(*_args: object) -> None:
        return None

    async def fail_finalize(*_args: object) -> None:
        raise RuntimeError("synthetic quota store unavailable")

    runtime.resources.quotas.reserve_request = reserve  # type: ignore[method-assign]
    runtime.resources.quotas.finalize_request = fail_finalize  # type: ignore[method-assign]
    context = make_context()
    events = [event async for event in runtime.stream(context, "general.direct", {})]

    assert [event.type for event in events if event.type in {"execution.completed", "execution.cancelled", "execution.failed"}] == ["execution.completed"]
    assert runtime.resources.workflows.active_count == 0
    assert not runtime._active_contexts


@pytest.mark.asyncio
async def test_preview_assistant_cannot_execute_even_if_a_preview_workflow_is_registered(tmp_path: Path) -> None:
    class MedicalPreviewWorkflow:
        workflow_id = "medical.preview"

        async def execute(self, context: ExecutionContext, _payload: object) -> AsyncIterator[WorkflowUpdate]:
            yield WorkflowUpdate(kind="completed", result={})

    registry = WorkflowRegistry()
    registry.register(SyntheticWorkflow())
    registry.register(MedicalPreviewWorkflow())
    runtime = ExecutionRuntime(make_test_settings(data_dir=tmp_path / "runtime"), AuthStub(), ConversationStub(), registry)  # type: ignore[arg-type]
    context = replace(make_context(), assistant_domain="medical", workflow_id="medical.preview")

    with pytest.raises(HTTPException, match="unavailable"):
        _ = [event async for event in runtime.stream(context, "medical.preview", {})]
