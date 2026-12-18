"""Medical-only chunk preparation and owner-scoped reuse of the local pgvector indexer."""

from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from ..documents.errors import DocumentError
from ..documents.extraction import DocumentExtractionService
from ..documents.storage import FileStorageService
from ..rag.database import current_owner_id
from ..rag.errors import RagError
from ..rag.indexing import RagIndexingService
from .repository import MedicalRepository

CHUNK_CHARS = 1800
CHUNK_OVERLAP = 180
MAX_INDEX_CHUNKS = 160
logger = logging.getLogger("documind.medical.indexing")


def medical_rag_id(owner_id: str, record_id: str, document_id: str) -> str:
    """Use a separate opaque index key so ordinary Document Assistant IDs cannot address Medical vectors."""
    material = f"medical:{owner_id}:{record_id}:{document_id}".encode()
    return hashlib.sha256(material).hexdigest()[:32]


@dataclass(frozen=True)
class MedicalChunk:
    id: str
    ordinal: int
    text: str
    page_number: int | None
    heading: str | None
    start_char: int
    end_char: int


class MedicalDocumentAdapter:
    """Implements the small document surface used by the existing bounded index worker."""

    def __init__(self, repository: MedicalRepository, operation_registry=None) -> None:
        self.repository = repository
        self.operation_registry = operation_registry
        self._operation_sources: dict[object, tuple[str, str]] = {}

    async def begin_medical_index_operation(self, owner_id: str, rag_document_id: str, cancel):
        if self.operation_registry is None:
            return None
        source = self.repository.medical_source_for_rag_id(owner_id, rag_document_id)
        if source is None:
            return None
        token = await self.operation_registry.begin(owner_id, source["record_id"], source["document_id"], cancel)
        if token is not None:
            self._operation_sources[token] = (source["record_id"], source["document_id"])
        return token

    async def finish_medical_index_operation(self, owner_id: str, rag_document_id: str, token) -> None:
        if self.operation_registry is None:
            return
        source = self._operation_sources.pop(token, None)
        if source is not None:
            await self.operation_registry.finish(owner_id, source[0], source[1], token)

    def _doc(self, owner_id: str, rag_document_id: str) -> dict[str, Any] | None:
        items = self.repository.medical_source_for_rag_id(owner_id, rag_document_id)
        return items

    def get_document(self, owner_id: str, document_id: str) -> Any | None:
        source = self._doc(owner_id, document_id)
        if source is None:
            return None
        chunks = self.repository.medical_chunks_by_rag_id(owner_id, document_id)
        return SimpleNamespace(id=document_id, original_filename=source["original_filename"],
            file_type=source["file_type"], sha256=source["sha256"], extraction_status="ready",
            chunk_count=len(chunks))

    def get_chunks(self, owner_id: str, document_id: str, offset: int, limit: int) -> tuple[list[MedicalChunk], int]:
        rows = self.repository.medical_chunks_by_rag_id(owner_id, document_id, limit=max(limit, 1) + offset)
        selected = rows[offset:offset + limit]
        items = [MedicalChunk(id=row["chunk_id"], ordinal=row["ordinal"], text=row["chunk_text"],
            page_number=row["page_number"], heading=row["section_heading"], start_char=0, end_char=len(row["chunk_text"])) for row in selected]
        return items, len(rows)

    def mark_preparing(self, owner_id: str, document_id: str) -> None:
        self.repository.set_index_by_rag_id(owner_id, document_id, "indexing", 5)

    def mark_index_progress(self, owner_id: str, document_id: str, progress: int) -> None:
        self.repository.set_index_by_rag_id(owner_id, document_id, "indexing", progress)

    def mark_index_ready(self, owner_id: str, document_id: str) -> None:
        self.repository.set_index_by_rag_id(owner_id, document_id, "ready", 100)

    def mark_index_failed(self, owner_id: str, document_id: str, error_code: str) -> None:
        self.repository.set_index_by_rag_id(owner_id, document_id, "failed", 0, error_code)

    def mark_index_cancelled(self, owner_id: str, document_id: str) -> None:
        self.repository.set_index_by_rag_id(owner_id, document_id, "failed", 0, "cancelled")


class MedicalIndexingService:
    def __init__(self, repository: MedicalRepository, storage: FileStorageService,
                 indexer: RagIndexingService, max_pages: int, max_chars: int) -> None:
        self.repository, self.storage, self.indexer = repository, storage, indexer
        self.extractor = DocumentExtractionService(max_pages, max_chars)

    async def persisted_states(self, owner_id: str, rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """Return owner-scoped vector state with the same completeness rules used for retry."""
        rows = [row for row in rows if row.get("deletion_state") is None]
        if not rows:
            return {}
        identifiers = [medical_rag_id(owner_id, str(row["record_id"]), str(row["document_id"])) for row in rows]
        model_version_id = self.indexer.model_version_id
        if model_version_id is None:
            return {identifier: {"status": "unavailable", "ready": False, "progress": None,
                                 "chunk_count": 0, "embedding_count": 0,
                                 "error_code": getattr(self.indexer, "error_code", None)} for identifier in identifiers}
        owner_token = current_owner_id.set(owner_id)
        try:
            vector_states = await self.indexer.repository.states(identifiers, model_version_id)
        finally:
            current_owner_id.reset(owner_token)
        result: dict[str, dict[str, Any]] = {}
        for row, identifier in zip(rows, identifiers, strict=True):
            vector = vector_states.get(identifier)
            status = self._projection_status(row, vector, model_version_id)
            result[identifier] = {
                **(vector or {}), "status": status, "ready": status == "ready",
                "progress": vector.get("progress") if vector else None,
                "chunk_count": vector.get("chunk_count", 0) if vector else 0,
                "embedding_count": vector.get("embedding_count", 0) if vector else 0,
                "error_code": vector.get("error_code") if vector else None,
            }
        return result

    @staticmethod
    def _projection_status(local: dict[str, Any], vector: dict[str, Any] | None,
                           model_version_id: int | None) -> str:
        if model_version_id is None:
            return "unavailable"
        local_status = local.get("index_status")
        if vector is None:
            if local_status in {"queued", "indexing"}:
                return str(local_status)
            return "missing"
        vector_status = str(vector.get("status") or "missing")
        if vector_status == "missing" and local_status in {"queued", "indexing"}:
            return str(local_status)
        if vector_status != "ready":
            return vector_status
        source_checksum = local.get("sha256")
        local_chunk_count = int(local.get("index_chunk_count") or 0)
        vector_chunk_count = int(vector.get("chunk_count") or 0)
        if (not source_checksum or local.get("index_source_checksum") != source_checksum
                or vector.get("source_checksum") != source_checksum
                or vector.get("index_model_version_id") != model_version_id):
            return "stale"
        if (local.get("index_status") != "ready" or local_chunk_count <= 0
                or local_chunk_count != vector_chunk_count
                or int(vector.get("embedding_count") or 0) != vector_chunk_count
                or int(vector.get("current_model_embedding_count") or 0) != vector_chunk_count):
            return "incomplete"
        return "ready"

    async def recover_ready_documents(self, limit: int = 100) -> int:
        """Validate one bounded candidate set with one projection read per owner."""
        if not self.indexer.ready or self.indexer.model_version_id is None:
            return 0
        sources = self.repository.recovery_candidates(limit)
        recovered = 0
        sources_by_owner: dict[str, list[dict[str, Any]]] = {}
        for source in sources:
            sources_by_owner.setdefault(str(source["owner_id"]), []).append(source)

        for owner_id, owner_sources in sources_by_owner.items():
            try:
                projection_states = await self.persisted_states(owner_id, owner_sources)
            except Exception as error:
                # Cursor progress is committed before PostgreSQL work so one failed
                # owner cannot block later owners. Its index rows remain unchanged;
                # the per-owner cursor wraps to these sources on a later run.
                logger.warning("Medical startup index validation unavailable exception_type=%s", type(error).__name__)
                continue

            for source in owner_sources:
                rag_id = medical_rag_id(owner_id, str(source["record_id"]), str(source["document_id"]))
                projection = projection_states.get(rag_id, {"status": "missing", "ready": False})
                if projection.get("ready"):
                    continue
                try:
                    result = await self.prepare_and_enqueue(
                        owner_id, str(source["record_id"]), str(source["document_id"]),
                        projection_state=projection,
                    )
                    if result.get("status") != "ready":
                        recovered += 1
                except DocumentError as error:
                    document = self.repository.document(owner_id, str(source["document_id"]))
                    if document is not None:
                        self.repository.set_document_index(owner_id, str(source["record_id"]),
                            str(source["document_id"]), rag_id, document["sha256"], "failed", 0,
                            "indexing_unavailable")
                    logger.warning("Medical startup index recovery failed exception_type=%s", type(error).__name__)
                except RagError as error:
                    # Keep projection/queue infrastructure failures retryable; a
                    # transient PG problem is not a durable document failure.
                    logger.warning("Medical startup index recovery deferred exception_type=%s", type(error).__name__)
                except Exception as error:
                    # A per-document failure should not prevent other candidates from progressing.
                    logger.warning("Medical startup index validation unavailable exception_type=%s", type(error).__name__)
        if recovered:
            logger.info("Medical startup index recovery queued source_count=%s", recovered)
        return recovered

    async def prepare_and_enqueue(self, owner_id: str, record_id: str, document_id: str,
                                  *, projection_state: dict[str, Any] | None = None) -> dict[str, Any]:
        source = self.repository.document(owner_id, document_id)
        if source is None or source["record_id"] != record_id:
            raise RagError("document_not_found", "Medical source not found.", 404)
        if source["processing_status"] != "ready":
            raise RagError("document_not_ready", "Wait for document review processing to finish first.", 409)
        rag_id = medical_rag_id(owner_id, record_id, document_id)
        state = self.repository.document_index(owner_id, record_id, document_id)
        if state and state["status"] == "ready" and state["source_checksum"] == source["sha256"]:
            local = {**source, "owner_id": owner_id, "record_id": record_id, "document_id": document_id,
                     "index_source_checksum": state["source_checksum"], "index_status": state["status"],
                     "index_chunk_count": state["chunk_count"]}
            projection = projection_state
            if projection is None:
                projection = (await self.persisted_states(owner_id, [local])).get(rag_id)
            if (projection and projection.get("ready")
                    and self._projection_status(local, projection, self.indexer.model_version_id) == "ready"):
                return {"document_id": document_id, "status": "ready", "progress": 100,
                        "chunk_count": state["chunk_count"]}
        if not state or state["source_checksum"] != source["sha256"] or not self.repository.medical_chunks_by_rag_id(owner_id, rag_id):
            persisted_sections = self.repository.medical_index_sections(owner_id, record_id, document_id)
            persisted_chars = sum(len(str(section.get("text", ""))) for section in persisted_sections)
            extracted_chars = int(source.get("extracted_char_count") or 0)
            if persisted_sections and extracted_chars > 0 and persisted_chars >= extracted_chars:
                sections = persisted_sections
            else:
                # Older or incomplete evidence snapshots fall back to deterministic local text extraction.
                import asyncio
                extracted = await asyncio.to_thread(
                    self.extractor.extract, self.storage.path_for_key(source["storage_key"]), source["file_type"], None,
                )
                sections = extracted.sections
            chunks = self._chunks(sections)
            if not chunks:
                raise DocumentError("unsupported_scanned_document", "This file has no readable text layer. Scanned-image OCR is not available.")
            self.repository.replace_document_chunks(owner_id, record_id, document_id, rag_id, source["sha256"], chunks)
        else:
            self.repository.set_document_index(owner_id, record_id, document_id, rag_id, source["sha256"], "queued", 0)
        owner_token = current_owner_id.set(owner_id)
        try:
            queued = await self.indexer.index_now(owner_id, rag_id, force=True)
        finally:
            current_owner_id.reset(owner_token)
        job_id = queued.get("job_id")
        status = queued["status"]
        self.repository.set_index_by_rag_id(owner_id, rag_id, "queued" if status == "queued" else status,
                                            0 if status == "queued" else 100)
        return {"document_id": document_id, "job_id": job_id, "status": status, "progress": 0}

    async def queue_after_extraction(self, owner_id: str, record_id: str, document_id: str) -> None:
        source = self.repository.document(owner_id, document_id)
        if source is None:
            return
        try:
            await self.prepare_and_enqueue(owner_id, record_id, document_id)
        except (DocumentError, RagError) as error:
            self.repository.set_document_index(owner_id, record_id, document_id,
                medical_rag_id(owner_id, record_id, document_id), source["sha256"], "failed", 0,
                error.code if isinstance(error, (DocumentError, RagError)) else "indexing_failed")

    async def delete_index(self, owner_id: str, record_id: str, document_id: str) -> None:
        rag_id = medical_rag_id(owner_id, record_id, document_id)
        owner_token = current_owner_id.set(owner_id)
        try:
            state = await self.indexer.repository.state(rag_id)
            if state and state.get("job_id"):
                await self.indexer.cancel(state["job_id"])
            await self.indexer.repository.delete_document(rag_id)
        finally:
            current_owner_id.reset(owner_token)

    @staticmethod
    def _chunks(sections: list[dict[str, Any]]) -> list[dict[str, Any]]:
        output: list[dict[str, Any]] = []
        for section in sections:
            text = str(section.get("text", "")).strip()
            if not text:
                continue
            start = 0
            while start < len(text):
                end = min(len(text), start + CHUNK_CHARS)
                content = text[start:end].strip()
                if content:
                    ordinal = len(output)
                    output.append({"chunk_id": uuid.uuid4().hex, "ordinal": ordinal,
                        "content_hash": hashlib.sha256(content.encode()).hexdigest(), "chunk_text": content,
                        "page_number": section.get("page_number"),
                        "section_heading": section.get("heading") or section.get("source_label"),
                        "source_label": section.get("source_label") or section.get("heading") or "Document text"})
                if len(output) > MAX_INDEX_CHUNKS:
                    raise DocumentError("medical_document_too_complex", "This source has too many text sections to index safely.", 413)
                if end == len(text):
                    break
                start = max(start + 1, end - CHUNK_OVERLAP)
        return output
