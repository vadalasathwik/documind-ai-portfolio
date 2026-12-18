"""Bounded, owner-scoped synthetic medical report processing."""

from __future__ import annotations

import asyncio
import logging
import traceback
import re
import sqlite3
import threading
import time
import uuid
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request, UploadFile

from ..agent_runtime.runtime import ExecutionRuntime
from ..config import Settings
from ..documents.errors import DocumentCancelled, DocumentError
from ..documents.extraction import DocumentExtractionService
from ..documents.storage import FileStorageService
from .extraction import MedicalExtractionWorkflow
from .candidate_extraction import ambiguous_table_spans, extract_candidates
from .repository import MedicalRepository
from .rag import MedicalIndexingService
from .schemas import LaboratoryObservation, NumericMeasurement, QualitativeMeasurement, ReferenceInterval, ReportedFlag, UnitValue, UserConfirmation
from .validation import assess_observation

_NUMBER = re.compile(r"(?<![\w.])[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?![\w.])")
logger = logging.getLogger("documind.medical")
MAX_MEDICAL_SOURCE_CHUNKS = 12
_MEDICAL_METADATA_LINE = re.compile(
    r"^(?:report\s+date|collection\s+date|date\s+collected|document\s+date|report\s+type|category|"
    r"title|patient|record|test|value|reference\s+range|specimen|method|fasting(?:\s+status)?|"
    r"laboratory\s+report|lab\s+report|test\s+results)\s*[:#-]", re.I,
)
_REPORT_DATE_LINE = re.compile(r"^\s*(?:report\s+date|collection\s+date|date\s+collected)\s*:\s*(\d{4}-\d{2}-\d{2})\s*$", re.I)


def _norm(value: str) -> str:
    return " ".join(value.casefold().split())


def _supported_number(value: Decimal | None, source: str) -> bool:
    if value is None:
        return False
    for match in _NUMBER.findall(source):
        try:
            if Decimal(match) == value:
                return True
        except InvalidOperation:
            continue
    return False


class MedicalProcessingService:
    def __init__(self, settings: Settings, repository: MedicalRepository, storage: FileStorageService,
                 runtime: ExecutionRuntime, extraction_workflow: MedicalExtractionWorkflow,
                 indexing: MedicalIndexingService | None = None, operation_registry=None) -> None:
        self.settings, self.repository, self.storage = settings, repository, storage
        self.runtime, self.workflow = runtime, extraction_workflow
        self.indexing = indexing
        self.operation_registry = operation_registry
        self.max_model_calls = min(MAX_MEDICAL_SOURCE_CHUNKS, settings.resource_max_model_calls)
        self.text_extractor = DocumentExtractionService(settings.max_document_pages, settings.max_extracted_chars)
        self.queue: asyncio.Queue[tuple[str, str, Any, float]] = asyncio.Queue(settings.document_queue_size)
        self.tasks: list[asyncio.Task[None]] = []
        self.cancellations: dict[tuple[str, str], tuple[asyncio.Event, threading.Event]] = {}

    def prepare(self) -> None:
        self.repository.initialize()
        self.storage.initialize()
        self.storage.clear_temporary_files()
        self.repository.fail_interrupted_uploads()

    async def start(self) -> None:
        self.tasks = [asyncio.create_task(self._worker()) for _ in range(min(2, self.settings.document_worker_concurrency))]

    async def stop(self) -> None:
        for _, (async_event, thread_event) in list(self.cancellations.items()):
            async_event.set()
            thread_event.set()
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks.clear()

    async def upload(self, upload: UploadFile, request: Request, *, record_id: str | None = None) -> dict[str, Any]:
        owner = request.state.user_id
        if not owner:
            raise HTTPException(401, "Sign in to continue.")
        if self.queue.full():
            raise HTTPException(429, "Medical processing capacity is full. Try again shortly.")
        context, _ = self.runtime.create_context(request, assistant_domain="medical", workflow_id="medical.extract",
                                                max_model_calls=self.max_model_calls, max_tool_calls=0, max_retrieval_operations=0)
        stored = await self.storage.store_upload(upload, owner)
        try:
            row = self.repository.create_upload(owner_id=owner, record_id=record_id, require_existing_record=record_id is not None, document={
                "document_id": stored.id, "original_filename": stored.original_filename, "file_type": stored.file_type,
                "file_size": stored.size, "sha256": stored.sha256, "storage_key": stored.storage_key,
            })
            self.queue.put_nowait((owner, stored.id, context, time.perf_counter()))
            self.cancellations[(owner, stored.id)] = (context.cancellation, threading.Event())
            return self.public_document(row)
        except ValueError as exc:
            self.storage.delete(stored.storage_key)
            raise HTTPException(404, "Medical record not found.") from exc
        except sqlite3.IntegrityError as exc:
            self.repository.delete_document(owner, stored.id)
            self.storage.delete(stored.storage_key)
            if "medical_documents.owner_id, medical_documents.sha256" in str(exc):
                raise DocumentError("duplicate_medical_report", "This report has already been uploaded.", 409) from exc
            raise DocumentError("medical_upload_failed", "The report could not be saved.") from exc
        except Exception:
            self.repository.delete_document(owner, stored.id)
            self.storage.delete(stored.storage_key)
            raise

    async def upload_reference_document(
        self, upload: UploadFile, request: Request, *, record_id: str, category: str,
    ) -> dict[str, Any]:
        """Persist a manually classified summary/history source using one deterministic text pass."""
        if category not in {"visit_note", "discharge_summary", "other"}:
            raise HTTPException(422, "Choose a supported summary, historical, or other document category.")
        owner = request.state.user_id
        if not owner:
            raise HTTPException(401, "Sign in to continue.")
        stored = await self.storage.store_upload(upload, owner)
        created = False
        started = time.perf_counter()
        try:
            row = self.repository.create_upload(owner_id=owner, record_id=record_id, require_existing_record=True, document={
                "document_id": stored.id, "original_filename": stored.original_filename, "file_type": stored.file_type,
                "file_size": stored.size, "sha256": stored.sha256, "storage_key": stored.storage_key,
            })
            created = True
            extracted = await asyncio.to_thread(self.text_extractor.extract,
                self.storage.path_for_key(stored.storage_key), stored.file_type, None)
            sections = [section for section in extracted.sections if str(section.get("text", "")).strip()]
            if not sections:
                raise DocumentError("insufficient_extractable_text", "This file has no supported text layer. Scanned-image OCR is unavailable.")
            if extracted.char_count > 120_000:
                raise DocumentError("medical_source_too_large", "This medical source exceeds the 120,000-character review limit.", 413)
            evidence = [{
                "evidence_id": uuid.uuid4().hex,
                "page_number": section.get("page_number"),
                "section_heading": section.get("heading"),
                "table_heading": section.get("source_label") if section.get("kind") == "table" else None,
                "original_extracted_text": str(section["text"])[:12_000],
                "original_report_date_text": None,
                "extraction_method": "text_layer",
                "validation_state": "validated",
            } for section in sections[:12]]
            elapsed = round((time.perf_counter() - started) * 1000)
            report = {
                "report_id": uuid.uuid4().hex,
                "category_state": "present", "category": category,
                "report_date_state": "missing", "report_date": None,
                "original_report_date_text": None,
                "title": stored.original_filename,
                "extraction_confidence_state": "unknown", "extraction_confidence": None,
                "evidence": evidence, "observations": [],
                "extraction_diagnostics": {"classification": "user_selected", "model_calls": 0},
                "telemetry": {"model_calls": 0, "actual_provider_input_tokens": None,
                    "output_tokens": None, "inference_duration_ms": 0, "model_load_duration_ms": None,
                    "generation_tokens_per_second": None,
                    "text_extraction_duration_ms": elapsed, "total_processing_duration_ms": elapsed},
            }
            if not self.repository.set_document_status(owner, stored.id, "processing",
                    page_count=extracted.page_count, extracted_chars=extracted.char_count):
                raise DocumentError("medical_source_unavailable", "The medical source could not be finalized.")
            if not self.repository.persist_extraction(owner, stored.id, report, []):
                raise DocumentError("medical_source_unavailable", "The medical source could not be finalized.")
            saved = self.repository.document(owner, stored.id)
            if saved is None:
                raise DocumentError("medical_source_unavailable", "The medical source could not be finalized.")
            if self.indexing is not None:
                await self.indexing.queue_after_extraction(owner, record_id, stored.id)
            return self.public_document(saved)
        except sqlite3.IntegrityError as exc:
            if created:
                self.repository.delete_document(owner, stored.id)
            self.storage.delete(stored.storage_key)
            if "medical_documents.owner_id, medical_documents.sha256" in str(exc):
                raise DocumentError("duplicate_medical_source", "This document was already added to this Medical workspace.", 409) from exc
            raise DocumentError("medical_upload_failed", "The medical document could not be saved.") from exc
        except BaseException:
            if created:
                self.repository.delete_document(owner, stored.id)
            self.storage.delete(stored.storage_key)
            raise

    async def _worker(self) -> None:
        while True:
            owner, document_id, context, queued_at = await self.queue.get()
            key = (owner, document_id)
            events = self.cancellations.get(key)
            async_cancel, thread_cancel = events if events else (context.cancellation, threading.Event())
            self.cancellations[key] = (async_cancel, thread_cancel)
            source = self.repository.active_document(owner, document_id)
            record_id = str(source["record_id"]) if source else ""
            lease = await self.operation_registry.begin(owner, record_id, document_id,
                lambda: (async_cancel.set(), thread_cancel.set())) if self.operation_registry else None
            if self.operation_registry is not None and lease is None:
                self.queue.task_done()
                self.cancellations.pop(key, None)
                continue
            try:
                self.repository.set_document_status(owner, document_id, "processing")
                row = self.repository.document(owner, document_id)
                if row is None:
                    continue
                path = self.storage.path_for_key(row["storage_key"])
                extraction_started = time.perf_counter()
                extracted = await asyncio.to_thread(self.text_extractor.extract, path, row["file_type"], thread_cancel)
                text_extraction_duration_ms = round((time.perf_counter() - extraction_started) * 1000)
                if not extracted.sections or not any(section["text"].strip() for section in extracted.sections):
                    raise DocumentError("insufficient_extractable_text", "The report contains no supported text layer. Scanned-image OCR is unavailable.")
                chunks: list[dict[str, Any]] = []
                for section in extracted.sections:
                    text = section["text"].strip()
                    if not text:
                        continue
                    if len(text) > 5000:
                        # Split on paragraph boundaries while preserving source section metadata.
                        pieces = [text[index:index + 4500] for index in range(0, len(text), 4500)]
                    else:
                        pieces = [text]
                    for piece_index, piece in enumerate(pieces):
                        if len(chunks) >= self.max_model_calls:
                            raise DocumentError("report_too_complex", "This report exceeds the bounded extraction section limit.", 413)
                        chunks.append({"source_ref": f"s{section['ordinal']}-{piece_index}", "text": piece[:12000],
                                       "page_number": section["page_number"], "section_heading": section["heading"],
                                       "table_heading": section["source_label"] if section["kind"] == "table" else None})
                self.repository.set_document_status(owner, document_id, "processing", page_count=extracted.page_count,
                                                    extracted_chars=extracted.char_count)
                report, observations, telemetry = await self._execute(context, chunks, owner, document_id)
                if async_cancel.is_set():
                    raise DocumentCancelled
                telemetry["text_extraction_duration_ms"] = text_extraction_duration_ms
                telemetry["total_processing_duration_ms"] = round((time.perf_counter() - queued_at) * 1000)
                report.update({"report_id": uuid.uuid4().hex, "telemetry": telemetry})
                persisted = self.repository.persist_extraction(owner, document_id, report, observations)
                if not persisted:
                    raise DocumentError("processing_interrupted", "The report could not be finalized.")
                if self.indexing is not None:
                    saved_source = self.repository.document(owner, document_id)
                    if saved_source is not None:
                        await self.indexing.queue_after_extraction(owner, saved_source["record_id"], document_id)
            except asyncio.CancelledError:
                thread_cancel.set()
                async_cancel.set()
                current_task = asyncio.current_task()
                if current_task is not None and current_task.cancelling():
                    raise
                self.repository.set_document_status(owner, document_id, "cancelled", "cancelled")
            except DocumentCancelled:
                self.repository.set_document_status(owner, document_id, "cancelled", "cancelled")
            except Exception as exc:
                code = exc.code if isinstance(exc, DocumentError) else getattr(exc, "code", "extraction_failed")
                trace = ">".join(f"{frame.name}:{frame.lineno}" for frame in traceback.extract_tb(exc.__traceback__)[-5:])
                logger.warning("Medical document processing failed code=%s exception_type=%s trace=%s",
                    str(code)[:80], type(exc).__name__, trace)
                source = self.repository.document(owner, document_id)
                if source is not None and self.indexing is not None:
                    try:
                        await self.indexing.delete_index(owner, source["record_id"], document_id)
                    except Exception as cleanup_error:
                        logger.warning("Medical index cleanup failed exception_type=%s", type(cleanup_error).__name__)
                    rag_id = self.repository.rag_id_for_document(owner, source["record_id"], document_id)
                    if rag_id is None:
                        from .rag import medical_rag_id
                        rag_id = medical_rag_id(owner, source["record_id"], document_id)
                    self.repository.set_index_by_rag_id(owner, rag_id, "failed", 0, str(code)[:80])
                self.repository.set_document_status(owner, document_id, "failed", str(code)[:80])
            finally:
                if lease is not None:
                    await self.operation_registry.finish(owner, record_id, document_id, lease)
                self.cancellations.pop(key, None)
                self.queue.task_done()

    async def _execute(self, context: Any, chunks: list[dict[str, Any]], owner: str, document_id: str):
        deterministic = self._deterministic_completed(chunks)
        if deterministic is not None:
            processing_durations: dict[str, int] = {}
            report, observations, _ = self._validate_output(
                deterministic, chunks, owner, document_id, processing_durations,
                deterministic_only=True,
            )
            return report, observations, {
                "model_name": None, "model_calls": 0, "actual_provider_input_tokens": None,
                "output_tokens": None, "inference_duration_ms": 0, "model_load_duration_ms": None,
                "generation_tokens_per_second": None, **processing_durations,
            }
        completed = None
        async for event in self.runtime.stream(context, "medical.extract", {"chunks": chunks}):
            if event.type == "execution.completed":
                completed = event.data.result
            elif event.type == "execution.cancelled":
                raise DocumentCancelled
            elif event.type == "execution.failed":
                raise DocumentError(event.data.code, "The report extraction did not complete.")
        if not isinstance(completed, dict):
            raise DocumentError("workflow_incomplete", "The report extraction did not complete.")
        processing_durations: dict[str, int] = {}
        report, observations, _ = self._validate_output(completed, chunks, owner, document_id, processing_durations)
        usage = context.usage
        metrics = [item["telemetry"] for item in completed["extractions"] if isinstance(item, dict) and isinstance(item.get("telemetry"), dict)]
        load_values = [item.get("load_duration") for item in metrics]
        eval_durations = [item.get("eval_duration") for item in metrics]
        eval_counts = [item.get("eval_count") for item in metrics]
        generation_speed = None
        if metrics and all(isinstance(value, int) and value > 0 for value in eval_durations) and all(isinstance(value, int) and value >= 0 for value in eval_counts):
            total_eval_ns = sum(eval_durations)
            generation_speed = round(sum(eval_counts) / (total_eval_ns / 1_000_000_000), 2) if total_eval_ns else None
        telemetry = {
            "model_name": context.model.generation_model,
            "model_calls": usage.model_calls,
            "actual_provider_input_tokens": usage.actual_input_tokens,
            "output_tokens": usage.output_tokens,
            "inference_duration_ms": sum(int(item.get("inference_duration_ms", 0)) for item in metrics),
            "model_load_duration_ms": sum(load_values) // 1_000_000 if metrics and all(isinstance(value, int) for value in load_values) else None,
            "generation_tokens_per_second": generation_speed,
            **processing_durations,
        }
        return report, observations, telemetry

    @staticmethod
    def _deterministic_completed(chunks: list[dict[str, Any]]) -> dict[str, Any] | None:
        """Use zero-call extraction only when every source line has a narrowly supported role."""
        from .candidate_extraction import ambiguous_table_spans, extract_candidates

        all_text = "\n".join(str(chunk.get("text", "")) for chunk in chunks)
        if not re.search(r"\b(?:laboratory|lab report|test results)\b", all_text, re.I):
            return None
        category_line = re.search(r"^\s*(?:report\s+type|category)\s*:\s*laboratory\s*$", all_text, re.I | re.M)
        lab_heading = re.search(r"^\s*(?:synthetic\s+)?(?:laboratory|lab)\s+(?:report|results)\b", all_text, re.I | re.M)
        if not (category_line or lab_heading):
            return None
        outputs: list[dict[str, Any]] = []
        for chunk in chunks:
            text = str(chunk.get("text", ""))
            if ambiguous_table_spans(text):
                return None
            candidates = extract_candidates(text, source_ref=str(chunk["source_ref"]))
            candidate_lines = {candidate.source_span.strip() for candidate in candidates}
            test_names = [match.group(1).strip() for match in re.finditer(r"^\s*test\s*:\s*(.{1,80}?)\s*$", text, re.I | re.M)]
            date_value: str | None = None
            date_original: str | None = None
            for line in text.splitlines():
                stripped = line.strip()
                if not stripped:
                    continue
                if stripped in candidate_lines:
                    continue
                date_match = _REPORT_DATE_LINE.fullmatch(stripped)
                if date_match:
                    try:
                        date.fromisoformat(date_match.group(1))
                    except ValueError:
                        return None
                    date_value, date_original = date_match.group(1), date_match.group(1)
                    continue
                test_context = any(re.match(rf"^{re.escape(name)}\s+(?:specimen|method)\s*:", stripped, re.I) for name in test_names)
                synthetic_notice = re.fullmatch(
                    r"(?:synthetic\s+test\s+fixture\s*-\s*not\s+for\s+clinical\s+use|"
                    r"all\s+patient\s+details,\s*measurements\s+and\s+instructions\s+are\s+fictional\.\s*"
                    r"not\s+a\s+valid\s+medical\s+report\s+or\s+prescription\.?)", stripped, re.I)
                if _MEDICAL_METADATA_LINE.match(stripped) or test_context or synthetic_notice or re.fullmatch(
                    r"(?:synthetic\s+)?(?:laboratory|lab)\s+(?:report|results)\s*", stripped, re.I
                ):
                    continue
                return None
            outputs.append({
                "source_ref": str(chunk["source_ref"]),
                "report": {"category_state": "present", "category": "laboratory",
                    "report_date_state": "present" if date_value else "missing",
                    "report_date": date_value, "original_report_date_text": date_original,
                    "title": None, "observations": []},
            })
        if not any(extract_candidates(str(chunk.get("text", "")), source_ref=str(chunk["source_ref"])) for chunk in chunks):
            return None
        return {"extractions": outputs, "strategy": "deterministic_labelled_report"}

    def _validate_output(self, completed: dict[str, Any], chunks: list[dict[str, Any]], owner: str, document_id: str,
                         processing_durations: dict[str, int] | None = None, *, deterministic_only: bool = False):
        # The workflow payload is deliberately validated again at the persistence boundary.
        from .extraction import MedicalExtractionOutput
        sources = {str(item["source_ref"]): item for item in chunks}
        extractions = completed.get("extractions")
        if not isinstance(extractions, list):
            raise DocumentError("invalid_extraction", "The structured extraction was invalid.")
        deterministic_started = time.perf_counter()
        deterministic: list[dict[str, Any]] = []
        by_source_label: dict[tuple[str, str], list[dict[str, Any]]] = {}
        ambiguous_associations: list[dict[str, str]] = []
        raw_by_source_label: dict[tuple[str, str], dict[str, Any]] = {}
        incomplete_refs = {str(item.get("source_ref")) for item in extractions
                           if isinstance(item, dict) and item.get("model_incomplete") is True}
        for source in chunks:
            ambiguous_associations.extend({"source_ref": str(source["source_ref"]), "source_span": span}
                                          for span in ambiguous_table_spans(source["text"]))
            for candidate in extract_candidates(source["text"], source_ref=str(source["source_ref"]),
                    page_number=source["page_number"], section_heading=source["section_heading"],
                    table_heading=source["table_heading"]):
                candidate_item = {"source_ref": source["source_ref"], "observation": candidate.observation.model_dump(mode="json"),
                    "_source_span": candidate.source_span, "_extraction_method": "table_parser", "_review_reason": candidate.review_reason}
                deterministic.append(candidate_item)
                by_source_label.setdefault((str(source["source_ref"]), _norm(candidate.observation.analyte_name)), []).append(candidate_item)
        if processing_durations is not None:
            processing_durations["deterministic_extraction_duration_ms"] = round((time.perf_counter() - deterministic_started) * 1000)
        reconciliation_started = time.perf_counter()
        for model_item in extractions:
            if not isinstance(model_item, dict) or not isinstance(model_item.get("observation"), dict):
                continue
            data = model_item["observation"]
            model_key = (str(model_item.get("source_ref", "")), _norm(str(data.get("analyte_name", ""))))
            raw_by_source_label[model_key] = data
            candidates = by_source_label.get(model_key, [])
            if candidates:
                verified = candidates[0]["observation"]
                if data.get("result_state") in {"present", "invalid", "unsupported"} and (
                    str(data.get("numeric_value")) != str(verified.get("numeric_value"))
                    or _norm(str(data.get("unit_text") or "")) != _norm(str(verified.get("unit_text") or ""))):
                    candidates[0]["_review_reason"] = "model_candidate_conflict"
        for matching in by_source_label.values():
            if len(matching) > 1:
                for candidate in matching:
                    candidate["_review_reason"] = "duplicate_source_observations"
        reconciliation_events: list[dict[str, Any]] = []
        for key, matching in by_source_label.items():
            model_data = raw_by_source_label.get(key)
            if deterministic_only:
                outcome = "deterministic_only"
                raw_summary = None
            elif model_data is not None:
                outcome = "model_unknown" if model_data.get("result_state") in {"unknown", "missing", "ambiguous"} else (
                    "model_conflict" if matching[0].get("_review_reason") == "model_candidate_conflict" else "model_match")
                raw_summary = {field: model_data.get(field) for field in (
                    "result_state", "result_kind", "numeric_value", "qualitative_term", "unit_state", "unit_text",
                    "range_state", "range_text", "reported_flag_label", "reported_flag_meaning", "evidence_quote")
                    if field in model_data}
            else:
                outcome = "model_incomplete" if key[0] in incomplete_refs else "model_omitted"
                raw_summary = None
            reconciliation_events.append({"source_ref": key[0], "analyte_name": matching[0]["observation"]["analyte_name"],
                                         "outcome": outcome, "model_candidate": raw_summary})
        extractions = [item for item in extractions if not (isinstance(item, dict) and isinstance(item.get("observation"), dict)
            and (str(item.get("source_ref", "")), _norm(str(item["observation"].get("analyte_name", "")))) in by_source_label)] + deterministic
        if processing_durations is not None:
            processing_durations["reconciliation_duration_ms"] = round((time.perf_counter() - reconciliation_started) * 1000)
        if sum(1 for item in extractions if isinstance(item, dict) and "observation" in item) > 120:
            raise DocumentError("too_many_observations", "This report contains too many extractable observations for one bounded review.", 413)
        report_fields: dict[str, Any] = {"category_state": "missing", "category": None, "report_date_state": "missing",
                                        "report_date": None, "original_report_date_text": None, "title": None}
        observation_items: list[dict[str, Any]] = []
        source_seen: set[str] = set()
        report_evidence: list[dict[str, Any]] = []
        for ambiguous in ambiguous_associations:
            source = sources[ambiguous["source_ref"]]
            report_evidence.append({"evidence_id": uuid.uuid4().hex, "page_number": source["page_number"],
                "section_heading": source["section_heading"], "table_heading": source["table_heading"],
                "original_extracted_text": ambiguous["source_span"], "original_report_date_text": None,
                "extraction_method": "table_parser", "validation_state": "needs_review"})
        for item in extractions:
            if not isinstance(item, dict) or item.get("source_ref") not in sources:
                raise DocumentError("invalid_source_reference", "The extraction returned an invalid source reference.")
            ref, source = str(item["source_ref"]), sources[str(item["source_ref"])]
            if item.get("model_incomplete") is True:
                report_evidence.append({"evidence_id": uuid.uuid4().hex, "page_number": source["page_number"],
                    "section_heading": source["section_heading"], "table_heading": source["table_heading"],
                    "original_extracted_text": source["text"][:12000], "original_report_date_text": None,
                    "extraction_method": "unknown", "validation_state": "needs_review"})
                continue
            if "report" not in item:
                continue
            parsed = MedicalExtractionOutput.model_validate({**item["report"], "observations": []})
            if not source_seen:
                report_fields = parsed.model_dump(mode="json", exclude={"observations"})
            source_text = source["text"]
            date_supported = bool(parsed.original_report_date_text and _norm(parsed.original_report_date_text) in _norm(source_text))
            if parsed.report_date_state == "present" and not date_supported:
                report_fields["report_date_state"] = "ambiguous"
                report_fields["report_date"] = None
                report_fields["original_report_date_text"] = None
            elif date_supported:
                report_fields["report_date"] = parsed.report_date
                report_fields["report_date_state"] = "present"
                report_fields["original_report_date_text"] = parsed.original_report_date_text
            category_supported = bool(parsed.category and _norm(parsed.category) in _norm(source_text))
            if parsed.category_state == "present" and not category_supported:
                report_fields["category_state"] = "unsupported"
                report_fields["category"] = None
            elif category_supported:
                report_fields["category_state"] = "present"
                report_fields["category"] = parsed.category
            if parsed.title and _norm(parsed.title) not in _norm(source_text):
                report_fields["title"] = None
            source_seen.add(ref)
            report_evidence.append({"evidence_id": uuid.uuid4().hex, "page_number": source["page_number"],
                "section_heading": source["section_heading"], "table_heading": source["table_heading"],
                "original_extracted_text": source_text[:12000],
                "original_report_date_text": parsed.original_report_date_text if date_supported else None,
                "extraction_method": "text_layer", "validation_state": "validated" if (not parsed.report_date or date_supported) else "needs_review"})
        for item in extractions:
            if not isinstance(item, dict) or "observation" not in item:
                continue
            ref, source = str(item["source_ref"]), sources[str(item["source_ref"])]
            extracted = item["observation"]
            # Validate the model-created data shape before applying deterministic evidence checks.
            from .extraction import ExtractedObservation
            value = ExtractedObservation.model_validate(extracted)
            if value.source_ref != ref:
                raise DocumentError("invalid_source_reference", "An observation referenced a different source section.")
            source_text = source["text"]
            source_span = str(item.get("_source_span") or source_text[:12000])
            extraction_method = str(item.get("_extraction_method") or "text_layer")
            review_reason = item.get("_review_reason")
            quote_ok = _norm(value.evidence_quote) in _norm(source_span)
            measurement_ok = _norm(value.original_measurement_text) in _norm(source_span)
            analyte_ok = _norm(value.analyte_name) in _norm(source_span)
            unit_ok = value.unit_text is None or _norm(value.unit_text) in _norm(source_text)
            range_ok = value.range_text is None or _norm(value.range_text) in _norm(source_text)
            value_ok = value.result_kind != "numeric" or value.result_state != "present" or _supported_number(value.numeric_value, value.original_measurement_text)
            if value.result_kind == "qualitative" and value.result_state == "present":
                value_ok = bool(value.qualitative_term and _norm(value.qualitative_term) in _norm(value.original_measurement_text))
            bounds_ok = value.range_state != "present" or all(bound is None or _supported_number(bound, value.range_text or "") for bound in (value.range_lower, value.range_upper))
            state = "validated" if all((quote_ok, analyte_ok, measurement_ok, unit_ok, range_ok, value_ok, bounds_ok)) and value.normalization_issue is None and not review_reason else "needs_review"
            confirmation = UserConfirmation()
            unit = UnitValue(state=value.unit_state, original_text=value.unit_text)
            result = NumericMeasurement(state=value.result_state, value=value.numeric_value,
                                        original_display_text=value.original_measurement_text, unit=unit) if value.result_kind == "numeric" else QualitativeMeasurement(
                                        state=value.result_state if value.result_state in {"present", "unknown", "missing", "ambiguous"} else "unknown",
                                        reported_term=value.qualitative_term if value.result_state in {"present", "unknown", "missing", "ambiguous"} else None,
                                        original_display_text=value.original_measurement_text)
            interval = ReferenceInterval(state=value.range_state, lower=value.range_lower, upper=value.range_upper,
                                         lower_inclusive=value.lower_inclusive, upper_inclusive=value.upper_inclusive,
                                         unit=UnitValue(state=value.range_unit_state, original_text=value.range_unit_text), original_text=value.range_text)
            flag = ReportedFlag(original_label=value.reported_flag_label, meaning=value.reported_flag_meaning) if value.reported_flag_label else None
            observation = LaboratoryObservation(observation_id=uuid.uuid4().hex, report_id="pending", owner_id=owner,
                analyte_name=value.analyte_name, result=result, reference_interval=interval, reported_flag=flag,
                extraction_confidence={"state":"unknown"}, confirmation=confirmation,
                evidence=({"source_document_id":document_id, "page_number":source["page_number"], "section_heading":source["section_heading"],
                          "table_heading":source["table_heading"], "original_extracted_text":source_span[:12000],
                          "original_measurement_text":value.original_measurement_text,
                          "original_unit_text":value.unit_text if unit_ok else None,
                          "original_reference_range_text":value.range_text if range_ok else None,
                          "extraction_method":extraction_method, "validation_state":state},))
            assessment = assess_observation(observation)
            observation_items.append({"observation_id": observation.observation_id, "values": {
                "analyte_name": value.analyte_name, "result_kind": value.result_kind, "result_state": value.result_state,
                "measurement_text": value.original_measurement_text, "numeric_value": str(value.numeric_value) if value.numeric_value is not None else None,
                "qualitative_term": value.qualitative_term, "unit_state": value.unit_state, "unit_text": value.unit_text,
                "range_state": value.range_state, "range_lower": str(value.range_lower) if value.range_lower is not None else None,
                "range_upper": str(value.range_upper) if value.range_upper is not None else None, "lower_inclusive": value.lower_inclusive,
                "upper_inclusive": value.upper_inclusive, "range_text": value.range_text, "range_unit_state": value.range_unit_state,
                "range_unit_text": value.range_unit_text, "reported_flag_label": value.reported_flag_label,
                "reported_flag_meaning": value.reported_flag_meaning, "comparison_outcome": assessment.outcome,
                "comparison_reason_codes": list(assessment.reason_codes) + ([value.normalization_issue] if value.normalization_issue else []) + ([str(review_reason)] if review_reason else []),
                "evidence_validation_state": state,
            }, "evidence": [{"evidence_id": uuid.uuid4().hex, "page_number": source["page_number"],
                "section_heading": source["section_heading"], "table_heading": source["table_heading"],
                "original_extracted_text": source_span[:12000], "original_measurement_text": value.original_measurement_text,
                "original_unit_text": value.unit_text if unit_ok else None, "original_reference_range_text": value.range_text if range_ok else None,
                "extraction_method":extraction_method, "validation_state":state}]})
        report_fields["extraction_diagnostics"] = {"reconciliation_events": reconciliation_events,
                                                   "ambiguous_associations": ambiguous_associations}
        report_fields["report_id"] = uuid.uuid4().hex
        report_fields["observations"] = observation_items
        report_fields["evidence"] = report_evidence
        return report_fields, observation_items, {}

    @staticmethod
    def public_document(row: dict[str, Any]) -> dict[str, Any]:
        return {key: row[key] for key in ("document_id", "original_filename", "file_type", "file_size", "uploaded_at", "processing_status", "extraction_error_code", "page_count") if key in row}

    def cancel(self, owner: str, document_id: str) -> bool:
        if self.repository.document(owner, document_id) is None:
            return False
        events = self.cancellations.get((owner, document_id))
        if events is None:
            return False
        events[0].set()
        events[1].set()
        return True
