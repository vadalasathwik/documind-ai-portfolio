"""Test-only FastAPI assembly; never imported by the production launcher."""

from __future__ import annotations

from collections import Counter
from threading import Lock
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

import app.main as application
from app.config import Settings
from app.medical.rag import medical_rag_id
from medical_synthetic_provider import (
    SyntheticEmbeddingProvider,
    SyntheticGenerationProvider,
    configure_next_delay,
    state_snapshot,
)


class DelayControl(BaseModel):
    delay_ms: int = Field(ge=0, le=5000)


class SyntheticEmbeddings(SyntheticEmbeddingProvider):
    def __init__(self, settings: Any, resources: Any = None) -> None:
        super().__init__(settings, resources)


# `create_app` already exposes a generation provider injection for tests. Patch only
# its embedding constructor in this test module so no connection to Ollama is possible.
application.OllamaEmbeddingProvider = SyntheticEmbeddings
settings = Settings()
app = application.create_app(settings=settings, provider=SyntheticGenerationProvider())

test_controls = APIRouter(prefix="/__test/provider", include_in_schema=False)
_quota_finalizations: list[str] = []
_quota_finalization_guard = Lock()
_medical_deletion_failure_armed = False


def _track_quota_finalization() -> None:
    repository = app.state.conversation_repository
    original = repository.finalize_quota_request

    def record(owner_id: str, request_id: str, status: str) -> bool:
        result = original(owner_id, request_id, status)
        if result:
            with _quota_finalization_guard:
                _quota_finalizations.append(status)
        return result

    repository.finalize_quota_request = record


_track_quota_finalization()


@test_controls.get("/state")
async def provider_state() -> dict[str, Any]:
    with _quota_finalization_guard:
        finalized = dict(Counter(_quota_finalizations))
    return {**state_snapshot(), "quota_finalized": finalized}


@test_controls.get("/runtime-state")
async def runtime_state() -> dict[str, Any]:
    runtime = app.state.execution_runtime
    contexts = tuple(runtime._active_contexts.values())
    return {
        "active_executions": len(contexts),
        "executions": [{
            "phase": context.lifecycle.phase,
            "domain": context.assistant_domain,
            "workflow": context.workflow_id,
            "retrieval_operations": context.usage.retrieval_operations,
            "embedding_calls": context.usage.embedding_calls,
            "model_calls": context.usage.model_calls,
            "cancellation_requested": context.cancellation.is_set(),
        } for context in contexts],
        "workflow": {
            "active": runtime.resources.workflows.active_count,
            "queued": runtime.resources.workflows.queued_count(),
        },
        "inference": {
            "active": runtime.resources.inference.active_count,
            "queued": runtime.resources.inference.queued_count(),
        },
    }


@test_controls.get("/medical-projection")
async def medical_projection_state(record_id: str, request: Request) -> dict[str, Any]:
    owner_id = getattr(request.state, "user_id", None)
    if not isinstance(owner_id, str) or not owner_id:
        raise HTTPException(401, "Sign in to inspect the isolated synthetic projection.")
    repository = app.state.medical_repository
    indexing = app.state.medical_indexing
    rows = repository.ready_documents_for_record(owner_id, record_id)
    states = await indexing.persisted_states(owner_id, rows) if indexing is not None else {}
    sources = []
    projections = []
    for row in rows:
        rag_id = medical_rag_id(owner_id, record_id, str(row["document_id"]))
        projection = states.get(rag_id, {})
        sources.append({"document_id": str(row["document_id"]), "processing_status": row["processing_status"],
                        "sqlite_index_status": row["index_status"],
                        "local_checksum_matches": row.get("index_source_checksum") == row.get("sha256")})
        projections.append({"document_id": str(row["document_id"]), "status": projection.get("status"),
                            "ready": projection.get("ready"),
                            "source_checksum_matches": projection.get("source_checksum") == row.get("sha256"),
                            "model_version_matches": projection.get("index_model_version_id") == indexing.indexer.model_version_id,
                            "chunk_count": projection.get("chunk_count", 0),
                            "embedding_count": projection.get("embedding_count", 0),
                            "current_model_embedding_count": projection.get("current_model_embedding_count", 0),
                            "sqlite_chunk_count": row.get("index_chunk_count", 0)})
    return {
        "sources": sources,
        "projections": projections,
        "indexer": {
            "ready": bool(indexing and indexing.indexer.ready),
            "model_version_available": bool(indexing and indexing.indexer.model_version_id),
            "worker_started": bool(indexing and indexing.indexer.worker),
            "worker_done": bool(indexing and indexing.indexer.worker and indexing.indexer.worker.done()),
            "queue_size": indexing.indexer.queue.qsize() if indexing else 0,
            "scheduled_jobs": len(indexing.indexer.scheduled_jobs) if indexing else 0,
        },
        "provider": state_snapshot(),
    }


@test_controls.post("/control")
async def control_provider(body: DelayControl, _request: Request) -> dict[str, bool]:
    configure_next_delay(body.delay_ms)
    return {"ok": True}


@test_controls.post("/fail-next-medical-projection-cleanup")
async def fail_next_medical_projection_cleanup() -> dict[str, bool]:
    """Inject one isolated deletion outage through the real HTTP/browser workflow."""
    global _medical_deletion_failure_armed
    service = app.state.medical_deletion_service
    if service is None:
        raise HTTPException(503, "Synthetic Medical deletion is unavailable.")
    original = service.projection_cleanup.delete_index
    _medical_deletion_failure_armed = True

    async def fail_once(owner_id: str, record_id: str, document_id: str) -> None:
        global _medical_deletion_failure_armed
        if _medical_deletion_failure_armed:
            _medical_deletion_failure_armed = False
            raise RuntimeError("synthetic projection cleanup failure")
        await original(owner_id, record_id, document_id)

    service.projection_cleanup.delete_index = fail_once
    return {"armed": True}


app.include_router(test_controls)
