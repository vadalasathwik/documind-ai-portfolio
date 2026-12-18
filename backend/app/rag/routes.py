"""Loopback-only endpoints for opt-in indexing, retrieval inspection, and grounded chat."""

import time
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from .chat import RagChatService
from .errors import RagError
from .indexing import RagIndexingService
from .repository import RagRepository
from .schemas import IndexRequest, IndexState, PlaygroundRequest, RagAnswer, RagChatRequest, RagSearchStatus
from .retrieval import RetrievalService
from ..agent_runtime.runtime import ExecutionRuntime, encode_legacy_sse, format_sse
from ..agent_runtime.streaming import CancellableStreamingResponse
from ..schemas import ChatMessage

router = APIRouter(prefix="/api/rag", tags=["retrieval augmented generation"])


def _services(request: Request) -> tuple[RagRepository, RagIndexingService, RetrievalService, RagChatService]:
    if not request.app.state.rag_available or request.app.state.rag_services is None:
        raise RagError("rag_unavailable", "Document Chat is unavailable. Check the local database and embedding model configuration.", 503)
    return request.app.state.rag_services


@router.get("/status")
async def status(request: Request) -> dict[str, Any]:
    result: dict[str, Any] = {"available": bool(request.app.state.rag_available), "embedding_model": request.app.state.settings.ollama_embedding_model}
    if request.app.state.rag_services is None:
        result["error_code"] = request.app.state.rag_error_code
        return result
    _, indexing, _, _ = request.app.state.rag_services
    result.update({"available": indexing.ready, "embedding_model": indexing.model_identity[0] if indexing.model_identity else request.app.state.settings.ollama_embedding_model,
                  "model_version_id": indexing.model_version_id, "error_code": indexing.error_code})
    result["database_available"] = bool(request.app.state.rag_available)
    return result


@router.get("/documents/{document_id}/index", response_model=IndexState)
async def index_state(request: Request, document_id: str) -> IndexState:
    repository, _, retrieval, _ = _services(request)
    retrieval.validate_scope([document_id])
    row = await repository.state(document_id)
    if not row:
        return IndexState(document_id=document_id, status="not_indexed", progress=0, chunk_count=0)
    return IndexState(document_id=document_id, status=row["status"], progress=row["progress"], indexed_at=row["indexed_at"], chunk_count=row["chunk_count"], error_code=row["error_code"], job_id=row["job_id"])


@router.post("/documents/{document_id}/index", status_code=202)
async def index_document(request: Request, document_id: str, body: IndexRequest) -> dict[str, Any]:
    _, indexing, retrieval, _ = _services(request)
    retrieval.validate_scope([document_id])
    return await indexing.index_now(request.state.user_id, document_id, force=body.force)


@router.post("/jobs/{job_id}/cancel")
async def cancel_indexing(request: Request, job_id: str) -> dict[str, Any]:
    repository, indexing, _, _ = _services(request)
    job = await repository.get_job(job_id)
    if not job:
        raise RagError("index_job_not_found", "Indexing job was not found.", 404)
    cancelled = await indexing.cancel(job_id)
    if not cancelled:
        raise RagError("index_job_not_cancellable", "This indexing job can no longer be cancelled.", 409)
    return {"job_id": job_id, "status": "cancellation_requested"}


@router.post("/search")
async def search(request: Request, body: PlaygroundRequest) -> dict[str, Any]:
    _, _, retrieval, _ = _services(request)
    started = time.perf_counter()
    raw = await retrieval.retrieve(body.query, body.document_ids, body.strategy, body.top_k)
    retrieval.attach_filenames(raw)
    duration = round((time.perf_counter() - started) * 1000)
    from .schemas import EvidenceResult, PlaygroundResponse, RetrievalTelemetry
    candidates = [EvidenceResult.model_validate(item) for item in raw["candidates"]]
    results = [EvidenceResult.model_validate(item) for item in raw["results"]]
    return PlaygroundResponse(query=body.query, document_ids=raw["document_ids"], strategy=body.strategy, results=results, candidates=candidates,
        telemetry=RetrievalTelemetry(strategy=body.strategy, query_embedding_duration_ms=raw["query_embedding_duration_ms"], database_retrieval_duration_ms=raw["database_retrieval_duration_ms"], candidate_chunk_count=raw["candidate_count"], selected_chunk_count=len(results), total_request_duration_ms=duration)).model_dump()


@router.post("/chat")
async def chat(request: Request, body: RagChatRequest) -> Any:
    _, _, retrieval, service = _services(request)
    # Freeze and authorize the exact client-selected scope before Auto/Agentic
    # routing or streaming can emit operational events.
    retrieval.validate_scope(body.document_ids)
    request_id = request.state.request_id
    started = time.perf_counter()
    runtime: ExecutionRuntime = request.app.state.execution_runtime
    workflow_id = {"standard": "document.standard", "agentic": "document.agentic", "auto": "document.auto"}[body.mode]
    context, branch_messages = runtime.create_context(
        request,
        assistant_domain="document",
        workflow_id=workflow_id,
        conversation_id=body.conversation_id,
        active_branch_id=body.active_branch_id,
        response_message_id=body.active_branch_id,
        authorized_source_scope=tuple(body.document_ids),
        max_model_calls=16,
        max_tool_calls=8,
        max_retrieval_operations=8,
    )
    if branch_messages is not None and (not branch_messages or branch_messages[-1]["content"] != body.question):
        raise RagError("conversation_branch_changed", "This conversation branch changed. Reload its latest turn before sending again.", 409)
    workflow_body = body.model_copy(update={
        "history": [ChatMessage.model_validate(item) for item in branch_messages[:-1]] if branch_messages is not None else body.history,
    })
    if body.stream:
        async def execution_events() -> AsyncIterator[bytes]:
            execution = runtime.stream(context, workflow_id, workflow_body)
            try:
                async for execution_event in execution:
                    name, data = encode_legacy_sse(execution_event)
                    yield format_sse(name, data)
            finally:
                await execution.aclose()
                runtime.forget_execution(context.owner_id, context.request_id)

        return CancellableStreamingResponse(execution_events(), context.cancellation, media_type="text/event-stream", headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no", "X-Request-ID": request_id})

    result: dict[str, Any] | None = None
    failure: tuple[str, str] | None = None
    async for execution_event in runtime.stream(context, workflow_id, workflow_body):
        if execution_event.type == "execution.completed":
            result = execution_event.data.result
        elif execution_event.type == "execution.cancelled":
            failure = ("execution_cancelled", "The document answer was cancelled.")
        elif execution_event.type == "execution.failed":
            failure = (execution_event.data.code, execution_event.data.message)
    if failure is not None:
        code, message = failure
        status = {"session_expired": 401, "provider_unavailable": 503, "model_unavailable": 503,
                  "provider_timeout": 504, "execution_timeout": 504, "inference_busy": 429,
                  "execution_conflict": 409, "execution_cancelled": 409}.get(code, 502)
        return JSONResponse(status_code=status, content={"error": {"code": code, "message": message, "request_id": request_id}})
    if result is None or not isinstance(result.get("answer"), dict):
        return JSONResponse(status_code=502, content={"error": {"code": "workflow_incomplete", "message": "The document workflow could not complete safely.", "request_id": request_id}})
    answer = RagAnswer.model_validate(result["answer"])
    answer.telemetry = answer.telemetry.model_copy(update={"total_request_duration_ms": round((time.perf_counter() - started) * 1000)})
    return JSONResponse(content=answer.model_dump())
