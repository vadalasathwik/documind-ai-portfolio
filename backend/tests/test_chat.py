import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest

from app.chat import ChatService, StreamTrace, budget_messages, estimate_text_tokens
from app.errors import ContextTooLarge
from app.agent_runtime.resources import ResourceError
from app.schemas import ChatMessage
from runtime_test_helpers import make_test_settings


class BlockingProvider:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def generate(self, model: str, messages: list[dict[str, str]], options: dict[str, Any], thinking: bool = False) -> dict[str, Any]:
        self.started.set()
        await self.release.wait()
        return {"message": {"content": "done"}}

    async def stream(self, *args: Any, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield {"message": {"content": "one"}}
        await asyncio.Event().wait()


def test_context_budget_trims_old_complete_turns_and_keeps_latest_prompt() -> None:
    settings = make_test_settings(ollama_context_length=600, ollama_max_output_tokens=128)
    messages = [
        ChatMessage(role="user", content="old " * 150),
        ChatMessage(role="assistant", content="answer " * 150),
        ChatMessage(role="user", content="current prompt"),
    ]
    result = budget_messages(messages, "system", settings)
    assert result[0] == {"role": "system", "content": "system"}
    assert result[-1] == {"role": "user", "content": "current prompt"}
    assert len(result) < len(messages) + 1


def test_context_budget_rejects_current_prompt_that_cannot_fit() -> None:
    settings = make_test_settings(ollama_context_length=512, ollama_max_output_tokens=400)
    with pytest.raises(ContextTooLarge):
        budget_messages([ChatMessage(role="user", content="x" * 500)], "system", settings)


def test_context_budget_uses_utf8_bytes_for_non_ascii_prompts() -> None:
    settings = make_test_settings(ollama_context_length=512, ollama_max_output_tokens=256)
    with pytest.raises(ContextTooLarge):
        budget_messages([ChatMessage(role="user", content="界" * 100)], "system", settings)


def test_context_estimate_uses_utf8_bytes_and_rejects_request_exceeding_budget() -> None:
    assert estimate_text_tokens("a界🙂") == len("a界🙂".encode("utf-8"))
    settings = make_test_settings(ollama_context_length=512, ollama_max_output_tokens=256)
    with pytest.raises(ContextTooLarge):
        budget_messages([ChatMessage(role="user", content="x" * 300)], "system", settings)


def test_provider_metrics_calculate_rate_and_omit_missing_or_invalid_values() -> None:
    metrics = ChatService._metrics({
        "eval_count": 20,
        "eval_duration": 500_000_000,
        "load_duration": 1_250_000,
        "prompt_eval_count": 12,
    }, 450, 100)
    assert metrics.tokens_per_second == 40
    assert metrics.model_load_duration_ms == 1
    assert metrics.prompt_tokens == 12
    assert metrics.time_to_first_token_ms == 100

    unavailable = ChatService._metrics({"eval_count": 3, "eval_duration": 0, "load_duration": -1}, 0, None)
    assert unavailable.tokens_per_second is None
    assert unavailable.model_load_duration_ms is None
    assert unavailable.prompt_tokens is None


@pytest.mark.asyncio
async def test_cancellation_releases_inference_slot() -> None:
    provider = BlockingProvider()
    settings = make_test_settings(concurrency_wait_seconds=0.05)
    service = ChatService(settings, provider)  # type: ignore[arg-type]
    trace = StreamTrace()
    streaming = service.stream([ChatMessage(role="user", content="hello")], trace)
    await anext(streaming)
    await streaming.aclose()
    assert service.resources.inference.active_count == 0
    assert trace.inference_duration_ms is not None


@pytest.mark.asyncio
async def test_concurrency_wait_is_bounded() -> None:
    provider = BlockingProvider()
    settings = make_test_settings(concurrency_wait_seconds=0.02)
    service = ChatService(settings, provider)  # type: ignore[arg-type]
    first = asyncio.create_task(service.complete([ChatMessage(role="user", content="first")]))
    await provider.started.wait()
    with pytest.raises(ResourceError) as caught:
        await service.complete([ChatMessage(role="user", content="second")])
    assert caught.value.code == "queue_timeout"
    provider.release.set()
    await first
    assert service.resources.inference.active_count == 0
