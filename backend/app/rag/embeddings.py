"""Validated async Ollama /api/embed client for Nomic retrieval vectors."""

import asyncio
import math
import uuid
from typing import Any, Literal

import httpx

from ..config import Settings
from ..agent_runtime.resources import ResourceController, current_inference_owner, current_resource_cancellation
from ..agent_runtime.runtime import current_execution_context
from .errors import RagError

TaskPrefix = Literal["search_document", "search_query"]


class OllamaEmbeddingProvider:
    def __init__(self, settings: Settings, resources: ResourceController | None = None) -> None:
        self.settings = settings
        self.resources = resources or ResourceController(settings)
        self.client = httpx.AsyncClient(base_url=settings.ollama_base_url, timeout=settings.ollama_timeout_seconds)

    async def close(self) -> None:
        await self.client.aclose()

    async def model_identity(self) -> tuple[str, str]:
        try:
            response = await self.client.get("/api/tags")
            response.raise_for_status()
            payload = response.json()
            models = payload.get("models")
            if not isinstance(models, list):
                raise ValueError("models missing")
            item = next((entry for entry in models if isinstance(entry, dict) and entry.get("name") == self.settings.ollama_embedding_model), None)
            if item is None:
                raise RagError("embedding_model_unavailable", "The configured local embedding model is not installed.", 503)
            digest = item.get("digest")
            if not isinstance(digest, str) or not digest:
                raise ValueError("digest missing")
            return self.settings.ollama_embedding_model, digest
        except RagError:
            raise
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            raise RagError("embedding_provider_unavailable", "The local Ollama embedding service is unavailable.", 503) from exc

    async def embed_batch(
        self, texts: list[str], task: TaskPrefix, *, cancellation: asyncio.Event | None = None,
    ) -> list[list[float]]:
        if not texts or len(texts) > self.settings.embedding_batch_size:
            raise RagError("invalid_embedding_batch", "Embedding batches must contain between 1 and the configured batch size of inputs.", 413)
        if any(not text or not text.strip() for text in texts):
            raise RagError("empty_embedding_input", "Empty text cannot be embedded.")
        prefix = f"{task}: "
        inputs = [prefix + text for text in texts]
        byte_limit = self.settings.embedding_context_tokens * 4
        if any(len(item.encode("utf-8")) > byte_limit for item in inputs):
            raise RagError("embedding_input_too_large", "An embedding input exceeds the conservative byte limit. Shorten or rechunk it first.", 413)
        lease = None
        owner_id = current_inference_owner.get()
        execution = current_execution_context.get()
        cancellation = cancellation or (execution.cancellation if execution is not None else current_resource_cancellation.get())
        if cancellation is not None and cancellation.is_set():
            raise asyncio.CancelledError
        request_id = execution.request_id if execution is not None else None
        if request_id is None:
            from ..agent_runtime.resources import current_inference_request
            request_id = current_inference_request.get()
        estimated_input = sum(math.ceil(len(item.encode("utf-8")) / 3) for item in inputs)
        reservation_id = f"{request_id}:embedding:{uuid.uuid4().hex}" if request_id else None
        reserved = False
        inference_started = False
        try:
            if owner_id and request_id and reservation_id:
                await self.resources.quotas.reserve_tokens(owner_id, request_id, reservation_id, estimated_input, 0)
                reserved = True
            if cancellation is not None and cancellation.is_set():
                raise asyncio.CancelledError
            lease, _ = await self.resources.inference.acquire(
                owner_id or "local-embedding", cancellation,
            )
            if execution is not None:
                execution.usage.embedding_calls += 1
                execution.usage.estimated_embedding_input_tokens += sum(len(item.encode("utf-8")) for item in inputs)
            for attempt in range(self.settings.embedding_retry_count + 1):
                if cancellation is not None and cancellation.is_set():
                    raise asyncio.CancelledError
                try:
                    inference_started = True
                    response = await _await_cancellable(self.client.post("/api/embed", json={
                        "model": self.settings.ollama_embedding_model,
                        "input": inputs,
                        "truncate": False,
                    }), cancellation)
                    if response.status_code in {429, 502, 503, 504} and attempt < self.settings.embedding_retry_count:
                        await _sleep_cancellable(0.2 * (attempt + 1), cancellation)
                        continue
                    response.raise_for_status()
                    payload = response.json()
                    vectors = payload.get("embeddings")
                    if not isinstance(vectors, list) or len(vectors) != len(inputs):
                        raise RagError("invalid_embedding_response", "Ollama returned the wrong number of embeddings.", 502)
                    return [self._validate_vector(vector) for vector in vectors]
                except asyncio.CancelledError:
                    raise
                except RagError:
                    raise
                except httpx.TimeoutException as exc:
                    if attempt < self.settings.embedding_retry_count:
                        await _sleep_cancellable(0.2 * (attempt + 1), cancellation)
                        continue
                    raise RagError("embedding_timeout", "The local embedding model took too long to respond.", 504) from exc
                except httpx.HTTPStatusError as exc:
                    raise RagError("embedding_request_failed", "Ollama rejected the embedding request. Check model context limits.", 502) from exc
                except (httpx.HTTPError, ValueError, TypeError) as exc:
                    if attempt < self.settings.embedding_retry_count and isinstance(exc, httpx.ConnectError):
                        await _sleep_cancellable(0.2 * (attempt + 1), cancellation)
                        continue
                    raise RagError("embedding_provider_unavailable", "The local embedding service is unavailable.", 503) from exc
        finally:
            try:
                if reserved and reservation_id:
                    await self.resources.quotas.reconcile_tokens(
                        reservation_id, None if inference_started else 0, None if inference_started else 0,
                    )
            finally:
                if lease is not None:
                    await lease.release()
        raise RagError("embedding_request_failed", "The embedding request did not complete.", 502)

    @staticmethod
    def _validate_vector(value: Any) -> list[float]:
        if not isinstance(value, list) or len(value) != 768:
            raise RagError("invalid_embedding_dimensions", "The local embedding model did not return 768 dimensions.", 502)
        try:
            vector = [float(number) for number in value]
        except (ValueError, TypeError) as exc:
            raise RagError("invalid_embedding_values", "The embedding response contained non-numeric values.", 502) from exc
        if not all(math.isfinite(number) for number in vector):
            raise RagError("invalid_embedding_values", "The embedding response contained non-finite values.", 502)
        return vector


async def _await_cancellable(awaitable: Any, cancellation: asyncio.Event | None) -> Any:
    if cancellation is None:
        return await awaitable
    if cancellation.is_set():
        if hasattr(awaitable, "close"):
            awaitable.close()
        raise asyncio.CancelledError
    operation = asyncio.create_task(awaitable)
    stopped = asyncio.create_task(cancellation.wait())
    try:
        done, _ = await asyncio.wait({operation, stopped}, return_when=asyncio.FIRST_COMPLETED)
        if stopped in done and cancellation.is_set():
            operation.cancel()
            await asyncio.gather(operation, return_exceptions=True)
            raise asyncio.CancelledError
        return await operation
    finally:
        stopped.cancel()
        await asyncio.gather(stopped, return_exceptions=True)


async def _sleep_cancellable(seconds: float, cancellation: asyncio.Event | None) -> None:
    if cancellation is None:
        await asyncio.sleep(seconds)
        return
    if cancellation.is_set():
        raise asyncio.CancelledError
    try:
        await asyncio.wait_for(cancellation.wait(), timeout=seconds)
    except TimeoutError:
        return
    raise asyncio.CancelledError
