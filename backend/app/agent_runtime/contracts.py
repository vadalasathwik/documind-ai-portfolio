"""Trusted execution and streaming contracts shared by assistant workflows."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, TypeAlias

from pydantic import BaseModel, Field


AssistantDomain = Literal["general", "document", "medical", "financial"]


@dataclass(frozen=True, slots=True)
class ModelConfiguration:
    generation_model: str
    embedding_model: str
    context_tokens: int
    reserved_output_tokens: int
    thinking_enabled: bool


@dataclass(frozen=True, slots=True)
class ExecutionBudget:
    deadline_monotonic: float
    context_tokens: int
    max_input_tokens: int
    reserved_output_tokens: int
    max_model_calls: int
    max_tool_calls: int
    max_retrieval_operations: int
    max_queue_wait_ms: int
    max_cumulative_input_tokens: int = 16_384
    max_cumulative_output_tokens: int = 4_096
    max_graph_steps: int = 16
    max_retrieval_rounds: int = 8
    max_reformulations: int = 2
    context_safety_margin_percent: int = 8


@dataclass(slots=True)
class ExecutionLifecycle:
    """Serializes cancellation acceptance against durable completion."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    phase: Literal["created", "running", "cancellation_requested", "finalizing", "completed", "cancelled", "failed"] = "created"
    cancellation_reason: Literal["user", "client_disconnected", "session_revoked", "deadline", "shutdown"] = "client_disconnected"


@dataclass(slots=True)
class UsageAccounting:
    model_calls: int = 0
    embedding_calls: int = 0
    estimated_embedding_input_tokens: int = 0
    tool_calls: int = 0
    retrieval_operations: int = 0
    estimated_input_tokens: int = 0
    _reported_input_total: int = 0
    _reported_output_total: int = 0
    _all_input_reported: bool = True
    _all_output_reported: bool = True
    queue_wait_duration_ms: int = 0
    reserved_input_tokens: int = 0
    reserved_output_tokens: int = 0
    consumed_input_tokens: int = 0
    consumed_output_tokens: int = 0
    graph_steps: int = 0
    retrieval_rounds: int = 0
    reformulations: int = 0

    def begin_model_call(self, estimated_input_tokens: int, output_reservation: int = 0) -> None:
        self.model_calls += 1
        self.estimated_input_tokens += max(0, estimated_input_tokens)
        self.reserved_input_tokens += max(0, estimated_input_tokens)
        self.reserved_output_tokens += max(0, output_reservation)

    def reconcile_model_call(
        self,
        estimated_input_tokens: int,
        output_reservation: int,
        actual_input_tokens: int | None,
        actual_output_tokens: int | None,
    ) -> None:
        self.reserved_input_tokens = max(0, self.reserved_input_tokens - estimated_input_tokens)
        self.reserved_output_tokens = max(0, self.reserved_output_tokens - output_reservation)
        self.consumed_input_tokens += max(estimated_input_tokens, actual_input_tokens or 0)
        self.consumed_output_tokens += output_reservation if actual_output_tokens is None else actual_output_tokens

    def record_provider_usage(self, response: Mapping[str, Any]) -> None:
        prompt = response.get("prompt_eval_count")
        output = response.get("eval_count")
        if isinstance(prompt, int) and not isinstance(prompt, bool) and prompt >= 0:
            self._reported_input_total += prompt
        else:
            self._all_input_reported = False
        if isinstance(output, int) and not isinstance(output, bool) and output >= 0:
            self._reported_output_total += output
        else:
            self._all_output_reported = False

    def record_queue_wait(self, duration_ms: int) -> None:
        self.queue_wait_duration_ms += max(0, duration_ms)

    @property
    def actual_input_tokens(self) -> int | None:
        return self._reported_input_total if self.model_calls and self._all_input_reported else None

    @property
    def output_tokens(self) -> int | None:
        return self._reported_output_total if self.model_calls and self._all_output_reported else None

    @property
    def cumulative_provider_tokens(self) -> int | None:
        actual_input, output = self.actual_input_tokens, self.output_tokens
        return actual_input + output if actual_input is not None and output is not None else None


@dataclass(frozen=True, slots=True)
class ExecutionContext:
    request_id: str
    owner_id: str = field(repr=False)
    assistant_domain: AssistantDomain
    workflow_id: str
    conversation_id: str | None
    active_branch_id: str | None
    response_message_id: str | None
    authorized_source_scope: tuple[str, ...]
    runtime_identity: str
    model: ModelConfiguration
    budget: ExecutionBudget
    cancellation: asyncio.Event = field(compare=False, repr=False)
    usage: UsageAccounting = field(compare=False, repr=False)
    events: asyncio.Queue[AgentExecutionEvent] = field(compare=False, repr=False)
    session_token: str = field(default="", compare=False, repr=False)
    lifecycle: ExecutionLifecycle = field(default_factory=ExecutionLifecycle, compare=False, repr=False)


class EventPayload(BaseModel):
    model_config = {"extra": "forbid"}


class ExecutionStartedPayload(EventPayload):
    assistant_domain: AssistantDomain
    workflow_id: str
    model: str


class ModelInferenceStartedPayload(EventPayload):
    model: str
    call_index: int = Field(ge=1)


class AnswerDeltaPayload(EventPayload):
    text: str


class OperationalActivityPayload(EventPayload):
    node: str = Field(min_length=1, max_length=64)
    status: Literal["started", "completed", "failed", "cancelled", "skipped", "unavailable", "rejected"]
    detail: str = Field(default="", max_length=240)
    assistant_id: AssistantDomain | None = None
    workflow_id: str | None = Field(default=None, max_length=80)
    tool_id: str | None = Field(default=None, max_length=80)
    duration_ms: int | None = Field(default=None, ge=0)
    error_category: str | None = Field(default=None, max_length=80)
    tool_budget_used: int | None = Field(default=None, ge=0)
    retrieval_budget_used: int | None = Field(default=None, ge=0)


class UsageReportedPayload(EventPayload):
    estimated_input_tokens: int = Field(ge=0)
    actual_provider_input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    reserved_output_tokens: int = Field(ge=0)
    reserved_input_tokens: int = Field(default=0, ge=0)
    cumulative_estimated_input_tokens: int = Field(default=0, ge=0)
    cumulative_reserved_output_tokens: int = Field(default=0, ge=0)
    remaining_model_calls: int | None = Field(default=None, ge=0)
    remaining_input_tokens: int | None = Field(default=None, ge=0)
    remaining_output_tokens: int | None = Field(default=None, ge=0)
    embedding_calls: int = Field(default=0, ge=0)
    estimated_embedding_input_tokens: int = Field(default=0, ge=0)
    graph_steps: int = Field(default=0, ge=0)
    retrieval_rounds: int = Field(default=0, ge=0)
    reformulations: int = Field(default=0, ge=0)
    cumulative_provider_tokens: int | None = Field(default=None, ge=0)
    model_calls: int = Field(ge=0)
    tool_calls: int = Field(ge=0)
    retrieval_operations: int = Field(ge=0)
    queue_wait_duration_ms: int = Field(ge=0)
    completion_status: Literal["completed", "cancelled", "failed"]


class ExecutionCompletedPayload(EventPayload):
    result: dict[str, Any]


class ExecutionCancelledPayload(EventPayload):
    reason: Literal["user", "client_disconnected", "session_revoked", "deadline", "shutdown"]


class ExecutionFailedPayload(EventPayload):
    code: str = Field(min_length=1, max_length=80)
    message: str = Field(min_length=1, max_length=240)


class ExecutionEventBase(BaseModel):
    request_id: str


class ExecutionStarted(ExecutionEventBase):
    type: Literal["execution.started"] = "execution.started"
    data: ExecutionStartedPayload


class ModelInferenceStarted(ExecutionEventBase):
    type: Literal["model.inference.started"] = "model.inference.started"
    data: ModelInferenceStartedPayload


class AnswerDelta(ExecutionEventBase):
    type: Literal["answer.delta"] = "answer.delta"
    data: AnswerDeltaPayload


class OperationalActivity(ExecutionEventBase):
    type: Literal["operation.activity"] = "operation.activity"
    data: OperationalActivityPayload


class UsageReported(ExecutionEventBase):
    type: Literal["usage.reported"] = "usage.reported"
    data: UsageReportedPayload


class ExecutionCompleted(ExecutionEventBase):
    type: Literal["execution.completed"] = "execution.completed"
    data: ExecutionCompletedPayload


class ExecutionCancelled(ExecutionEventBase):
    type: Literal["execution.cancelled"] = "execution.cancelled"
    data: ExecutionCancelledPayload


class ExecutionFailed(ExecutionEventBase):
    type: Literal["execution.failed"] = "execution.failed"
    data: ExecutionFailedPayload


AgentExecutionEvent: TypeAlias = Annotated[
    ExecutionStarted | ModelInferenceStarted | AnswerDelta | OperationalActivity |
    UsageReported | ExecutionCompleted | ExecutionCancelled | ExecutionFailed,
    Field(discriminator="type"),
]


class WorkflowUpdate(BaseModel):
    """Untrusted adapter signal. Only known operational kinds are streamable."""

    kind: Literal["delta", "activity", "completed"]
    text: str | None = None
    activity: OperationalActivityPayload | None = None
    result: dict[str, Any] | None = None
