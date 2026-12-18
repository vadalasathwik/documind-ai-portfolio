"""Conversation budgeting and generation orchestration."""

import asyncio
import math
import time
import uuid
import anyio
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass, field
from typing import Any, TypeVar

from pydantic import BaseModel

from .config import Settings
from .errors import ContextTooLarge, ExecutionBudgetExceeded, InferenceBusy, InvalidProviderResponse
from .model_providers import GenerationProvider
from .schemas import ChatMessage, InferenceMetrics
from .agent_runtime.contracts import (
    ModelInferenceStarted, ModelInferenceStartedPayload, OperationalActivity, OperationalActivityPayload,
)
from .agent_runtime.resources import (
    BackgroundCallBudget, ResourceController, ResourceLease, current_background_budget,
    current_inference_owner, current_inference_request, current_resource_cancellation,
)

StructuredModel = TypeVar("StructuredModel", bound=BaseModel)


def estimate_text_tokens(text: str) -> int:
    """Return a conservative estimate based on UTF-8 bytes, not a tokenizer count."""
    return len(text.encode("utf-8"))


@dataclass
class StreamTrace:
    first_token_ms: int | None = None
    inference_duration_ms: int | None = None
    queue_wait_duration_ms: int | None = None
    final_response: dict[str, Any] = field(default_factory=dict)


def budget_messages(messages: list[ChatMessage], system_prompt: str, settings: Settings) -> list[dict[str, str]]:
    """Keep recent turns within a conservative UTF-8 byte upper-bound budget.

    This favors safety over filling the window because no Qwen tokenizer is bundled.
    """
    margin = math.ceil(settings.ollama_context_length * settings.resource_context_safety_margin_percent / 100)
    budget = settings.ollama_context_length - settings.ollama_max_output_tokens - margin
    system = {"role": "system", "content": system_prompt}
    if estimate_text_tokens(system_prompt) >= budget:
        raise ContextTooLarge

    latest = messages[-1]
    if latest.role != "user" or estimate_text_tokens(latest.content) + estimate_text_tokens(system_prompt) >= budget:
        raise ContextTooLarge

    kept: list[ChatMessage] = []
    used = estimate_text_tokens(system_prompt) + 32
    # Iterate newest first; retain a trailing user message and complete pairs only.
    for message in reversed(messages):
        cost = max(1, estimate_text_tokens(message.content)) + 32
        if used + cost > budget:
            break
        kept.append(message)
        used += cost
    kept.reverse()
    if not kept or kept[-1].role != "user":
        raise ContextTooLarge
    # A history must be valid role order after truncation. Retain only from the last user turn.
    first_user = next((index for index, item in enumerate(kept) if item.role == "user"), len(kept))
    kept = kept[first_user:]
    for index, message in enumerate(kept):
        if index == 0 and message.role != "user":
            raise ContextTooLarge
        if index and kept[index - 1].role == message.role:
            raise ContextTooLarge
    return [system, *[message.model_dump() for message in kept]]


@dataclass(slots=True)
class ModelCallReservation:
    context: Any
    background_budget: BackgroundCallBudget | None
    owner_id: str | None
    reservation_id: str
    estimated_input_tokens: int
    output_limit: int
    finalized: bool = False


class ChatService:
    def __init__(self, settings: Settings, provider: GenerationProvider, resources: ResourceController | None = None) -> None:
        self.settings = settings
        self.provider = provider
        self.resources = resources or ResourceController(settings)

    def _messages(self, messages: list[ChatMessage]) -> list[dict[str, str]]:
        return budget_messages(messages, self.settings.system_prompt, self.settings)

    def _options(self, output_limit: int | None = None) -> dict[str, Any]:
        return {
            "num_ctx": self.settings.ollama_context_length,
            "num_predict": output_limit or self.settings.ollama_max_output_tokens,
            "temperature": self.settings.ollama_temperature,
        }

    async def _acquire(self) -> tuple[int, ResourceLease]:
        context = self._execution_context()
        background = current_background_budget.get() if context is None else None
        owner_id = context.owner_id if context is not None else current_inference_owner.get()
        was_queued = bool(owner_id and self.resources.inference.would_queue(owner_id))
        if context is not None and was_queued:
            context.events.put_nowait(OperationalActivity(
                request_id=context.request_id,
                data=OperationalActivityPayload(
                    node="inference_admission", status="started", detail="Waiting for local model capacity."
                ),
            ))
        lease, waited = await self.resources.inference.acquire(
            owner_id or "local-background", context.cancellation if context is not None else (background.cancellation if background else current_resource_cancellation.get()),
        )
        if context is not None:
            context.usage.record_queue_wait(waited)
            if was_queued:
                context.events.put_nowait(OperationalActivity(
                    request_id=context.request_id,
                    data=OperationalActivityPayload(
                        node="inference_admission", status="completed",
                        detail=f"Local model capacity admitted after {waited} ms.", duration_ms=waited,
                    ),
                ))
        return waited, lease

    @staticmethod
    def _execution_context():
        from .agent_runtime.runtime import current_execution_context
        return current_execution_context.get()

    async def _begin_model_call(self, messages: list[dict[str, Any]], requested_output: int | None = None) -> ModelCallReservation:
        context = self._execution_context()
        background = current_background_budget.get() if context is None else None
        owner_id = context.owner_id if context is not None else current_inference_owner.get()
        request_id = context.request_id if context is not None else (current_inference_request.get() or uuid.uuid4().hex)
        estimate = sum(estimate_text_tokens(str(item.get("content", ""))) + 32 for item in messages)
        margin = math.ceil(self.settings.ollama_context_length * self.settings.resource_context_safety_margin_percent / 100)
        per_call_limit = self.settings.ollama_context_length - self.settings.ollama_max_output_tokens - margin
        if estimate > per_call_limit:
            raise ContextTooLarge
        output_limit = min(requested_output or self.settings.ollama_max_output_tokens, self.settings.ollama_max_output_tokens)
        if context is not None:
            usage, budget = context.usage, context.budget
            if usage.model_calls >= budget.max_model_calls:
                raise ExecutionBudgetExceeded
            if usage.consumed_input_tokens + usage.reserved_input_tokens + estimate > budget.max_cumulative_input_tokens:
                raise ExecutionBudgetExceeded
            output_remaining = budget.max_cumulative_output_tokens - usage.consumed_output_tokens - usage.reserved_output_tokens
            output_limit = min(output_limit, output_remaining)
            if output_limit <= 0:
                raise ExecutionBudgetExceeded
        elif background is not None:
            if background.model_calls >= background.max_model_calls:
                raise ExecutionBudgetExceeded
            input_remaining = background.max_input_tokens - background.consumed_input_tokens - background.reserved_input_tokens
            output_remaining = background.max_output_tokens - background.consumed_output_tokens - background.reserved_output_tokens
            if estimate > input_remaining or output_remaining <= 0:
                raise ExecutionBudgetExceeded
            output_limit = min(output_limit, output_remaining)
        reservation_id = f"{request_id}:{context.usage.model_calls + 1 if context is not None else uuid.uuid4().hex}"
        if owner_id:
            await self.resources.quotas.reserve_tokens(owner_id, request_id, reservation_id, estimate, output_limit)
        if context is not None:
            usage.begin_model_call(estimate, output_limit)
            context.events.put_nowait(ModelInferenceStarted(
                request_id=context.request_id,
                data=ModelInferenceStartedPayload(model=context.model.generation_model, call_index=usage.model_calls),
            ))
        elif background is not None:
            background.reserve(estimate, output_limit)
        return ModelCallReservation(context, background, owner_id, reservation_id, estimate, output_limit)

    async def _finish_model_call(self, reservation: ModelCallReservation, response: dict[str, Any] | None) -> None:
        if reservation.finalized:
            return
        reservation.finalized = True
        prompt = response.get("prompt_eval_count") if response is not None else None
        output = response.get("eval_count") if response is not None else None
        prompt = prompt if isinstance(prompt, int) and not isinstance(prompt, bool) and prompt >= 0 else None
        output = output if isinstance(output, int) and not isinstance(output, bool) and output >= 0 else None
        if reservation.context is not None:
            if response is not None:
                reservation.context.usage.record_provider_usage(response)
            reservation.context.usage.reconcile_model_call(
                reservation.estimated_input_tokens, reservation.output_limit, prompt, output,
            )
        elif reservation.background_budget is not None:
            reservation.background_budget.reconcile(
                reservation.estimated_input_tokens, reservation.output_limit, prompt, output,
            )
        await self.resources.quotas.reconcile_tokens(reservation.reservation_id, prompt, output)

    async def _finalize_stream_call(
        self, lease: ResourceLease, reservation: ModelCallReservation | None, response: dict[str, Any] | None,
    ) -> None:
        # Cancellation must not interrupt durable usage reconciliation or skip
        # releasing the inference lease after the provider has stopped.
        with anyio.CancelScope(shield=True):
            try:
                if reservation is not None:
                    await self._finish_model_call(reservation, response)
            finally:
                await lease.release()

    @staticmethod
    def _cancellation_kwargs(context: Any) -> dict[str, Any]:
        if context is not None:
            return {"cancellation": context.cancellation}
        background = current_background_budget.get()
        return {"cancellation": background.cancellation} if background is not None else {}

    async def complete(self, messages: list[ChatMessage]) -> tuple[str, InferenceMetrics]:
        provider_messages = self._messages(messages)
        queue_wait_ms, lease = await self._acquire()
        started = time.perf_counter()
        reservation: ModelCallReservation | None = None
        response: dict[str, Any] | None = None
        try:
            reservation = await self._begin_model_call(provider_messages)
            response = await self.provider.generate(self.settings.ollama_model, provider_messages, self._options(reservation.output_limit), self.settings.ollama_thinking, **self._cancellation_kwargs(reservation.context))
        finally:
            if reservation is not None:
                await self._finish_model_call(reservation, response)
            await lease.release()
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        content = response["message"]["content"]
        return content, self._metrics(response, elapsed_ms, None).model_copy(update={"queue_wait_duration_ms": queue_wait_ms})

    async def complete_with_system(self, messages: list[dict[str, str]], system_prompt: str, max_output_tokens: int = 512) -> str:
        text, _response, _duration = await self.complete_with_system_usage(messages, system_prompt, max_output_tokens)
        return text

    async def complete_with_system_usage(self, messages: list[dict[str, str]], system_prompt: str, max_output_tokens: int = 512) -> tuple[str, dict[str, Any], int]:
        """Run bounded local inference through the same semaphore as chat."""
        bounded = [{"role": "system", "content": system_prompt}, *messages]
        output_cap = min(max_output_tokens, self.settings.ollama_max_output_tokens)
        if sum(estimate_text_tokens(item["content"]) + 32 for item in bounded) + output_cap >= self.settings.ollama_context_length:
            raise ContextTooLarge
        _, lease = await self._acquire()
        started = time.perf_counter()
        reservation: ModelCallReservation | None = None
        response: dict[str, Any] | None = None
        try:
            reservation = await self._begin_model_call(bounded, max_output_tokens)
            response = await self.provider.generate(
                self.settings.ollama_model, bounded,
                self._options(reservation.output_limit),
                self.settings.ollama_thinking, **self._cancellation_kwargs(reservation.context),
            )
        finally:
            if reservation is not None:
                await self._finish_model_call(reservation, response)
            await lease.release()
        return response["message"]["content"], response, round((time.perf_counter() - started) * 1000)

    async def complete_custom(self, messages: list[dict[str, str]]) -> tuple[str, dict[str, Any], int]:
        if not messages or messages[0].get("role") != "system":
            raise ContextTooLarge
        prompt_bytes = sum(estimate_text_tokens(message.get("content", "")) + 32 for message in messages)
        if prompt_bytes + self.settings.ollama_max_output_tokens > self.settings.ollama_context_length:
            raise ContextTooLarge
        _, lease = await self._acquire()
        started = time.perf_counter()
        reservation: ModelCallReservation | None = None
        response: dict[str, Any] | None = None
        try:
            reservation = await self._begin_model_call(messages)
            response = await self.provider.generate(self.settings.ollama_model, messages, self._options(reservation.output_limit), self.settings.ollama_thinking, **self._cancellation_kwargs(reservation.context))
        finally:
            if reservation is not None:
                await self._finish_model_call(reservation, response)
            await lease.release()
        return response["message"]["content"], response, round((time.perf_counter() - started) * 1000)

    async def complete_structured(
        self,
        messages: list[dict[str, str]],
        output_model: type[StructuredModel],
        max_output_tokens: int | None = None,
    ) -> tuple[StructuredModel, dict[str, Any], int]:
        """Request JSON through Ollama's schema format and validate it locally."""
        if not messages or messages[0].get("role") != "system":
            raise ContextTooLarge
        prompt_bytes = sum(estimate_text_tokens(message.get("content", "")) + 32 for message in messages)
        requested_output = min(max_output_tokens or self.settings.ollama_max_output_tokens, self.settings.ollama_max_output_tokens)
        margin = math.ceil(self.settings.ollama_context_length * self.settings.resource_context_safety_margin_percent / 100)
        if prompt_bytes + requested_output + margin > self.settings.ollama_context_length:
            raise ContextTooLarge
        _, lease = await self._acquire()
        started = time.perf_counter()
        reservation: ModelCallReservation | None = None
        response: dict[str, Any] | None = None
        try:
            reservation = await self._begin_model_call(messages, requested_output)
            response = await self.provider.generate(
                self.settings.ollama_model, messages, self._options(reservation.output_limit), self.settings.ollama_thinking,
                response_format=output_model.model_json_schema(), **self._cancellation_kwargs(reservation.context),
            )
        finally:
            if reservation is not None:
                await self._finish_model_call(reservation, response)
            await lease.release()
        duration_ms = round((time.perf_counter() - started) * 1000)
        try:
            parsed = output_model.model_validate_json(response["message"]["content"])
        except Exception as exc:
            raise InvalidProviderResponse(provider_metrics=response,
                response_duration_ms=round((time.perf_counter() - started) * 1000)) from exc
        return parsed, response, duration_ms

    async def request_tool_calls(
        self,
        messages: list[dict[str, str]],
        tools: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], dict[str, Any], int]:
        """Request proposed tool calls; callers must still authorize and validate each call."""
        if not messages or messages[0].get("role") != "system" or not tools:
            raise ContextTooLarge
        prompt_bytes = sum(estimate_text_tokens(message.get("content", "")) + 32 for message in messages)
        if prompt_bytes + self.settings.ollama_max_output_tokens > self.settings.ollama_context_length:
            raise ContextTooLarge
        _, lease = await self._acquire()
        started = time.perf_counter()
        reservation: ModelCallReservation | None = None
        response: dict[str, Any] | None = None
        try:
            reservation = await self._begin_model_call(messages)
            response = await self.provider.generate(
                self.settings.ollama_model, messages, self._options(reservation.output_limit), self.settings.ollama_thinking,
                tools=tools, **self._cancellation_kwargs(reservation.context),
            )
        finally:
            if reservation is not None:
                await self._finish_model_call(reservation, response)
            await lease.release()
        duration_ms = round((time.perf_counter() - started) * 1000)
        raw_calls = response["message"].get("tool_calls", [])
        if not isinstance(raw_calls, list) or any(not isinstance(item, dict) for item in raw_calls):
            raise InvalidProviderResponse
        return raw_calls, response, duration_ms

    async def stream(self, messages: list[ChatMessage], trace: StreamTrace) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        provider_messages = self._messages(messages)
        trace.queue_wait_duration_ms, lease = await self._acquire()
        started = time.perf_counter()
        reservation: ModelCallReservation | None = None
        try:
            reservation = await self._begin_model_call(provider_messages)
            async for chunk in self.provider.stream(self.settings.ollama_model, provider_messages, self._options(reservation.output_limit), self.settings.ollama_thinking, **self._cancellation_kwargs(reservation.context)):
                trace.final_response = chunk
                message = chunk.get("message")
                if message is not None and not isinstance(message, dict):
                    raise InvalidProviderResponse
                delta = message.get("content", "") if isinstance(message, dict) else ""
                if not isinstance(delta, str):
                    raise InvalidProviderResponse
                if delta and trace.first_token_ms is None:
                    trace.first_token_ms = round((time.perf_counter() - started) * 1000)
                yield delta, chunk
        finally:
            trace.inference_duration_ms = round((time.perf_counter() - started) * 1000)
            await self._finalize_stream_call(lease, reservation, trace.final_response or None)

    async def stream_custom(self, messages: list[dict[str, str]], trace: StreamTrace) -> AsyncGenerator[tuple[str, dict[str, Any]], None]:
        """Stream a caller-built system/context prompt through chat's shared limit."""
        if not messages or messages[0].get("role") != "system":
            raise ContextTooLarge
        if sum(estimate_text_tokens(message.get("content", "")) + 32 for message in messages) + self.settings.ollama_max_output_tokens > self.settings.ollama_context_length:
            raise ContextTooLarge
        trace.queue_wait_duration_ms, lease = await self._acquire()
        started = time.perf_counter()
        reservation: ModelCallReservation | None = None
        try:
            reservation = await self._begin_model_call(messages)
            async for chunk in self.provider.stream(self.settings.ollama_model, messages, self._options(reservation.output_limit), self.settings.ollama_thinking, **self._cancellation_kwargs(reservation.context)):
                trace.final_response = chunk
                message = chunk.get("message")
                if message is not None and not isinstance(message, dict):
                    raise InvalidProviderResponse
                delta = message.get("content", "") if isinstance(message, dict) else ""
                if not isinstance(delta, str):
                    raise InvalidProviderResponse
                if delta and trace.first_token_ms is None:
                    trace.first_token_ms = round((time.perf_counter() - started) * 1000)
                yield delta, chunk
        finally:
            trace.inference_duration_ms = round((time.perf_counter() - started) * 1000)
            await self._finalize_stream_call(lease, reservation, trace.final_response or None)

    @staticmethod
    def _metrics(response: dict[str, Any], duration_ms: int, ttft_ms: int | None) -> InferenceMetrics:
        count = response.get("eval_count")
        eval_ns = response.get("eval_duration")
        rate = None
        if isinstance(count, int) and isinstance(eval_ns, int) and eval_ns > 0:
            rate = round(count / (eval_ns / 1_000_000_000), 2)
        load_ns = response.get("load_duration")
        prompt_tokens = response.get("prompt_eval_count")
        return InferenceMetrics(
            backend_inference_duration_ms=duration_ms,
            time_to_first_token_ms=ttft_ms,
            model_load_duration_ms=round(load_ns / 1_000_000) if isinstance(load_ns, int) and load_ns >= 0 else None,
            generated_tokens=count if isinstance(count, int) else None,
            prompt_tokens=prompt_tokens if isinstance(prompt_tokens, int) else None,
            tokens_per_second=rate,
        )
