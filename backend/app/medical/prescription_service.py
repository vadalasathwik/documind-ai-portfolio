"""Isolated, bounded synthetic prescription upload and extraction lifecycle."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request, UploadFile

from ..agent_runtime.runtime import ExecutionRuntime
from ..config import Settings
from ..documents.errors import DocumentCancelled, DocumentError
from ..documents.extraction import DocumentExtractionService
from ..documents.storage import FileStorageService
from .prescription_extraction import PrescriptionExtractionWorkflow
from .prescription_contracts import (PrescriptionCandidate, PrescriptionEvidence, PrescriptionField,
                                     PrescribedMedicationCandidate)
from .repository import MedicalRepository
from .rag import MedicalIndexingService

MAX_PRESCRIPTION_TEXT_CHARS = 12_000


class PrescriptionProcessingService:
    def __init__(self, settings: Settings, repository: MedicalRepository, storage: FileStorageService,
                 runtime: ExecutionRuntime, workflow: PrescriptionExtractionWorkflow,
                 indexing: MedicalIndexingService | None = None, operation_registry=None) -> None:
        self.settings, self.repository, self.storage = settings, repository, storage
        self.runtime, self.workflow = runtime, workflow
        self.indexing = indexing
        self.operation_registry = operation_registry
        self.extractor = DocumentExtractionService(settings.max_document_pages, MAX_PRESCRIPTION_TEXT_CHARS)
        self.queue: asyncio.Queue[tuple[str, str, str, str, list[dict[str, Any]], Any, float, int, int | None]] = asyncio.Queue(settings.document_queue_size)
        self.tasks: list[asyncio.Task[None]] = []
        self.cancellations: dict[tuple[str, str], tuple[asyncio.Event, threading.Event]] = {}

    def prepare(self) -> None:
        self.storage.initialize()
        self.repository.recover_interrupted_prescriptions()

    async def start(self) -> None:
        # This queue shares the authenticated runtime and provider scheduler with every other workflow.
        self.tasks = [asyncio.create_task(self._worker())]

    async def stop(self) -> None:
        for async_event, thread_event in self.cancellations.values():
            async_event.set()
            thread_event.set()
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks.clear()

    async def upload(self, request: Request, record_id: str, upload: UploadFile) -> dict[str, Any]:
        owner = request.state.user_id
        if not owner:
            raise HTTPException(401, "Sign in to continue.")
        if not self.repository.record_exists(owner, record_id):
            raise HTTPException(404, "Medical record not found.")
        if self.queue.full():
            raise HTTPException(429, "Prescription processing capacity is full. Try again shortly.")
        context, _ = self.runtime.create_context(
            request, assistant_domain="medical", workflow_id="medical.prescription.extract",
            max_model_calls=min(12, self.settings.resource_max_model_calls), max_tool_calls=0,
            max_retrieval_operations=0,
        )
        stored = await self.storage.store_upload(upload, owner)
        document_created = False
        try:
            extraction_started = time.perf_counter()
            extracted = await asyncio.to_thread(self.extractor.extract, self.storage.path_for_key(stored.storage_key),
                                                stored.file_type, None)
            source_duration_ms = round((time.perf_counter() - extraction_started) * 1000)
            if not extracted.sections or not any(section["text"].strip() for section in extracted.sections):
                if stored.file_type == "pdf":
                    raise DocumentError("unsupported_scanned_document", "This PDF has no supported text layer. Scanned documents and images are not supported.")
                raise DocumentError("empty_prescription_text", "The source contains no extractable text.")
            if extracted.char_count > MAX_PRESCRIPTION_TEXT_CHARS:
                raise DocumentError("prescription_text_too_large", "Prescription text exceeds the 12,000-character review limit.", 413)
            chunks = self._chunks(extracted.sections, stored.file_type)
            max_calls = min(12, self.settings.resource_max_model_calls)
            if len(chunks) > max_calls:
                raise DocumentError("prescription_too_complex", "This source has too many separate sections to review safely.", 413)
            source_text = "\n\n".join(chunk["text"] for chunk in chunks)
            row = self.repository.create_upload(owner_id=owner, record_id=record_id, require_existing_record=True, document={
                "document_id": stored.id, "original_filename": stored.original_filename, "file_type": stored.file_type,
                "file_size": stored.size, "sha256": stored.sha256, "storage_key": stored.storage_key,
            })
            document_created = True
            prescription_id = uuid.uuid4().hex
            self.repository.save_prescription(owner, record_id, self._placeholder(owner, record_id, stored.id,
                prescription_id, source_text, chunks), diagnostics={"processing_state": "queued"})
            self.queue.put_nowait((owner, record_id, stored.id, prescription_id, chunks, context,
                                   time.perf_counter(), source_duration_ms, extracted.page_count))
            self.cancellations[(owner, stored.id)] = (context.cancellation, threading.Event())
            return self.public_document(row)
        except ValueError as exc:
            if document_created:
                self.repository.delete_document(owner, stored.id)
            self.storage.delete(stored.storage_key)
            raise HTTPException(404, "Medical record not found.") from exc
        except sqlite3.IntegrityError as exc:
            if document_created:
                self.repository.delete_document(owner, stored.id)
            self.storage.delete(stored.storage_key)
            if "medical_documents.owner_id, medical_documents.sha256" in str(exc):
                raise DocumentError("duplicate_medical_source", "This medical source has already been uploaded.", 409) from exc
            raise DocumentError("medical_upload_failed", "The prescription source could not be saved.") from exc
        except BaseException:
            if document_created:
                self.repository.delete_document(owner, stored.id)
            self.storage.delete(stored.storage_key)
            raise

    @staticmethod
    def _chunks(sections: list[dict[str, Any]], file_type: str) -> list[dict[str, Any]]:
        populated = [section for section in sections if str(section["text"]).strip()]
        if file_type == "pdf":
            return [{"source_ref": f"s{section['ordinal']}", "text": section["text"].strip(),
                     "page_number": section["page_number"], "section_heading": section["heading"],
                     "table_heading": section["source_label"] if section["kind"] == "table" else None}
                    for section in populated]
        lines: list[str] = []
        line_metadata: list[dict[str, Any]] = []
        for section in populated:
            origin = {"page_number": section.get("page_number"),
                      "section_heading": section.get("heading") or section.get("source_label"),
                      "table_heading": section.get("source_label") if section.get("kind") == "table" else None}
            section_lines = str(section["text"]).splitlines() or [str(section["text"])]
            lines.extend(section_lines)
            line_metadata.extend([origin] * len(section_lines))
        return [{"source_ref": "s0", "text": "\n".join(lines), "page_number": None,
                 "section_heading": "Text document sections", "table_heading": None,
                 "line_metadata": line_metadata}] if lines else []

    @staticmethod
    def _placeholder(owner: str, record_id: str, document_id: str, prescription_id: str,
                    source_text: str, chunks: list[dict[str, Any]]) -> PrescriptionCandidate:
        excerpt = source_text[:MAX_PRESCRIPTION_TEXT_CHARS]
        source = chunks[0]
        evidence = (PrescriptionEvidence(source_document_id=document_id, page_number=source.get("page_number"),
            section_heading=source.get("section_heading") or source.get("table_heading"), exact_source_text=excerpt,
            extraction_method="text_layer", validation_state="needs_review"),)
        unknown = PrescriptionField(state="unknown")
        medicine = PrescribedMedicationCandidate(medication_candidate_id=uuid.uuid4().hex,
            original_medicine_name=unknown, strength=unknown, prescribed_dose=unknown, dosage_form=unknown,
            route=unknown, frequency=unknown, duration=unknown, explicit_start_date=unknown, explicit_end_date=unknown,
            doctor_instructions=unknown, evidence=evidence)
        return PrescriptionCandidate(prescription_id=prescription_id, owner_id=owner, record_id=record_id,
            source_document_id=document_id, prescriber=unknown, written_date=unknown,
            original_instruction_text=source_text, medicines=(medicine,), evidence=evidence)

    async def _worker(self) -> None:
        while True:
            owner, record_id, document_id, prescription_id, chunks, context, queued_at, source_duration_ms, page_count = await self.queue.get()
            key = (owner, document_id)
            async_event, thread_event = self.cancellations.get(key, (context.cancellation, threading.Event()))
            source = self.repository.active_document(owner, document_id)
            record_id = str(source["record_id"]) if source else record_id
            lease = await self.operation_registry.begin(owner, record_id, document_id,
                lambda: (async_event.set(), thread_event.set())) if self.operation_registry else None
            if self.operation_registry is not None and lease is None:
                self.queue.task_done()
                self.cancellations.pop(key, None)
                continue
            try:
                self.repository.set_document_status(owner, document_id, "processing")
                row = self.repository.document(owner, document_id)
                if row is None or row["record_id"] != record_id:
                    continue
                self.repository.set_document_status(owner, document_id, "processing", page_count=page_count,
                                                    extracted_chars=sum(len(chunk["text"]) for chunk in chunks))
                completed = None
                async for event in self.runtime.stream(context, "medical.prescription.extract", {
                    "chunks": chunks, "document_id": document_id, "record_id": record_id,
                    "prescription_id": prescription_id,
                }):
                    if event.type == "execution.completed":
                        completed = event.data.result
                    elif event.type == "execution.cancelled":
                        raise DocumentCancelled
                    elif event.type == "execution.failed":
                        raise DocumentError(event.data.code, "Prescription extraction did not complete.")
                if async_event.is_set():
                    raise DocumentCancelled
                if not isinstance(completed, dict) or not isinstance(completed.get("candidate"), dict):
                    raise DocumentError("workflow_incomplete", "Prescription extraction did not complete.")
                candidate = completed["candidate"]
                diagnostics = completed.get("diagnostics", {})
                model_calls = int(diagnostics.get("model_calls", 0))
                if model_calls > context.budget.max_model_calls:
                    raise DocumentError("model_call_budget_exceeded", "The extraction exceeded its configured model-call limit.")
                diagnostics["text_extraction_duration_ms"] = source_duration_ms
                diagnostics["total_processing_duration_ms"] = round((time.perf_counter() - queued_at) * 1000)
                if not self.repository.save_prescription(owner, record_id, candidate, diagnostics=diagnostics):
                    raise DocumentError("processing_interrupted", "The prescription could not be finalized.")
                self.repository.set_document_status(owner, document_id, "ready")
                if self.indexing is not None:
                    await self.indexing.queue_after_extraction(owner, record_id, document_id)
            except asyncio.CancelledError:
                thread_event.set()
                async_event.set()
                current = asyncio.current_task()
                if current and current.cancelling():
                    raise
                self.repository.set_document_status(owner, document_id, "cancelled", "cancelled")
            except DocumentCancelled:
                self.repository.set_document_status(owner, document_id, "cancelled", "cancelled")
            except Exception as error:
                code = error.code if isinstance(error, DocumentError) else getattr(error, "code", "prescription_extraction_failed")
                self.repository.set_document_status(owner, document_id, "failed", str(code)[:80])
            finally:
                if lease is not None:
                    await self.operation_registry.finish(owner, record_id, document_id, lease)
                self.cancellations.pop(key, None)
                self.queue.task_done()

    def cancel(self, owner_id: str, document_id: str) -> bool:
        events = self.cancellations.get((owner_id, document_id))
        if events is None:
            return False
        events[0].set()
        events[1].set()
        return True

    @staticmethod
    def public_document(row: dict[str, Any]) -> dict[str, Any]:
        return {key: row[key] for key in ("document_id", "record_id", "original_filename", "file_type", "file_size",
            "uploaded_at", "processing_status", "extraction_error_code", "page_count") if key in row}
