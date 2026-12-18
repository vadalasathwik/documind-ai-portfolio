"""Isolated live-Ollama instrumentation; routes expose metadata only."""

from __future__ import annotations

import asyncio
import math
import json
import time
from collections import Counter
from threading import Lock
from typing import Any
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

import app.main as application
from app.config import Settings
from app.medical.rag import medical_rag_id
from app.medical.qa import MedicalRetrievalService
from app.ollama import OllamaProvider
from app.rag.database import current_owner_id
from app.rag.embeddings import OllamaEmbeddingProvider as RealEmbeddingProvider


class LiveMetrics:
    def __init__(self) -> None:
        self.guard = Lock()
        self.generation_started = 0
        self.generation_completed = 0
        self.generation_interrupted = 0
        self.generation_failed = 0
        self.active_streams = 0
        self.content_chunks = 0
        self.embedding_calls = 0
        self.embedding_dimensions: list[int] = []
        self.embedding_all_finite = True
        self.embedding_elapsed_ms: list[float] = []
        self.embedding_model: str | None = None
        self.embedding_digest: str | None = None
        self.generations: list[dict[str, Any]] = []
        self.quota_finalized: Counter[str] = Counter()
        self.retrieval_calls: list[dict[str, Any]] = []

    def begin_generation(self) -> float:
        with self.guard:
            self.generation_started += 1
            self.active_streams += 1
        return time.perf_counter()

    def record_content(self) -> None:
        with self.guard:
            self.content_chunks += 1

    def finish_generation(self, started: float, terminal: str, counters: dict[str, Any]) -> None:
        with self.guard:
            self.active_streams = max(0, self.active_streams - 1)
            if terminal == "completed":
                self.generation_completed += 1
            elif terminal == "interrupted":
                self.generation_interrupted += 1
            elif terminal == "failed":
                self.generation_failed += 1
            self.generations.append({
                "terminal": terminal,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                **counters,
            })

    def record_embedding(self, vectors: list[list[float]], elapsed_ms: float) -> None:
        dims = [len(vector) for vector in vectors]
        finite = all(math.isfinite(value) for vector in vectors for value in vector)
        with self.guard:
            self.embedding_calls += 1
            self.embedding_dimensions.extend(dims)
            self.embedding_all_finite = self.embedding_all_finite and finite
            self.embedding_elapsed_ms.append(round(elapsed_ms, 1))

    def record_retrieval(self, owner_id: str | None, result: dict[str, Any]) -> None:
        with self.guard:
            self.retrieval_calls.append({
                "owner_id": owner_id,
                "query": result.get("query"),
                "selected_document_ids": result.get("document_ids", []),
                "results": [{
                    "document_id": item.get("document_id"),
                    "chunk_id": item.get("chunk_id"),
                    "filename": item.get("filename"),
                    "citation_id": item.get("citation_id"),
                    "content": item.get("content"),
                } for item in result.get("results", [])],
                "candidate_document_ids": sorted({
                    item.get("document_id") for item in result.get("candidates", [])
                    if isinstance(item.get("document_id"), str)
                }),
            })

    def snapshot(self, settings: Settings) -> dict[str, Any]:
        with self.guard:
            return {
                "generation_model": settings.ollama_model,
                "embedding_model": settings.ollama_embedding_model,
                "embedding_model_digest": self.embedding_digest,
                "generation": {
                    "started": self.generation_started,
                    "completed": self.generation_completed,
                    "interrupted": self.generation_interrupted,
                    "failed": self.generation_failed,
                    "active": self.active_streams,
                    "content_chunks": self.content_chunks,
                    "calls": list(self.generations),
                },
                "embedding": {
                    "calls": self.embedding_calls,
                    "dimensions": list(self.embedding_dimensions),
                    "all_finite": self.embedding_all_finite,
                    "elapsed_ms": list(self.embedding_elapsed_ms),
                    "model": self.embedding_model,
                    "digest": self.embedding_digest,
                },
                "quota_finalized": dict(self.quota_finalized),
            }


metrics = LiveMetrics()

_medical_retrieve = MedicalRetrievalService.retrieve


async def _observed_medical_retrieve(self: MedicalRetrievalService, *args: Any, **kwargs: Any) -> dict[str, Any]:
    result = await _medical_retrieve(self, *args, **kwargs)
    metrics.record_retrieval(current_owner_id.get(), result)
    return result


MedicalRetrievalService.retrieve = _observed_medical_retrieve  # type: ignore[method-assign]


class ObservedOllamaProvider:
    """Delegate every inference call to the real local Ollama provider."""

    def __init__(self, base_url: str, timeout_seconds: float) -> None:
        self.delegate = OllamaProvider(base_url, timeout_seconds)

    async def close(self) -> None:
        await self.delegate.close()

    async def list_models(self) -> list[dict[str, Any]]:
        return await self.delegate.list_models()

    async def model_available(self, model: str) -> bool:
        return await self.delegate.model_available(model)

    async def generate(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return await self.delegate.generate(*args, **kwargs)

    async def stream(self, *args: Any, **kwargs: Any):
        started = metrics.begin_generation()
        terminal = "failed"
        counters: dict[str, Any] = {}
        try:
            async for chunk in self.delegate.stream(*args, **kwargs):
                message = chunk.get("message")
                if isinstance(message, dict) and isinstance(message.get("content"), str) and message["content"]:
                    metrics.record_content()
                if chunk.get("done") is True:
                    terminal = "completed"
                    for key in ("total_duration", "load_duration", "prompt_eval_count", "eval_count",
                                "prompt_eval_duration", "eval_duration"):
                        value = chunk.get(key)
                        if type(value) is int and value >= 0:
                            counters[key] = value
                yield chunk
        except asyncio.CancelledError:
            terminal = "interrupted"
            raise
        finally:
            metrics.finish_generation(started, terminal, counters)


class ObservedEmbeddingProvider:
    def __init__(self, settings: Settings, resources: Any = None) -> None:
        self.delegate = RealEmbeddingProvider(settings, resources)

    async def close(self) -> None:
        await self.delegate.close()

    async def model_identity(self) -> tuple[str, str]:
        model, digest = await self.delegate.model_identity()
        with metrics.guard:
            metrics.embedding_model = model
            metrics.embedding_digest = digest
        return model, digest

    async def embed_batch(self, *args: Any, **kwargs: Any) -> list[list[float]]:
        started = time.perf_counter()
        vectors = await self.delegate.embed_batch(*args, **kwargs)
        metrics.record_embedding(vectors, (time.perf_counter() - started) * 1000)
        return vectors


application.OllamaEmbeddingProvider = ObservedEmbeddingProvider
settings = Settings()
app = application.create_app(
    settings=settings,
    provider=ObservedOllamaProvider(settings.ollama_base_url, settings.ollama_timeout_seconds),  # type: ignore[arg-type]
)
controls = APIRouter(prefix="/__test/live", include_in_schema=False)


def _owner(request: Request) -> str:
    owner = getattr(request.state, "user_id", None)
    if not isinstance(owner, str) or not owner:
        raise HTTPException(401, "Sign in to inspect the isolated synthetic verification state.")
    return owner


@controls.get("/state")
async def live_state() -> dict[str, Any]:
    return metrics.snapshot(app.state.settings)


@controls.get("/runtime-state")
async def live_runtime_state() -> dict[str, Any]:
    runtime = app.state.execution_runtime
    return {
        "active_executions": len(runtime._active_contexts),
        "workflow_active": runtime.resources.workflows.active_count,
        "workflow_queued": runtime.resources.workflows.queued_count(),
        "inference_active": runtime.resources.inference.active_count,
        "inference_queued": runtime.resources.inference.queued_count(),
    }


@controls.get("/retrievals")
async def retrievals() -> dict[str, Any]:
    with metrics.guard:
        return {"calls": list(metrics.retrieval_calls)}


@controls.get("/quality-dataset")
async def quality_dataset() -> dict[str, Any]:
    path = Path(__file__).resolve().parents[1] / "evals" / "medical_rag_quality_cases.json"
    return json.loads(path.read_text(encoding="utf-8"))


@controls.get("/projection")
async def projection_state(record_id: str, request: Request) -> dict[str, Any]:
    owner = _owner(request)
    repository = app.state.medical_repository
    if not any(item["record_id"] == record_id for item in repository.records(owner)):
        raise HTTPException(404, "Medical record not found.")
    indexing = app.state.medical_indexing
    if indexing is None:
        raise HTTPException(503, "Medical indexing is unavailable in this isolated run.")
    rows = repository.ready_documents_for_record(owner, record_id)
    states = await indexing.persisted_states(owner, rows)
    rag_ids = [medical_rag_id(owner, record_id, str(row["document_id"])) for row in rows]
    token = current_owner_id.set(owner)
    try:
        async with await indexing.indexer.repository.database.connect() as connection:
            cursor = await connection.execute(
                """SELECT count(c.chunk_id),count(c.embedding),
                min(vector_dims(c.embedding)),max(vector_dims(c.embedding))
                FROM rag_documents d LEFT JOIN document_chunks c ON c.document_id=d.document_id
                WHERE d.document_id=ANY(%s::char(32)[]) AND d.indexing_status='ready'""",
                (rag_ids,),
            )
            vector_row = await cursor.fetchone()
    finally:
        current_owner_id.reset(token)
    projections = []
    for row in rows:
        rag_id = medical_rag_id(owner, record_id, str(row["document_id"]))
        state = states.get(rag_id, {})
        projections.append({
            "processing_status": row["processing_status"],
            "sqlite_index_status": row.get("index_status"),
            "ready": state.get("ready") is True,
            "progress": state.get("progress"),
            "source_checksum_matches_local_index": row.get("index_source_checksum") == row.get("sha256"),
            "indexed_checksum_matches_source": state.get("source_checksum") == row.get("sha256"),
            "sqlite_chunk_count": row.get("index_chunk_count", 0),
            "postgres_chunk_count": state.get("chunk_count", 0),
            "embedding_count": state.get("embedding_count", 0),
            "current_model_embedding_count": state.get("current_model_embedding_count", 0),
            "model_version_matches": state.get("index_model_version_id") == indexing.indexer.model_version_id,
            "status": state.get("status"),
        })
    return {
        "document_count": len(rows),
        "projections": projections,
        "postgres_chunk_count": int(vector_row[0] or 0),
        "postgres_embedding_count": int(vector_row[1] or 0),
        "minimum_vector_dimension": vector_row[2],
        "maximum_vector_dimension": vector_row[3],
        "configured_dimension": 768,
        "embedding_model": app.state.settings.ollama_embedding_model,
        "model_version_id_available": indexing.indexer.model_version_id is not None,
    }


def _track_quota_finalization() -> None:
    original = app.state.conversation_repository.finalize_quota_request

    def record(owner_id: str, request_id: str, status: str) -> bool:
        result = original(owner_id, request_id, status)
        if result:
            with metrics.guard:
                metrics.quota_finalized[status] += 1
        return result

    app.state.conversation_repository.finalize_quota_request = record


_track_quota_finalization()
app.include_router(controls)
