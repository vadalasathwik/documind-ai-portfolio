"""Deterministic in-process providers and controls for isolated browser tests only."""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
import threading
from collections.abc import AsyncIterator
from typing import Any

_guard = threading.Lock()
_state: dict[str, Any] = {"embed_calls": 0, "chat_started": 0, "chat_completed": 0,
                          "chat_interrupted": 0, "active_streams": 0, "delay_next_ms": 0}


def configure_next_delay(delay_ms: int) -> None:
    with _guard:
        _state["delay_next_ms"] = max(0, min(5000, delay_ms))


def state_snapshot() -> dict[str, int]:
    with _guard:
        return {key: int(value) for key, value in _state.items()}


def _take_delay() -> int:
    with _guard:
        value = int(_state["delay_next_ms"])
        _state["delay_next_ms"] = 0
        return value


def _embedding(text: str) -> list[float]:
    vector = [0.0] * 768
    for token in re.findall(r"[a-z0-9.]+", text.lower()):
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        index = int.from_bytes(digest[:4], "big") % len(vector)
        vector[index] += 1.0 if digest[4] & 1 else -1.0
    length = math.sqrt(sum(item * item for item in vector))
    if length == 0:
        vector[0] = 1.0
        return vector
    return [item / length for item in vector]


class SyntheticEmbeddingProvider:
    """768-dimensional deterministic test vectors; never contacts Ollama."""

    def __init__(self, settings: Any, _resources: Any = None) -> None:
        self.settings = settings

    async def model_identity(self) -> tuple[str, str]:
        return self.settings.ollama_embedding_model, "synthetic-test-provider-v1"

    async def embed_batch(self, texts: list[str], _task: str, *, cancellation: asyncio.Event | None = None) -> list[list[float]]:
        if cancellation and cancellation.is_set():
            raise asyncio.CancelledError
        with _guard:
            _state["embed_calls"] += 1
        return [_embedding(text) for text in texts]

    async def close(self) -> None:
        return


class SyntheticGenerationProvider:
    """Grounded fixed answer with cancellable delay and no prompt logging."""

    def __init__(self) -> None:
        self._answer = "The synthetic report states Sodium is 140 mmol/L [S1]."

    async def close(self) -> None:
        return

    async def list_models(self) -> list[dict[str, str]]:
        return [{"name": "qwen3.5:9b", "digest": "synthetic-test-provider-v1"}]

    async def model_available(self, model: str) -> bool:
        return model == "qwen3.5:9b"

    async def generate(self, _model: str, _messages: list[dict[str, Any]], _options: dict[str, Any],
                       _thinking: bool = False, **_kwargs: Any) -> dict[str, Any]:
        with _guard:
            _state["chat_started"] += 1
            _state["chat_completed"] += 1
        return {"message": {"role": "assistant", "content": self._answer}, "done": True,
                "prompt_eval_count": 12, "eval_count": 11, "eval_duration": 1_000_000_000,
                "load_duration": 0}

    async def stream(self, _model: str, _messages: list[dict[str, Any]], _options: dict[str, Any],
                     _thinking: bool = False, *, cancellation: asyncio.Event | None = None,
                     **_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        with _guard:
            _state["chat_started"] += 1
            _state["active_streams"] += 1
        delay = _take_delay()
        completed = False
        try:
            for piece in (self._answer[:30], self._answer[30:]):
                if cancellation and cancellation.is_set():
                    raise asyncio.CancelledError
                if delay:
                    try:
                        if cancellation:
                            await asyncio.wait_for(cancellation.wait(), timeout=delay / 1000)
                            raise asyncio.CancelledError
                        await asyncio.sleep(delay / 1000)
                    except TimeoutError:
                        pass
                yield {"message": {"role": "assistant", "content": piece}, "done": False}
            if cancellation and cancellation.is_set():
                raise asyncio.CancelledError
            completed = True
            yield {"message": {"role": "assistant", "content": ""}, "done": True,
                   "prompt_eval_count": 12, "eval_count": 11, "eval_duration": 1_000_000_000,
                   "load_duration": 0}
        finally:
            with _guard:
                _state["active_streams"] -= 1
                _state["chat_completed" if completed else "chat_interrupted"] += 1
