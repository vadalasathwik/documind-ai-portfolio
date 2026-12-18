"""Async adapter for the local Ollama REST API."""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from .errors import (
    InvalidProviderResponse,
    ModelUnavailable,
    ProviderTimeout,
    ProviderUnavailable,
)


class OllamaProvider:
    def __init__(self, base_url: str, timeout_seconds: float) -> None:
        self._base_url = base_url
        self._client = httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(timeout_seconds, connect=min(timeout_seconds, 5.0)),
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def list_models(self) -> list[dict[str, Any]]:
        try:
            response = await self._client.get("/api/tags")
            response.raise_for_status()
            try:
                payload = response.json()
            except ValueError as exc:
                raise InvalidProviderResponse from exc
            models = payload.get("models")
            if not isinstance(models, list):
                raise InvalidProviderResponse
            return [item for item in models if isinstance(item, dict)]
        except httpx.TimeoutException as exc:
            raise ProviderTimeout from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderUnavailable from exc

    async def model_available(self, model: str) -> bool:
        return any(item.get("name") == model for item in await self.list_models())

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
    ) -> dict[str, Any]:
        body = {"model": model, "messages": messages, "stream": False, "think": thinking, "options": options}
        if response_format is not None:
            body["format"] = response_format
        if tools is not None:
            body["tools"] = tools
        try:
            response = await self._await_cancelable(self._client.post("/api/chat", json=body), cancellation)
            if response.status_code == 404:
                raise ModelUnavailable
            response.raise_for_status()
            try:
                payload = response.json()
            except ValueError as exc:
                raise InvalidProviderResponse from exc
            if not isinstance(payload, dict) or not isinstance(payload.get("message"), dict):
                raise InvalidProviderResponse
            if not isinstance(payload["message"].get("content"), str):
                raise InvalidProviderResponse
            tool_calls = payload["message"].get("tool_calls")
            if tool_calls is not None and (not isinstance(tool_calls, list) or any(not isinstance(item, dict) for item in tool_calls)):
                raise InvalidProviderResponse
            return payload
        except httpx.TimeoutException as exc:
            raise ProviderTimeout from exc
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise ModelUnavailable from exc
            raise ProviderUnavailable from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderUnavailable from exc

    async def stream(
        self,
        model: str,
        messages: list[dict[str, Any]],
        options: dict[str, Any],
        thinking: bool = False,
        *,
        cancellation: asyncio.Event | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        body = {"model": model, "messages": messages, "stream": True, "think": thinking, "options": options}
        saw_final_chunk = False
        try:
            async with self._client.stream("POST", "/api/chat", json=body) as response:
                if response.status_code == 404:
                    raise ModelUnavailable
                response.raise_for_status()
                lines = response.aiter_lines()
                while True:
                    try:
                        line = await self._anext_cancelable(lines, cancellation)
                    except StopAsyncIteration:
                        break
                    if not line:
                        continue
                    try:
                        chunk = json.loads(line)
                    except json.JSONDecodeError as exc:
                        raise InvalidProviderResponse from exc
                    if not isinstance(chunk, dict):
                        raise InvalidProviderResponse
                    if isinstance(chunk.get("error"), str):
                        if "not found" in chunk["error"].lower():
                            raise ModelUnavailable
                        raise ProviderUnavailable
                    if chunk.get("done") is True:
                        saw_final_chunk = True
                    yield chunk
                if not saw_final_chunk:
                    raise InvalidProviderResponse
        except httpx.TimeoutException as exc:
            raise ProviderTimeout from exc
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise ModelUnavailable from exc
            raise ProviderUnavailable from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailable from exc

    @staticmethod
    async def _await_cancelable(awaitable: Any, cancellation: asyncio.Event | None) -> Any:
        if cancellation is None:
            return await awaitable
        if cancellation.is_set():
            if hasattr(awaitable, "close"):
                awaitable.close()
            raise asyncio.CancelledError
        request = asyncio.create_task(awaitable)
        stopped = asyncio.create_task(cancellation.wait())
        try:
            done, _ = await asyncio.wait({request, stopped}, return_when=asyncio.FIRST_COMPLETED)
            if stopped in done and cancellation.is_set():
                request.cancel()
                await asyncio.gather(request, return_exceptions=True)
                raise asyncio.CancelledError
            return await request
        finally:
            stopped.cancel()
            await asyncio.gather(stopped, return_exceptions=True)

    @classmethod
    async def _anext_cancelable(cls, iterator: Any, cancellation: asyncio.Event | None) -> Any:
        if cancellation is None:
            return await anext(iterator)
        return await cls._await_cancelable(anext(iterator), cancellation)
