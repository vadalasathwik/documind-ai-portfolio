"""Typed, capability-separated contracts for local model providers."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class GenerationProvider(Protocol):
    """Text generation capability; embedding consumers do not depend on it."""

    async def generate(
        self,
        model: str,
        messages: list[dict[str, Any]],
        options: dict[str, Any],
        thinking: bool = False,
        *,
        response_format: str | dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
        cancellation: asyncio.Event | None = None,
    ) -> dict[str, Any]: ...

    def stream(
        self,
        model: str,
        messages: list[dict[str, Any]],
        options: dict[str, Any],
        thinking: bool = False,
        *,
        cancellation: asyncio.Event | None = None,
    ) -> AsyncIterator[dict[str, Any]]: ...

    async def close(self) -> None: ...


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Vector embedding capability with its own lifecycle and model identity."""

    async def embed_batch(self, texts: list[str], task: str) -> list[list[float]]: ...
    async def model_identity(self) -> tuple[str, str]: ...
    async def close(self) -> None: ...


@runtime_checkable
class ModelAvailabilityProvider(Protocol):
    async def list_models(self) -> list[dict[str, Any]]: ...
    async def model_available(self, model: str) -> bool: ...
