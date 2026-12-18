"""Bounded, persisted local chunk indexing jobs."""

import asyncio
import logging
from typing import Any

from ..config import Settings
from ..documents.repository import DocumentRepository
from .database import current_owner_id
from .embeddings import OllamaEmbeddingProvider
from .errors import RagError
from .repository import RagRepository

logger = logging.getLogger("documind.rag")


class RagIndexingService:
    def __init__(self, settings: Settings, documents: DocumentRepository, repository: RagRepository, embeddings: OllamaEmbeddingProvider) -> None:
        self.settings, self.documents, self.repository, self.embeddings = settings, documents, repository, embeddings
        self.queue: asyncio.Queue[tuple[str, str, str]] = asyncio.Queue(settings.document_queue_size)
        self.enqueue_lock = asyncio.Lock()
        self.scheduled_jobs: set[str] = set()
        self.worker: asyncio.Task[None] | None = None
        self.model_version_id: int | None = None
        self.model_identity: tuple[str, str] | None = None
        self.ready = False
        self.error_code: str | None = None

    async def start(self) -> None:
        try:
            self.model_identity = await self.embeddings.model_identity()
            self.model_version_id = await self.repository.ensure_model_version(*self.model_identity, self.settings.embedding_context_tokens)
            self.worker = asyncio.create_task(self._work())
            self.ready = True
        except RagError as exc:
            self.error_code = exc.code
            logger.warning("RAG startup unavailable code=%s", exc.code)

    async def stop(self) -> None:
        if self.worker:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
            self.worker = None
        await self.embeddings.close()

    async def _ensure_ready(self) -> None:
        if self.ready and self.model_version_id is not None:
            return
        identity = await self.embeddings.model_identity()
        version = await self.repository.ensure_model_version(*identity, self.settings.embedding_context_tokens)
        self.model_identity, self.model_version_id, self.ready = identity, version, True

    async def enqueue(self, owner_id: str, document_id: str, *, force: bool = False) -> tuple[str | None, str]:
        self._ensure_document_ready(owner_id, document_id)
        await self._ensure_ready()
        record = self.documents.get_document(owner_id, document_id)
        if record is None:
            raise RagError("document_not_found", "Document not found.", 404)
        async with self.enqueue_lock:
            if self.queue.full():
                existing = await self.repository.state(document_id)
                if existing and existing["status"] in {"queued", "indexing"}:
                    return existing["job_id"], existing["status"]
                if existing and existing["status"] == "ready" and not force:
                    return None, "ready"
                raise RagError("indexing_queue_full", "The local indexing queue is full. Try again later.", 429)
            owner_token = current_owner_id.set(owner_id)
            try:
                job_id, status = await self.repository.queue_index_job(document_id, record.sha256, force)
            finally:
                current_owner_id.reset(owner_token)
            if job_id:
                self.documents.mark_preparing(owner_id, document_id)
                if status == "queued" and job_id not in self.scheduled_jobs:
                    self.queue.put_nowait((owner_id, job_id, document_id))
                    self.scheduled_jobs.add(job_id)
        return job_id, status

    def _ensure_document_ready(self, owner_id: str, document_id: str) -> None:
        record = self.documents.get_document(owner_id, document_id)
        if record is None:
            raise RagError("document_not_found", "Document not found.", 404)
        if record.extraction_status != "ready":
            raise RagError("document_not_ready", "Wait for extraction to complete before indexing.", 409)

    async def index_now(self, owner_id: str, document_id: str, *, force: bool = False) -> dict[str, Any]:
        job_id, status = await self.enqueue(owner_id, document_id, force=force)
        if job_id is None:
            return {"document_id": document_id, "status": status, "job_id": None}
        return {"document_id": document_id, "status": status, "job_id": job_id}

    async def cancel(self, job_id: str) -> bool:
        return await self.repository.cancel_job(job_id)

    async def job(self, job_id: str) -> dict[str, Any] | None:
        return await self.repository.get_job(job_id)

    async def _work(self) -> None:
        while True:
            owner_id, job_id, document_id = await self.queue.get()
            owner_token = current_owner_id.set(owner_id)
            try:
                await self._run_job(owner_id, job_id, document_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("RAG indexing failed job_id=%s error_type=%s", job_id, type(exc).__name__)
                await self._finish(owner_id, job_id, document_id, "failed", "indexing_failed")
            finally:
                current_owner_id.reset(owner_token)
                self.scheduled_jobs.discard(job_id)
                self.queue.task_done()

    async def _run_job(self, owner_id: str, job_id: str, document_id: str) -> None:
        begin = getattr(self.documents, "begin_medical_index_operation", None)
        finish = getattr(self.documents, "finish_medical_index_operation", None)
        token = None
        if begin is not None:
            token = await begin(owner_id, document_id, lambda: self.cancel(job_id))
            if token is None:
                await self._finish(owner_id, job_id, document_id, "cancelled", None)
                return
        try:
            await self._run_job_body(owner_id, job_id, document_id)
        finally:
            if token is not None and finish is not None:
                await finish(owner_id, document_id, token)

    async def _run_job_body(self, owner_id: str, job_id: str, document_id: str) -> None:
        marked = await self.repository.mark_processing(job_id)
        if not marked:
            return
        _, checksum = marked
        record = self.documents.get_document(owner_id, document_id)
        if record is None or record.sha256 != checksum or record.extraction_status != "ready":
            await self._finish(owner_id, job_id, document_id, "failed", "source_document_unavailable")
            return
        chunks, total = self.documents.get_chunks(owner_id, document_id, 0, max(record.chunk_count, 1))
        if total == 0 or not chunks:
            await self._finish(owner_id, job_id, document_id, "failed", "document_has_no_chunks")
            return
        staged: list[dict[str, Any]] = []
        try:
            for offset in range(0, len(chunks), self.settings.embedding_batch_size):
                if await self.repository.cancellation_requested(job_id):
                    await self._finish(owner_id, job_id, document_id, "cancelled", None)
                    return
                batch = chunks[offset:offset + self.settings.embedding_batch_size]
                vectors = await self.embeddings.embed_batch([item.text for item in batch], "search_document")
                for chunk, vector in zip(batch, vectors, strict=True):
                    staged.append({
                        "id": chunk.id,
                        "ordinal": chunk.ordinal,
                        "text": chunk.text,
                        "page_number": chunk.page_number,
                        "heading": chunk.heading,
                        "source_label": chunk.heading or (f"Page {chunk.page_number}" if chunk.page_number else f"Section {chunk.ordinal + 1}"),
                        "start_char": chunk.start_char,
                        "end_char": chunk.end_char,
                        "embedding": vector,
                    })
                progress = min(95, round(95 * len(staged) / len(chunks)))
                await self.repository.update_progress(job_id, progress)
                mark_progress = getattr(self.documents, "mark_index_progress", None)
                if mark_progress is not None:
                    mark_progress(owner_id, document_id, progress)
            if await self.repository.cancellation_requested(job_id):
                await self._finish(owner_id, job_id, document_id, "cancelled", None)
                return
            succeeded = await self.repository.replace_index(job_id=job_id, document_id=document_id, checksum=checksum, model_version_id=self.model_version_id or 0, chunks=staged)
            if succeeded:
                self.documents.mark_index_ready(owner_id, document_id)
            else:
                await self._finish(owner_id, job_id, document_id, "cancelled", None)
        except RagError as exc:
                await self._finish(owner_id, job_id, document_id, "failed", exc.code)

    async def _finish(self, owner_id: str, job_id: str, document_id: str, status: str, error_code: str | None) -> None:
        await self.repository.finish(job_id, status, error_code)
        if status == "failed":
            self.documents.mark_index_failed(owner_id, document_id, error_code or "indexing_failed")
        elif status == "cancelled":
            self.documents.mark_index_cancelled(owner_id, document_id)
