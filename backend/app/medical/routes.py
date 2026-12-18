"""Authenticated endpoints for the synthetic-only Medical report workflow."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

import asyncio
import logging
from contextlib import AsyncExitStack
from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field, field_validator
import psycopg
from ..rag.schemas import RagChatRequest
from ..schemas import ChatMessage
from ..agent_runtime.runtime import encode_legacy_sse, format_sse
from ..agent_runtime.streaming import CancellableStreamingResponse
from fastapi.responses import FileResponse, JSONResponse, Response

from .repository import MedicalRepository
from .schemas import LaboratoryObservation, NumericMeasurement, QualitativeMeasurement, ReferenceInterval, ReportedFlag, SourceEvidence, UnitValue, UserConfirmation
from .service import MedicalProcessingService
from .rag import medical_rag_id
from .prescription_service import PrescriptionProcessingService
from .laboratory import LaboratoryService
from .history import HistoryRequestError, MedicalHistoryService
from .context_contracts import ContextUpdate
from .prescription_contracts import PrescriptionHeaderCorrection
from .validation import assess_observation
from .understanding import PatientUnderstandingService
from .references import APPROVED_REFERENCE_CATALOG
from ..documents.errors import DocumentError
from ..rag.errors import RagError
from .question import MEDICAL_QUESTION_MAX_CODEPOINTS, normalize_medical_question
from .qa import MedicalChatPayload

router = APIRouter(prefix="/api/medical", tags=["medical-preview"])
logger = logging.getLogger("documind.medical.routes")

_WORKSPACE_INDEX_STATUSES = frozenset({
    "queued", "indexing", "ready", "failed", "cancelled", "stale", "missing", "incomplete", "unavailable",
})


def _safe_index_error_code(value: Any) -> str | None:
    if (not isinstance(value, str) or not 1 <= len(value) <= 80 or not value[0].islower()
            or not value.isascii() or not value.replace("_", "").isalnum()):
        return None
    return value


def _workspace_index_fields(vector: dict[str, Any] | None, row: dict[str, Any]) -> dict[str, Any]:
    """Normalize the optional PostgreSQL projection into the workspace API contract."""
    if vector is None:
        status = "missing" if row.get("index_status") == "ready" else row.get("index_status")
        return {
            "index_status": status,
            "index_progress": None if status == "missing" else row.get("index_progress"),
            "index_chunk_count": 0,
            "embedding_count": 0,
            "index_error_code": _safe_index_error_code(row.get("index_error_code")),
            "indexed": False,
        }

    raw_status = vector.get("status")
    status = raw_status if isinstance(raw_status, str) and raw_status in _WORKSPACE_INDEX_STATUSES else "unavailable"
    progress = vector.get("progress")
    if type(progress) is not int or not 0 <= progress <= 100:
        progress = None
    ready = status == "ready" and vector.get("ready") is True and progress == 100
    # A partial or contradictory ready state is never represented as indexed.
    if status == "ready" and not ready:
        status = "incomplete"
    chunk_count = vector.get("chunk_count")
    embedding_count = vector.get("embedding_count")
    error_code = vector.get("error_code")
    return {
        "index_status": status,
        "index_progress": progress,
        "index_chunk_count": chunk_count if type(chunk_count) is int and chunk_count >= 0 else 0,
        "embedding_count": embedding_count if type(embedding_count) is int and embedding_count >= 0 else 0,
        "index_error_code": _safe_index_error_code(error_code),
        "indexed": ready,
    }


def _enabled(request: Request) -> MedicalProcessingService:
    if not request.app.state.settings.medical_ingestion_enabled:
        raise HTTPException(404, "Medical report ingestion is not enabled in this development runtime.")
    return request.app.state.medical_processing


def _repository(request: Request) -> MedicalRepository:
    return request.app.state.medical_repository


class ObservationCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    analyte_name: str = Field(min_length=1, max_length=240)
    measurement_text: str = Field(min_length=1, max_length=240)
    numeric_value: str | None = Field(default=None, max_length=80)
    qualitative_term: str | None = Field(default=None, max_length=240)
    unit_state: Literal["present", "unknown", "missing", "ambiguous", "unsupported"]
    unit_text: str | None = Field(default=None, max_length=120)
    reason: str = Field(min_length=1, max_length=1000)


class PrescriptionMedicationConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reviewed_fields: set[str] = Field(min_length=10, max_length=10)


class PrescriptionMedicationCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field_name: str = Field(min_length=1, max_length=80)
    value: str = Field(min_length=1, max_length=2000)
    reason: str = Field(min_length=1, max_length=1000)


class PrescriptionHeaderConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reviewed: Literal[True]


class MedicalQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=MEDICAL_QUESTION_MAX_CODEPOINTS)
    record_id: str | None = Field(default=None, min_length=1, max_length=128)
    conversation_id: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("question", mode="before")
    @classmethod
    def normalize_question(cls, value: Any) -> Any:
        return normalize_medical_question(value) if isinstance(value, str) else value


_MEDICAL_RUNTIME_FAILURES: dict[str, tuple[int, str, str]] = {
    "invalid_query": (422, "invalid_query", "Enter a Medical question of 1 to 512 characters."),
    "authentication_required": (401, "authentication_required", "Sign in to continue."),
    "session_expired": (401, "session_expired", "Your session expired. Sign in again."),
    "medical_collection_not_found": (404, "medical_collection_not_found", "The selected Medical collection is unavailable."),
    "medical_scope_unavailable": (404, "medical_collection_not_found", "The selected Medical collection is unavailable."),
    "document_not_found": (404, "medical_document_not_found", "A source document in this collection is unavailable."),
    "medical_scope_violation": (403, "medical_scope_violation", "The request is outside the authorized Medical collection."),
    "document_scope_violation": (403, "medical_scope_violation", "The request is outside the authorized Medical collection."),
    "invalid_document_scope": (422, "invalid_document_scope", "Choose a valid Medical document collection."),
    "medical_document_not_ready": (409, "indexing_not_ready", "Finish indexing every document in this collection before asking."),
    "document_not_indexed": (409, "indexing_not_ready", "Finish indexing every document in this collection before asking."),
    "document_not_ready": (409, "indexing_not_ready", "Finish processing every document in this collection before asking."),
    "index_model_stale": (409, "indexing_not_ready", "Reindex this collection before asking a question."),
    "medical_index_stale": (409, "indexing_not_ready", "Reindex this collection before asking a question."),
    "source_changed_during_indexing": (409, "indexing_not_ready", "A source changed during indexing. Retry indexing before asking."),
    "indexing_not_ready": (409, "indexing_not_ready", "A document projection is not ready; retry its indexing before asking."),
    "vector_database_unavailable": (503, "vector_database_unavailable", "Local vector search is unavailable. Check the isolated PostgreSQL service."),
    "medical_index_unavailable": (503, "vector_database_unavailable", "Local vector search is unavailable. Check the isolated PostgreSQL service."),
    "embedding_model_unavailable": (503, "embedding_model_unavailable", "The local Nomic embedding model is unavailable."),
    "embedding_provider_unavailable": (503, "embedding_provider_unavailable", "The local embedding service is unavailable."),
    "embedding_timeout": (504, "embedding_timeout", "The local embedding service timed out. Try again later."),
    "embedding_request_failed": (502, "embedding_request_failed", "The local embedding service could not process this request."),
    "invalid_embedding_response": (502, "invalid_embedding_response", "The local embedding service returned an invalid response."),
    "invalid_embedding_dimensions": (502, "invalid_embedding_response", "The local embedding service returned an invalid response."),
    "invalid_embedding_values": (502, "invalid_embedding_response", "The local embedding service returned an invalid response."),
    "embedding_input_too_large": (413, "embedding_input_too_large", "The selected evidence exceeds the embedding service's input limit."),
    "invalid_embedding_batch": (413, "invalid_embedding_batch", "The selected evidence exceeds the embedding service's batch limit."),
    "provider_unavailable": (503, "provider_unavailable", "The local answer model is unavailable. Check Ollama and the configured model."),
    "model_unavailable": (503, "model_unavailable", "The configured local answer model is unavailable."),
    "provider_timeout": (504, "provider_timeout", "The local answer model timed out. Try again later."),
    "execution_timeout": (504, "execution_timeout", "The Medical answer exceeded its time limit. Try again later."),
    "inference_busy": (429, "inference_busy", "The local model is busy. Try again shortly."),
    "queue_capacity_exceeded": (503, "queue_capacity_exceeded", "Local assistant capacity is full. Try again shortly."),
    "queue_timeout": (503, "queue_timeout", "Local assistant capacity did not become available in time."),
    "user_limit_reached": (429, "user_limit_reached", "Your local assistant request limit has been reached."),
    "execution_budget_exceeded": (429, "execution_budget_exceeded", "The Medical workflow reached its configured resource limit."),
    "execution_conflict": (409, "execution_conflict", "The Medical conversation changed. Refresh its history and try again."),
    "execution_cancelled": (409, "execution_cancelled", "Medical answering was cancelled. No incomplete conversation turn was saved."),
    "execution_finalizing": (409, "execution_finalizing", "This Medical execution is finishing or has finished. Its stream reports whether it completed, was cancelled, or failed."),
    "quota_reservation_conflict": (409, "quota_reservation_conflict", "This Medical request can no longer reserve local model capacity."),
    "tool_budget_exceeded": (429, "tool_budget_exceeded", "The Medical workflow reached its configured tool limit."),
    "tool_timeout": (504, "tool_timeout", "A Medical workflow operation exceeded its time limit."),
    "tool_cancelled": (409, "tool_cancelled", "A Medical workflow operation was cancelled."),
    "tool_execution_failed": (502, "tool_execution_failed", "A Medical workflow operation could not complete safely."),
    "tool_not_allowed": (403, "tool_not_allowed", "The requested Medical workflow operation is unavailable."),
    "context_too_large": (413, "context_too_large", "The question and document evidence exceed the configured context limit."),
    "invalid_provider_response": (502, "invalid_provider_response", "The local model returned an invalid or incomplete answer."),
    "inference_failed": (500, "inference_failed", "The Medical answer could not be completed safely."),
    "medical_persistence_failed": (500, "medical_persistence_failed", "The completed Medical answer could not be saved safely."),
}


def _medical_runtime_failure(code: str) -> RagError:
    status, safe_code, message = _MEDICAL_RUNTIME_FAILURES.get(
        code, (500, "internal_error", "The Medical answer could not be completed safely."),
    )
    return RagError(safe_code, message, status)


def _prescription_service(request: Request) -> PrescriptionProcessingService:
    service = request.app.state.medical_prescription_processing
    if service is None:
        raise HTTPException(404, "Medical prescription review is not enabled in this development runtime.")
    return service


def _attach_medicine_references(prescription: dict[str, Any]) -> None:
    for medication in prescription.get("medications", []):
        field = medication.get("current_candidate", {}).get("original_medicine_name", {})
        value = field.get("value") if field.get("state") == "present" else None
        identity = value if isinstance(value, str) else ""
        reference = APPROVED_REFERENCE_CATALOG.lookup("medicine", identity)
        medication["verified_reference"] = reference.model_dump(mode="json") if reference else None
        medication["reference_status"] = "available" if reference else "unavailable_no_approved_reference_content"


@router.get("/status")
async def status(request: Request) -> dict[str, Any]:
    indexing = request.app.state.medical_indexing
    enabled = bool(request.app.state.settings.medical_ingestion_enabled)
    database_available = bool(request.app.state.rag_available)
    embedding_available = bool(indexing is not None and indexing.indexer.ready)
    error_code = request.app.state.rag_error_code
    if not enabled:
        readiness = "feature_disabled"
    elif not request.app.state.settings.rag_enabled or request.app.state.settings.database_url is None or error_code == "database_not_configured":
        readiness = "vector_database_unavailable"
    elif not embedding_available and isinstance(error_code, str) and error_code.startswith("embedding_"):
        readiness = "embedding_model_unavailable"
    elif not database_available:
        readiness = "vector_database_unavailable"
    elif not embedding_available:
        readiness = "embedding_model_unavailable"
    else:
        readiness = "ready"
    return {"enabled": enabled, "prescriptions_enabled": enabled,
            "chat_available": bool(request.app.state.medical_chat_available and readiness == "ready"),
            "readiness": readiness,
            "mode": "synthetic_development_only"}


@router.get("/prescriptions/records")
async def prescription_records(request: Request) -> dict[str, Any]:
    _enabled(request)
    return {"records": _repository(request).records(request.state.user_id)}


@router.post("/records", status_code=201)
async def create_medical_record(request: Request) -> dict[str, Any]:
    _enabled(request)
    return {"record": _repository(request).create_record(request.state.user_id)}


@router.post("/prescriptions/upload", status_code=202)
async def upload_prescription(request: Request, record_id: str = Form(min_length=1, max_length=128),
                              file: UploadFile = File(...)) -> dict[str, Any]:
    _enabled(request)
    try:
        return {"document": await _prescription_service(request).upload(request, record_id, file)}
    except DocumentError as error:
        raise HTTPException(error.status_code, error.message) from error


@router.get("/prescriptions/documents/{document_id}")
async def prescription_document_status(request: Request, document_id: str) -> dict[str, Any]:
    _enabled(request)
    owner = request.state.user_id
    row = _repository(request).document(owner, document_id)
    if row is None:
        raise HTTPException(404, "Prescription source not found.")
    prescription = _repository(request).prescription_for_document(owner, document_id)
    response = {"document": PrescriptionProcessingService.public_document(row),
                "prescription_id": prescription["prescription_id"] if prescription else None}
    return response


@router.post("/prescriptions/documents/{document_id}/cancel", status_code=202)
async def cancel_prescription_upload(request: Request, document_id: str) -> dict[str, str]:
    service = _prescription_service(request)
    owner = request.state.user_id
    row = _repository(request).document(owner, document_id)
    if row is None:
        raise HTTPException(404, "Prescription source not found.")
    if row["processing_status"] not in {"queued", "processing"} or not service.cancel(owner, document_id):
        raise HTTPException(409, "Prescription processing is not active.")
    return {"status": "cancellation_requested"}


@router.get("/prescriptions")
async def list_prescriptions(request: Request, record_id: str = Query(min_length=1, max_length=128),
                            limit: int = Query(default=50, ge=1, le=100),
                            offset: int = Query(default=0, ge=0, le=100_000)) -> dict[str, Any]:
    _enabled(request)
    owner = request.state.user_id
    if not _repository(request).record_exists(owner, record_id):
        raise HTTPException(404, "Medical record not found.")
    items = _repository(request).list_prescriptions(owner, record_id, limit, offset)
    for item in items:
        item.pop("owner_id", None)
        _attach_medicine_references(item)
    return {"prescriptions": items, "total": _repository(request).count_prescriptions(owner, record_id),
            "limit": limit, "offset": offset}


@router.get("/prescriptions/{prescription_id}")
async def get_prescription(request: Request, prescription_id: str,
                           record_id: str = Query(min_length=1, max_length=128)) -> dict[str, Any]:
    _enabled(request)
    item = _repository(request).get_prescription(request.state.user_id, record_id, prescription_id)
    if item is None:
        raise HTTPException(404, "Prescription not found.")
    item.pop("owner_id", None)
    _attach_medicine_references(item)
    return {"prescription": item}


@router.get("/prescriptions/{prescription_id}/revisions")
async def prescription_revisions(request: Request, prescription_id: str,
                                 record_id: str = Query(min_length=1, max_length=128)) -> dict[str, Any]:
    _enabled(request)
    item = _repository(request).get_prescription(request.state.user_id, record_id, prescription_id)
    if item is None:
        raise HTTPException(404, "Prescription not found.")
    return {"revisions": item["revisions"],
            "header_fields": {key: {"revisions": value["revisions"]}
                              for key, value in item["header_fields"].items()},
            "medications": [{"medication_candidate_id": medicine["medication_candidate_id"],
                             "revisions": medicine["revisions"]} for medicine in item["medications"]]}


@router.put("/prescriptions/{prescription_id}/header/{field_key}")
async def correct_prescription_header(request: Request, prescription_id: str, field_key: Literal["prescriber", "written_date"],
                                      record_id: str = Query(min_length=1, max_length=128),
                                      body: PrescriptionHeaderCorrection = ...) -> dict[str, Any]:
    _enabled(request)
    try:
        item = _repository(request).correct_prescription_header(
            request.state.user_id,record_id,prescription_id,field_key,body)
    except ValueError as error:
        raise HTTPException(422,str(error)) from error
    if item is None:
        raise HTTPException(404,"Prescription header was not found in this record.")
    item.pop("owner_id",None)
    return {"prescription": item}


@router.post("/prescriptions/{prescription_id}/header/{field_key}/confirm")
async def confirm_prescription_header(request: Request, prescription_id: str,
                                      field_key: Literal["prescriber", "written_date"],
                                      record_id: str = Query(min_length=1, max_length=128),
                                      body: PrescriptionHeaderConfirmation = ...) -> dict[str, Any]:
    _enabled(request)
    try:
        item = _repository(request).confirm_prescription_header(
            request.state.user_id,record_id,prescription_id,field_key)
    except ValueError as error:
        raise HTTPException(422,str(error)) from error
    if item is None:
        raise HTTPException(404,"Prescription header was not found in this record.")
    item.pop("owner_id",None)
    return {"prescription": item}


@router.post("/prescriptions/{prescription_id}/medications/{medication_id}/confirm")
async def confirm_prescription_medication(request: Request, prescription_id: str, medication_id: str,
                                          record_id: str = Query(min_length=1, max_length=128),
                                          body: PrescriptionMedicationConfirmation = ...) -> dict[str, Any]:
    _enabled(request)
    try:
        item = _repository(request).confirm_prescribed_medication(request.state.user_id, record_id,
            prescription_id, medication_id, body.reviewed_fields)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    if item is None:
        raise HTTPException(404, "Prescription medication was not found in this record.")
    item.pop("owner_id", None)
    return {"prescription": item}


@router.put("/prescriptions/{prescription_id}/medications/{medication_id}")
async def correct_prescription_medication(request: Request, prescription_id: str, medication_id: str,
                                          record_id: str = Query(min_length=1, max_length=128),
                                          body: PrescriptionMedicationCorrection = ...) -> dict[str, Any]:
    _enabled(request)
    try:
        item = _repository(request).correct_prescribed_medication(request.state.user_id, record_id,
            prescription_id, medication_id, body.field_name, body.value, body.reason)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    if item is None:
        raise HTTPException(404, "Prescription medication was not found in this record.")
    item.pop("owner_id", None)
    return {"prescription": item}


@router.delete("/prescriptions/{prescription_id}")
async def delete_prescription(request: Request, prescription_id: str,
                              record_id: str = Query(min_length=1, max_length=128)):
    _prescription_service(request)
    owner = request.state.user_id
    repository = _repository(request)
    item = repository.get_prescription(owner, record_id, prescription_id)
    source_id = (str(item["source_document_id"]) if item else
                 repository.prescription_source_for_deletion(owner, record_id, prescription_id))
    if source_id is None:
        raise HTTPException(404, "Prescription not found.")
    return await _delete_medical_source(request, owner, record_id, source_id)


async def _delete_medical_source(request: Request, owner: str, record_id: str, document_id: str):
    service = request.app.state.medical_deletion_service
    if service is None:
        raise HTTPException(503, "Safe Medical deletion is unavailable in this runtime.")
    from .deletion import DeletionDisposition
    outcome = await service.delete_document(owner, record_id, document_id)
    if outcome.disposition is DeletionDisposition.COMPLETED:
        return Response(status_code=204)
    if outcome.disposition is DeletionDisposition.UNKNOWN:
        raise HTTPException(404, "Medical document not found.")
    if outcome.disposition is DeletionDisposition.ACCEPTANCE_FAILED:
        raise HTTPException(503, "Medical deletion intent could not be saved. No deletion was performed.")
    status = 409 if outcome.disposition is DeletionDisposition.BLOCKED else 202
    return JSONResponse(status_code=status, content={
        "status": "pending", "error_code": outcome.error_code or "finalization_pending",
    })


@router.post("/documents/upload", status_code=202)
async def upload_document(request: Request, file: UploadFile = File(...)) -> dict[str, Any]:
    try:
        return {"document": await _enabled(request).upload(file, request)}
    except DocumentError as error:
        raise HTTPException(error.status_code, error.message) from error


@router.post("/documents/upload-to-record", status_code=202)
async def upload_document_to_record(request: Request, record_id: str = Form(min_length=1, max_length=128),
                                    file: UploadFile = File(...)) -> dict[str, Any]:
    try:
        return {"document": await _enabled(request).upload(file, request, record_id=record_id)}
    except DocumentError as error:
        raise HTTPException(error.status_code, error.message) from error


@router.post("/documents/archive-upload", status_code=201)
async def upload_medical_reference_document(
    request: Request,
    record_id: str = Form(min_length=1, max_length=128),
    category: Literal["visit_note", "discharge_summary", "other"] = Form(),
    file: UploadFile = File(...),
) -> dict[str, Any]:
    service = _enabled(request)
    try:
        return {"document": await service.upload_reference_document(file, request, record_id=record_id, category=category)}
    except DocumentError as error:
        raise HTTPException(error.status_code, error.message) from error
    except ValueError as error:
        raise HTTPException(404, "Medical record is not available to this owner.") from error


@router.get("/laboratory/records")
async def laboratory_records(request: Request) -> dict[str, Any]:
    _enabled(request)
    records = _repository(request).records(request.state.user_id)
    return {"records": records}


@router.get("/laboratory/records/{record_id}/summary")
async def laboratory_summary(request: Request, record_id: str,
                             category: Literal["laboratory", "imaging", "pathology", "visit_note", "discharge_summary", "other", "all"] = "laboratory") -> dict[str, Any]:
    _enabled(request)
    if not any(row["record_id"] == record_id for row in _repository(request).records(request.state.user_id)):
        raise HTTPException(404, "Medical record not found.")
    return {"summary": LaboratoryService(_repository(request)).summary(request.state.user_id, record_id, None if category == "all" else category)}


@router.get("/records/{record_id}/understanding")
async def patient_understanding(request: Request, record_id: str) -> dict[str, Any]:
    """Build a fresh deterministic patient summary from the authenticated owner's record."""
    _enabled(request)
    result = PatientUnderstandingService(_repository(request)).build(request.state.user_id, record_id)
    if result is None:
        raise HTTPException(404, "Medical record not found.")
    return {"understanding": result}


@router.get("/references/laboratory/{test_name}")
async def laboratory_reference(test_name: str, request: Request) -> dict[str, Any]:
    _enabled(request)
    item = APPROVED_REFERENCE_CATALOG.lookup("laboratory_explanation", test_name)
    return {"reference": item.model_dump(mode="json") if item else None,
            "status": "available" if item else "unavailable_no_approved_reference_content"}


@router.get("/references/medicine")
async def medicine_reference(request: Request, identity: str = Query(min_length=1, max_length=240)) -> dict[str, Any]:
    _enabled(request)
    item = APPROVED_REFERENCE_CATALOG.lookup("medicine", identity)
    return {"reference": item.model_dump(mode="json") if item else None,
            "status": "available" if item else "unavailable_no_approved_reference_content"}


@router.get("/laboratory/observations")
async def laboratory_observations(
    request: Request,
    record_id: str = Query(min_length=1, max_length=128),
    report_id: str | None = Query(default=None, min_length=1, max_length=128),
    category: Literal["laboratory", "imaging", "pathology", "visit_note", "discharge_summary", "other", "all"] = "laboratory",
    confirmation_state: Literal["unconfirmed", "confirmed", "corrected"] | None = None,
    range_status: Literal["within_supplied_range", "below_supplied_range", "above_supplied_range", "not_assessable", "requires_confirmation", "incompatible_measurement"] | None = None,
    search: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=100_000),
) -> dict[str, Any]:
    _enabled(request)
    if not any(row["record_id"] == record_id for row in _repository(request).records(request.state.user_id)):
        raise HTTPException(404, "Medical record not found.")
    result = LaboratoryService(_repository(request)).page(
        request.state.user_id, record_id=record_id, report_id=report_id, confirmation_state=confirmation_state,
        search=search.strip() or None if search else None, range_status=range_status, limit=limit, offset=offset, category=None if category == "all" else category,
    )
    for observation in result["observations"]:
        reference = APPROVED_REFERENCE_CATALOG.lookup("laboratory_explanation", observation["current_analyte_name"])
        observation["general_explanation"] = reference.english_text if reference else None
        observation["general_explanation_telugu"] = reference.telugu_text if reference else None
        observation["reference_explanation_status"] = "available" if reference else "unavailable_no_approved_reference_content"
        observation["reference_provenance"] = reference.model_dump(mode="json") if reference else None
    return result


@router.get("/laboratory/observations/{observation_id}")
async def laboratory_observation(request: Request, observation_id: str) -> dict[str, Any]:
    _enabled(request)
    item = LaboratoryService(_repository(request)).detail(request.state.user_id, observation_id)
    if item is None:
        raise HTTPException(404, "Laboratory observation not found.")
    return {"observation": item}


@router.put("/records/{record_id}/observations/{observation_id}/context/{context_key}")
async def update_observation_context(
    request: Request, record_id: str, observation_id: str, context_key: str, body: ContextUpdate,
) -> dict[str, Any]:
    _enabled(request)
    if body.context_key != context_key:
        raise HTTPException(422, "Context field does not match the request path.")
    try:
        item = _repository(request).save_observation_context(
            request.state.user_id, record_id, observation_id, body,
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    if item is None:
        raise HTTPException(404, "Medical observation was not found in this record.")
    item.pop("owner_id", None)
    return {"context": item}


@router.post("/records/{record_id}/observations/{observation_id}/context/{context_key}/confirm")
async def confirm_observation_context(
    request: Request, record_id: str, observation_id: str, context_key: str,
) -> dict[str, Any]:
    _enabled(request)
    repository = _repository(request)
    observation = repository.observation(request.state.user_id, observation_id)
    if observation is None:
        raise HTTPException(404, "Medical observation was not found in this record.")
    context = repository.observation_context(request.state.user_id, observation_id)
    if not any(item["context_key"] == context_key for item in context or []):
        raise HTTPException(404, "Measurement context was not found.")
    report = repository.report(request.state.user_id, observation["report_id"])
    if report is None or report["record_id"] != record_id:
        raise HTTPException(404, "Medical observation was not found in this record.")
    try:
        item = repository.confirm_observation_context(request.state.user_id, observation_id, context_key)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    if item is None:
        raise HTTPException(404, "Measurement context was not found.")
    item.pop("owner_id", None)
    return {"context": item}


@router.get("/history/records/{record_id}/timeline")
async def medical_timeline(request: Request, record_id: str) -> dict[str, Any]:
    _enabled(request)
    try:
        result = MedicalHistoryService(_repository(request)).timeline(request.state.user_id, record_id)
    except HistoryRequestError as error:
        raise HTTPException(error.status_code, error.detail) from error
    return {"timeline": result.model_dump(mode="json")}


@router.get("/history/records/{record_id}/trends")
async def medical_trends(
    request: Request,
    record_id: str,
    analyte_name: str | None = Query(default=None, min_length=1, max_length=240),
) -> dict[str, Any]:
    _enabled(request)
    try:
        result = MedicalHistoryService(_repository(request)).trends(request.state.user_id, record_id, analyte_name)
    except HistoryRequestError as error:
        raise HTTPException(error.status_code, error.detail) from error
    return {"trends": result.model_dump(mode="json")}


@router.get("/history/records/{record_id}/compare")
async def compare_medical_reports(
    request: Request,
    record_id: str,
    report_id_a: str = Query(min_length=1, max_length=128),
    report_id_b: str = Query(min_length=1, max_length=128),
) -> dict[str, Any]:
    _enabled(request)
    try:
        result = MedicalHistoryService(_repository(request)).compare(
            request.state.user_id, record_id, report_id_a, report_id_b,
        )
    except HistoryRequestError as error:
        raise HTTPException(error.status_code, error.detail) from error
    return {"comparison": result.model_dump(mode="json")}


@router.get("/documents")
async def list_documents(request: Request) -> dict[str, Any]:
    _enabled(request)
    rows = _repository(request).list_documents(request.state.user_id)
    return {"documents": [MedicalProcessingService.public_document(row) for row in rows]}


@router.get("/documents/workspace")
async def list_workspace_documents(request: Request, record_id: str | None = Query(default=None, min_length=1, max_length=128)) -> dict[str, Any]:
    _enabled(request)
    owner = request.state.user_id
    rows = _repository(request).list_workspace_documents(owner, record_id=record_id)
    indexing = request.app.state.medical_indexing
    try:
        vector_states = await indexing.persisted_states(owner, rows) if indexing is not None else {}
    except psycopg.Error as error:
        logger.warning("Medical workspace projection unavailable exception_type=%s", type(error).__name__)
        vector_states = {
            medical_rag_id(owner, str(row["record_id"]), str(row["document_id"])): {
                "status": "unavailable", "ready": False, "progress": None,
                "chunk_count": 0, "embedding_count": 0, "error_code": "vector_database_unavailable",
            }
            for row in rows
        }
    storage = request.app.state.medical_processing.storage
    for row in rows:
        try:
            original_exists = storage.path_for_key(str(row["storage_key"])).is_file()
        except DocumentError:
            original_exists = False
        row["saved"] = original_exists
        row["extracted"] = row["processing_status"] == "ready" and int(row.get("extracted_char_count") or 0) > 0
        row["classification_needed"] = row.get("deletion_state") is None and row["classification"] == "needs_review"
        row["needs_review"] = row.get("deletion_state") is None and not row["classification_needed"] and (
            row.get("report_confirmation_state") == "unconfirmed" or int(row.get("observations_awaiting_review") or 0) > 0
            or row.get("prescription_confirmation_state") == "unconfirmed" or int(row.get("medication_candidates_awaiting_review") or 0) > 0
        )
        rag_id = medical_rag_id(owner, str(row["record_id"]), str(row["document_id"]))
        vector = vector_states.get(rag_id)
        row.update(_workspace_index_fields(vector, row))
        row["available_to_ask_ai"] = bool(row.get("deletion_state") is None and original_exists and row["extracted"] and row["indexed"])
        for internal in ("storage_key", "sha256", "index_source_checksum", "extracted_char_count"):
            row.pop(internal, None)
    return {"documents": rows}


@router.post("/documents/{document_id}/index", status_code=202)
async def index_medical_document(request: Request, document_id: str) -> dict[str, Any]:
    _enabled(request)
    service = request.app.state.medical_indexing
    if service is None:
        raise HTTPException(503, "Local document search is unavailable in this runtime.")
    owner = request.state.user_id
    source = _repository(request).document(owner, document_id)
    if source is None:
        raise HTTPException(404, "Medical document not found.")
    return await service.prepare_and_enqueue(owner, source["record_id"], document_id)


@router.get("/chat/conversations")
async def list_medical_conversations(request: Request, record_id: str = Query(min_length=1, max_length=128)) -> dict[str, Any]:
    _enabled(request)
    owner = request.state.user_id
    if not _repository(request).record_exists(owner, record_id):
        raise HTTPException(404, "Medical document collection not found.")
    return {"conversations": _repository(request).chat_conversations(owner, record_id)}


@router.get("/chat/conversations/{conversation_id}")
async def medical_chat_history(request: Request, conversation_id: str,
                               record_id: str = Query(min_length=1, max_length=128)) -> dict[str, Any]:
    _enabled(request)
    history = _repository(request).chat_history(request.state.user_id, record_id, conversation_id)
    if history is None:
        raise HTTPException(404, "Medical conversation not found.")
    return {"conversation_id": conversation_id, "record_id": record_id, "messages": history}


def _prepare_medical_chat(request: Request, body: MedicalQuestion):
    _enabled(request)
    owner = request.state.user_id
    repository = _repository(request)
    records = repository.records(owner)
    with_documents = [item for item in records if int(item.get("document_count", 0)) > 0]
    if body.record_id:
        if not repository.record_exists(owner, body.record_id):
            raise RagError("medical_collection_not_found", "The selected Medical collection is unavailable.", 404)
        record_id = body.record_id
    elif len(with_documents) == 1:
        record_id = str(with_documents[0]["record_id"])
    elif len(with_documents) > 1:
        raise RagError("collection_selection_required", "Choose one Medical collection. Separate collections are never combined automatically.", 409)
    else:
        raise RagError("empty_collection", "Upload and index a Medical document before asking a question.", 409)
    sources = repository.ready_documents_for_record(owner, record_id)
    if not sources:
        raise RagError("empty_collection", "Upload and index a Medical document in this collection before asking.", 409)
    indexing = request.app.state.medical_indexing
    error_code = request.app.state.rag_error_code
    if isinstance(error_code, str) and error_code.startswith("embedding_"):
        raise RagError("embedding_model_unavailable", "The local Nomic embedding model is unavailable.", 503)
    if not request.app.state.rag_available:
        raise RagError("vector_database_unavailable", "Local vector search is unavailable. Check the isolated PostgreSQL service.", 503)
    if indexing is None:
        raise RagError("vector_database_unavailable", "Local vector search is unavailable. Check the isolated PostgreSQL service.", 503)
    if not indexing.indexer.ready or indexing.indexer.model_version_id is None:
        raise RagError("vector_database_unavailable", "Local vector search is unavailable. Check the isolated PostgreSQL service.", 503)
    if any(item["processing_status"] != "ready" or item["index_status"] != "ready" for item in sources):
        raise RagError("indexing_not_ready", "Wait until every document in this collection is ready for questions, or retry its indexing from Documents.", 409)
    if len(sources) > 20:
        raise RagError("document_scope_too_large", "This collection has more than 20 documents. Narrow the collection before asking.", 413)
    document_ids = [str(item["document_id"]) for item in sources]
    conversation_id = body.conversation_id or __import__("uuid").uuid4().hex
    context_epoch = repository.current_medical_chat_context_epoch(owner, record_id)
    if context_epoch is None:
        raise RagError("medical_collection_not_found", "The selected Medical collection is unavailable.", 404)
    history_rows = repository.chat_history_for_epoch(owner, record_id, conversation_id,
        expected_epoch=context_epoch, limit=20) if body.conversation_id else []
    if history_rows is None:
        raise RagError("medical_conversation_not_found", "The Medical conversation is unavailable in this collection.", 404)
    history = [ChatMessage(role=item["role"], content=item["content"]) for item in history_rows[-20:]]
    runtime = request.app.state.execution_runtime
    try:
        # Medical turns use their owner/record-scoped repository transaction below;
        # the shared conversation-branch store is reserved for General/Document.
        context, _ = runtime.create_context(request, assistant_domain="medical", workflow_id="medical.chat",
            authorized_source_scope=tuple(document_ids),
            max_model_calls=1, max_tool_calls=0, max_retrieval_operations=1)
    except HTTPException as error:
        if error.status_code == 401:
            raise RagError("authentication_required", "Sign in to continue.", 401) from error
        if error.status_code == 404:
            raise RagError("workflow_unavailable", "The Medical answer workflow is unavailable.", 404) from error
        if error.status_code == 409:
            raise _medical_runtime_failure("execution_conflict") from error
        raise RagError("invalid_request", "The Medical request could not be started.", 422) from error
    workflow_body = RagChatRequest(question=body.question, history=history, document_ids=document_ids,
                                   strategy="hybrid", top_k=5, stream=False, mode="standard")
    return runtime, context, MedicalChatPayload(record_id=record_id, request=workflow_body,
        indexing=indexing, context_epoch=context_epoch), repository, owner, conversation_id


def _persist_medical_answer(repository: MedicalRepository, owner: str, record_id: str,
                            conversation_id: str, question: str, result: dict[str, Any],
                            context_epoch: int, source_ids: tuple[str, ...]) -> None:
    answer = result.get("answer")
    if not isinstance(answer, dict):
        raise RagError("medical_persistence_failed", "The completed Medical answer could not be saved safely.", 500)
    try:
        repository.append_chat_turn_for_epoch(owner, record_id, conversation_id, question,
            str(answer.get("answer", "")), answer.get("citations", []), context_epoch, source_ids)
    except Exception as error:
        raise RagError("medical_persistence_failed", "The completed Medical answer could not be saved safely.", 500) from error
    result["conversation_id"] = conversation_id
    result["record_id"] = record_id


async def _medical_execution_events(runtime: Any, context: Any, payload: MedicalChatPayload,
                                    repository: MedicalRepository, owner: str, conversation_id: str,
                                    record_id: str, question: str, operation_registry=None):
    def persist(result: dict[str, Any]) -> None:
        _persist_medical_answer(repository, owner, record_id, conversation_id, question, result,
            payload.context_epoch, tuple(payload.request.document_ids))

    leases: list[tuple[str, object]] = []
    if operation_registry is not None:
        for document_id in payload.request.document_ids:
            token = await operation_registry.begin(owner, record_id, document_id,
                lambda: runtime.cancel_execution(owner, context.request_id, expected_domain="medical"))
            if token is None:
                for active_id, active_token in reversed(leases):
                    await operation_registry.finish(owner, record_id, active_id, active_token)
                raise RagError("medical_scope_unavailable", "A selected Medical source is pending deletion.", 409)
            leases.append((document_id, token))
    execution = runtime.stream(context, "medical.chat", payload, completion_callback=persist)
    try:
        async for event in execution:
            yield event
    finally:
        await execution.aclose()
        for active_id, active_token in reversed(leases):
            await operation_registry.finish(owner, record_id, active_id, active_token)


@router.post("/chat")
async def medical_chat(request: Request, body: MedicalQuestion) -> dict[str, Any]:
    runtime, context, payload, repository, owner, conversation_id = _prepare_medical_chat(request, body)
    record_id = payload.record_id
    result: dict[str, Any] | None = None
    failure: RagError | None = None
    async for event in _medical_execution_events(runtime, context, payload, repository, owner,
                                                 conversation_id, record_id, body.question,
                                                 request.app.state.medical_operation_registry):
        if event.type == "execution.completed":
            result = event.data.result
        elif event.type == "execution.failed":
            code = event.data.code if isinstance(event.data.code, str) else ""
            failure = _medical_runtime_failure(code)
        elif event.type == "execution.cancelled":
            failure = RagError("execution_cancelled", "Medical document answering was cancelled.", 409)
    if failure is not None:
        raise failure
    if not isinstance(result, dict) or not isinstance(result.get("answer"), dict):
        raise RagError("workflow_incomplete", "The Medical answer could not be completed safely.", 500)
    return {"conversation_id": conversation_id, "record_id": record_id, **result["answer"]}


@router.post("/chat/stream")
async def medical_chat_stream(request: Request, body: MedicalQuestion):
    runtime, context, payload, repository, owner, conversation_id = _prepare_medical_chat(request, body)
    record_id = payload.record_id

    async def events():
        try:
            async for event in _medical_execution_events(runtime, context, payload, repository, owner,
                                                         conversation_id, record_id, body.question,
                                                         request.app.state.medical_operation_registry):
                name, data = encode_legacy_sse(event)
                if event.type == "execution.started":
                    data["conversation_id"] = conversation_id
                    data["record_id"] = record_id
                if event.type == "execution.completed":
                    data["conversation_id"] = conversation_id
                    data["record_id"] = record_id
                yield format_sse(name, data)
        except asyncio.CancelledError:
            raise
        except Exception:
            yield format_sse("error", {"code": "inference_failed", "message": "The Medical answer could not be completed safely.", "request_id": context.request_id})
        finally:
            runtime.forget_execution(owner, context.request_id)

    return CancellableStreamingResponse(events(), context.cancellation, media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no", "X-Request-ID": context.request_id})


@router.post("/executions/{request_id}/cancel")
async def cancel_medical_execution(request: Request, request_id: str) -> JSONResponse:
    _enabled(request)
    runtime = request.app.state.execution_runtime
    result = await runtime.cancel_execution(request.state.user_id, request_id, expected_domain="medical")
    if result == "accepted":
        return JSONResponse(status_code=202, content={"status": "cancellation_requested"})
    if result in {"finalizing", "finished"}:
        raise RagError("execution_finalizing", "This Medical execution is finishing or has finished. Its stream reports whether it completed, was cancelled, or failed.", 409)
    raise HTTPException(404, "Medical execution is unavailable.")


@router.get("/documents/{document_id}")
async def get_document(request: Request, document_id: str) -> dict[str, Any]:
    _enabled(request)
    row = _repository(request).document(request.state.user_id, document_id)
    if row is None:
        raise HTTPException(404, "Medical document not found.")
    return {"document": MedicalProcessingService.public_document(row)}


@router.get("/documents/{document_id}/download")
async def download_medical_document(request: Request, document_id: str) -> FileResponse:
    _enabled(request)
    owner = request.state.user_id
    repo = _repository(request)
    record = repo.document(owner, document_id)
    key = repo.storage_key(owner, document_id)
    if record is None or key is None:
        raise HTTPException(404, "Medical document not found.")
    storage = request.app.state.medical_processing.storage
    path = storage.path_for_key(key)
    if not path.is_file():
        raise HTTPException(404, "The original source file is no longer available in this collection.")
    media_type = {
        "pdf": "application/pdf",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "txt": "text/plain; charset=utf-8",
    }.get(str(record["file_type"]))
    if media_type is None:
        raise HTTPException(415, "This medical document type cannot be opened.")
    return FileResponse(path, media_type=media_type, filename=record["original_filename"],
                        content_disposition_type="inline",
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})


@router.post("/documents/{document_id}/cancel", status_code=202)
async def cancel_document(request: Request, document_id: str) -> dict[str, str]:
    service = _enabled(request)
    repo = _repository(request)
    row = repo.document(request.state.user_id, document_id)
    if row is None:
        raise HTTPException(404, "Medical document not found.")
    if row["processing_status"] not in {"queued", "processing"}:
        raise HTTPException(409, "Medical document processing is not active.")
    if not service.cancel(request.state.user_id, document_id):
        raise HTTPException(409, "Medical document processing could not be cancelled.")
    return {"status": "cancellation_requested"}


@router.delete("/documents/{document_id}")
async def delete_document(request: Request, document_id: str):
    _enabled(request)
    owner = request.state.user_id
    source = _repository(request).active_document(owner, document_id)
    target = _repository(request).pending_document_deletion(owner, document_id)
    if source is None and target is None:
        raise HTTPException(404, "Medical document not found.")
    record_id = str((source or target)["record_id"])
    return await _delete_medical_source(request, owner, record_id, document_id)


@router.get("/reports")
async def list_reports(request: Request) -> dict[str, Any]:
    _enabled(request)
    reports = _repository(request).list_reports(request.state.user_id)
    for item in reports:
        item.pop("owner_id", None)
        item.pop("record_id", None)
    return {"reports": reports}


@router.get("/reports/{report_id}")
async def get_report(request: Request, report_id: str) -> dict[str, Any]:
    _enabled(request)
    report = _repository(request).report(request.state.user_id, report_id)
    if report is None:
        raise HTTPException(404, "Medical report not found.")
    report.pop("owner_id", None)
    for observation in report["observations"]:
        observation.pop("owner_id", None)
        observation.pop("confirmed_by_owner_id", None)
        for evidence in observation["evidence"]:
            evidence.pop("owner_id", None)
        for context in observation.get("measurement_context", []):
            context.pop("owner_id", None)
    for evidence in report["evidence"]:
        evidence.pop("owner_id", None)
    return report


@router.post("/observations/{observation_id}/confirm")
async def confirm_observation(request: Request, observation_id: str) -> dict[str, Any]:
    _enabled(request)
    row = _repository(request).confirm_observation(request.state.user_id, observation_id)
    if row is None:
        raise HTTPException(404, "Medical observation not found.")
    row.pop("owner_id", None)
    row.pop("confirmed_by_owner_id", None)
    return row


@router.post("/observations/{observation_id}/correct")
async def correct_observation(request: Request, observation_id: str, body: ObservationCorrection) -> dict[str, Any]:
    _enabled(request)
    repo, owner = _repository(request), request.state.user_id
    current = repo.observation(owner, observation_id)
    if current is None:
        raise HTTPException(404, "Medical observation not found.")
    if current["result_kind"] == "numeric":
        if body.numeric_value is None or body.qualitative_term is not None:
            raise HTTPException(422, "A numeric correction must include only its decimal value.")
        try:
            number = Decimal(body.numeric_value)
            if not number.is_finite():
                raise ValueError
        except Exception as exc:
            raise HTTPException(422, "The corrected decimal value is invalid.") from exc
    elif body.numeric_value is not None or not body.qualitative_term:
        raise HTTPException(422, "A qualitative correction must include only its reported term.")
    if (body.unit_state == "present") != bool(body.unit_text and body.unit_text.strip()):
        raise HTTPException(422, "The corrected unit state and text do not match.")
    unit = UnitValue(state=body.unit_state, original_text=body.unit_text)
    if current["result_kind"] == "numeric":
        result = NumericMeasurement(state="present", value=number, original_display_text=body.measurement_text, unit=unit)
    else:
        result = QualitativeMeasurement(state="present", reported_term=body.qualitative_term, original_display_text=body.measurement_text)
    interval = ReferenceInterval(state=current["reference_state"], lower=Decimal(current["reference_lower"]) if current["reference_lower"] is not None else None,
        upper=Decimal(current["reference_upper"]) if current["reference_upper"] is not None else None,
        lower_inclusive=bool(current["lower_inclusive"]), upper_inclusive=bool(current["upper_inclusive"]),
        unit=UnitValue(state=current["reference_unit_state"], original_text=current["reference_unit_text"]),
        original_text=current["original_reference_range_text"])
    flag = ReportedFlag(original_label=current["reported_flag_label"], meaning=current["reported_flag_meaning"]) if current["reported_flag_label"] else None
    full_report = repo.report(owner, current["report_id"])
    evidence_rows = next((item["evidence"] for item in full_report["observations"] if item["observation_id"] == observation_id), []) if full_report else []
    evidence = tuple(SourceEvidence(source_document_id=item["source_document_id"], page_number=item["page_number"],
        section_heading=item["section_heading"], table_heading=item["table_heading"], original_extracted_text=item["original_extracted_text"],
        original_measurement_text=item["original_measurement_text"], original_unit_text=item["original_unit_text"],
        original_reference_range_text=item["original_reference_range_text"], original_report_date_text=item["original_report_date_text"],
        extraction_method=item["extraction_method"], validation_state=item["validation_state"]) for item in evidence_rows)
    validated = assess_observation(LaboratoryObservation(observation_id=observation_id, report_id=current["report_id"], owner_id=owner,
        analyte_name=body.analyte_name, result=result, reference_interval=interval, reported_flag=flag,
        extraction_confidence={"state": "unknown"}, confirmation=UserConfirmation(state="confirmed", confirmed_by_owner_id=owner,
            confirmed_at=datetime.now(UTC)), evidence=evidence))
    values = {
        "analyte_name": body.analyte_name, "result_state": "present",
        "measurement_text": body.measurement_text, "numeric_value": body.numeric_value,
        "qualitative_term": body.qualitative_term, "unit_state": body.unit_state, "unit_text": body.unit_text,
        "comparison_outcome": validated.outcome, "comparison_reason_codes": validated.reason_codes,
        "correction_reason": body.reason,
    }
    row = repo.correct_observation(owner, observation_id, values)
    if row is None:
        raise HTTPException(404, "Medical observation not found.")
    row.pop("owner_id", None)
    row.pop("confirmed_by_owner_id", None)
    return row


@router.get("/observations/{observation_id}/revisions")
async def observation_revisions(request: Request, observation_id: str) -> dict[str, Any]:
    _enabled(request)
    repo, owner = _repository(request), request.state.user_id
    if repo.observation(owner, observation_id) is None:
        raise HTTPException(404, "Medical observation not found.")
    return {"revisions": repo.revisions(owner, observation_id)}
