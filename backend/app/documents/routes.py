"""Loopback-only REST endpoints for document management."""

import asyncio

from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse

from .errors import DocumentError
from .repository import DocumentRepository
from .schemas import ChunkListResponse, DocumentListResponse, SectionListResponse, SummaryRequest, UploadIssue, UploadResponse
from .service import DocumentProcessingJobService

router = APIRouter(prefix="/api/documents", tags=["documents"])


def _state(request: Request) -> tuple[DocumentRepository, DocumentProcessingJobService]:
    return request.app.state.document_repository, request.app.state.document_jobs


def _raise(exc: DocumentError) -> None:
    raise HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": exc.message}) from exc


@router.post("/upload", response_model=UploadResponse, status_code=202)
async def upload(request: Request, files: list[UploadFile] = File(...)):
    _, jobs = _state(request)
    settings = request.app.state.settings
    if len(files) > settings.max_document_batch_files:
        raise HTTPException(413, detail={"code": "batch_too_large", "message": f"Upload at most {settings.max_document_batch_files} files at once."})
    documents, issues = [], []
    for item in files:
        try:
            result = await jobs.process_upload(item, request.state.user_id)
            documents.append(result["document"])
        except DocumentError as exc:
            issues.append(UploadIssue(filename=(item.filename or "upload")[:255], code=exc.code, message=exc.message))
        except Exception:
            issues.append(UploadIssue(filename=(item.filename or "upload")[:255], code="upload_failed", message="The document could not be added."))
    return UploadResponse(documents=documents, issues=issues)


@router.get("", response_model=DocumentListResponse)
async def list_documents(request: Request, q: str = Query("", max_length=200), status: str | None = Query(None, max_length=20), offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    repo, _ = _state(request)
    docs, total = repo.list_documents(request.state.user_id, q, status, offset, limit)
    services = request.app.state.rag_services
    if services is not None and docs:
        repository = services[0]
        states = await asyncio.gather(*(repository.state(doc.id) for doc in docs))
        docs = [doc.model_copy(update={
            "index_status": state["status"] if state else "not_indexed",
            "index_progress": state["progress"] if state else 0,
            "index_error_code": state["error_code"] if state else None,
        }) for doc, state in zip(docs, states, strict=True)]
    return DocumentListResponse(documents=docs, total=total, offset=offset, limit=limit)


@router.get("/{document_id}")
async def get_document(request: Request, document_id: str):
    repo, _ = _state(request)
    record = repo.get_document(request.state.user_id, document_id)
    if not record:
        raise HTTPException(404, detail={"code": "document_not_found", "message": "Document not found."})
    services = request.app.state.rag_services
    state = await services[0].state(document_id) if services is not None else None
    if state:
        record = record.model_copy(update={
            "index_status": state["status"],
            "index_progress": state["progress"],
            "index_error_code": state["error_code"],
        })
    return {"document": record, "jobs": repo.get_document_jobs(request.state.user_id, document_id)}


@router.get("/{document_id}/sections", response_model=SectionListResponse)
async def sections(request: Request, document_id: str, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    repo, _ = _state(request)
    if not repo.get_document(request.state.user_id, document_id):
        raise HTTPException(404, detail={"code": "document_not_found", "message": "Document not found."})
    items, total = repo.get_sections(request.state.user_id, document_id, offset, limit)
    return SectionListResponse(sections=items, total=total, offset=offset, limit=limit)


@router.get("/{document_id}/chunks", response_model=ChunkListResponse)
async def chunks(request: Request, document_id: str, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    repo, _ = _state(request)
    if not repo.get_document(request.state.user_id, document_id):
        raise HTTPException(404, detail={"code": "document_not_found", "message": "Document not found."})
    items, total = repo.get_chunks(request.state.user_id, document_id, offset, limit)
    return ChunkListResponse(chunks=items, total=total, offset=offset, limit=limit)


@router.get("/{document_id}/summaries")
async def summaries(request: Request, document_id: str):
    repo, _ = _state(request)
    if not repo.get_document(request.state.user_id, document_id):
        raise HTTPException(404, detail={"code": "document_not_found", "message": "Document not found."})
    return {"summaries": repo.get_summaries(request.state.user_id, document_id)}


@router.post("/{document_id}/summary", status_code=202)
async def summarize(request: Request, document_id: str, body: SummaryRequest):
    _, jobs = _state(request)
    try:
        job_id = await jobs.create_summary(request.state.user_id, document_id, body.mode)
        return {"job_id": job_id, "status": "queued"}
    except DocumentError as exc:
        _raise(exc)


@router.post("/{document_id}/retry", status_code=202)
async def retry(request: Request, document_id: str):
    _, jobs = _state(request)
    try:
        return {"job_id": jobs.retry(request.state.user_id, document_id), "status": "queued"}
    except DocumentError as exc:
        _raise(exc)


@router.post("/{document_id}/cancel", status_code=202)
async def cancel_document(request: Request, document_id: str):
    repo, jobs = _state(request)
    if not repo.get_document(request.state.user_id, document_id):
        raise HTTPException(404, detail={"code": "document_not_found", "message": "Document not found."})
    active = next((job for job in reversed(repo.get_document_jobs(request.state.user_id, document_id)) if job.kind == "process" and job.status in {"queued", "processing"}), None)
    if active is None:
        raise HTTPException(409, detail={"code": "job_not_cancellable", "message": "There is no active processing job to cancel."})
    jobs.cancel(request.state.user_id, active.id)
    return {"job_id": active.id, "status": "cancellation_requested"}


@router.post("/jobs/{job_id}/cancel", status_code=202)
async def cancel_job(request: Request, job_id: str):
    _, jobs = _state(request)
    try:
        jobs.cancel(request.state.user_id, job_id)
        return {"job_id": job_id, "status": "cancellation_requested"}
    except DocumentError as exc:
        _raise(exc)


@router.get("/jobs/{job_id}")
async def get_job(request: Request, job_id: str):
    repo, _ = _state(request)
    status = repo.get_job(request.state.user_id, job_id)
    if not status:
        raise HTTPException(404, detail={"code": "job_not_found", "message": "Processing job not found."})
    return status


@router.get("/{document_id}/download")
async def download(request: Request, document_id: str):
    repo, _ = _state(request)
    record = repo.get_document(request.state.user_id, document_id)
    key = repo.get_storage_key(request.state.user_id, document_id)
    if not record or not key:
        raise HTTPException(404, detail={"code": "document_not_found", "message": "Document not found."})
    path = request.app.state.document_storage.path_for_key(key)
    media = {"pdf": "application/pdf", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "txt": "text/plain; charset=utf-8"}[record.file_type]
    return FileResponse(path, media_type=media, filename=record.original_filename, headers={"X-Content-Type-Options": "nosniff"})


@router.delete("/{document_id}", status_code=204)
async def delete_document(request: Request, document_id: str):
    repo, jobs = _state(request)
    try:
        if not repo.get_document(request.state.user_id, document_id):
            raise DocumentError("document_not_found", "Document not found.", 404)
        services = request.app.state.rag_services
        if services is not None:
            await services[0].delete_document(document_id)
        jobs.documents.delete(request.state.user_id, document_id)
    except DocumentError as exc:
        _raise(exc)
