"""Deterministic, owner-scoped laboratory organization and supplied-range analysis."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from .repository import MedicalRepository
from .schemas import (
    LaboratoryObservation, NumericMeasurement, QualitativeMeasurement, ReferenceInterval,
    ReportedFlag, SourceEvidence, UnitValue, UserConfirmation,
)
from .validation import assess_observation

RangeStatus = Literal[
    "within_supplied_range", "below_supplied_range", "above_supplied_range",
    "not_assessable", "requires_confirmation", "incompatible_measurement",
]
MAX_LABORATORY_SCAN_ROWS = 10_000


class LaboratoryObservationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    observation_id: str
    record_id: str
    report_id: str
    report_title: str | None
    report_date: str | None
    report_date_state: str
    report_category: str
    source_document_id: str
    original_filename: str
    analyte_name: str
    current_analyte_name: str
    result_kind: Literal["numeric", "qualitative"]
    original_measurement_text: str
    original_numeric_value: str | None
    original_qualitative_term: str | None
    original_unit_state: str
    original_unit_text: str | None
    current_measurement_text: str
    current_numeric_value: str | None
    current_qualitative_term: str | None
    current_unit_state: str
    current_unit_text: str | None
    result_state: str
    current_result_state: str
    reference_state: str
    reference_lower: str | None
    reference_upper: str | None
    lower_inclusive: bool
    upper_inclusive: bool
    original_reference_range_text: str | None
    reference_unit_state: str
    reference_unit_text: str | None
    reported_flag_label: str | None
    reported_flag_meaning: str | None
    comparison_outcome: RangeStatus
    comparison_reason_codes: list[str]
    evidence_validation_state: str
    confirmation_state: Literal["unconfirmed", "confirmed", "corrected"]
    correction_reason: str | None
    correction_display_text: str | None
    evidence: list[dict[str, Any]]
    eligible_for_range_summary: bool


class LaboratorySummary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    record_id: str
    category: str | None
    complete: bool
    total_observations: int
    confirmed_observations: int
    corrected_observations: int
    observations_awaiting_review: int
    eligible_confirmed_observations: int
    within_supplied_range: int
    below_supplied_range: int
    above_supplied_range: int
    cannot_be_assessed: int
    qualitative_observations: int
    conflicting_report_flags: int
    counts_note: str


def _decimal(value: object) -> Decimal | None:
    if value is None:
        return None
    try:
        number = Decimal(str(value))
        return number if number.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _unit(state: str, text: str | None) -> UnitValue:
    allowed = {"present", "unknown", "missing", "ambiguous", "unsupported"}
    normalized = state if state in allowed else "unsupported"
    return UnitValue(state=normalized, original_text=text if normalized == "present" else None)


def _result(row: dict[str, Any]) -> LaboratoryObservation:
    confirmation_state = row["confirmation_state"]
    confirmed_at = row.get("confirmed_at")
    confirmation = UserConfirmation(
        state=confirmation_state,
        confirmed_by_owner_id=row.get("confirmed_by_owner_id") if confirmation_state != "unconfirmed" else None,
        confirmed_at=confirmed_at if confirmation_state != "unconfirmed" else None,
        correction_reason=row.get("correction_reason") if confirmation_state == "corrected" else None,
        corrected_display_text=row.get("correction_display_text") if confirmation_state == "corrected" else None,
    )
    if row["result_kind"] == "numeric":
        state = row["current_result_state"]
        numeric_value = _decimal(row.get("current_numeric_value"))
        if state == "present" and numeric_value is None:
            state = "unsupported"
        result = NumericMeasurement(
            state=state, value=numeric_value if state == "present" else None,
            original_display_text=row["current_measurement_text"],
            unit=_unit(row["current_unit_state"], row.get("current_unit_text")),
        )
    else:
        state = row["current_result_state"]
        if state == "invalid":
            state = "unsupported"
        term = row.get("current_qualitative_term")
        if state != "present":
            term = None
        result = QualitativeMeasurement(
            state=state, reported_term=term, original_display_text=row["current_measurement_text"],
        )
    reference_state = row["reference_state"]
    lower = _decimal(row.get("reference_lower")) if reference_state == "present" else None
    upper = _decimal(row.get("reference_upper")) if reference_state == "present" else None
    if reference_state == "present" and (lower is None and upper is None or lower is not None and upper is not None and lower > upper):
        reference_state, lower, upper = "unsupported", None, None
    interval = ReferenceInterval(
        state=reference_state,
        lower=lower, upper=upper,
        lower_inclusive=bool(row["lower_inclusive"]), upper_inclusive=bool(row["upper_inclusive"]),
        unit=_unit(row["reference_unit_state"], row.get("reference_unit_text")),
        original_text=row.get("original_reference_range_text"),
    )
    flag = ReportedFlag(original_label=row["reported_flag_label"], meaning=row["reported_flag_meaning"]) if row.get("reported_flag_label") else None
    evidence = tuple(SourceEvidence(
        source_document_id=item["source_document_id"], page_number=item.get("page_number"),
        section_heading=item.get("section_heading"), table_heading=item.get("table_heading"),
        original_extracted_text=item["original_extracted_text"],
        original_measurement_text=item.get("original_measurement_text"), original_unit_text=item.get("original_unit_text"),
        original_reference_range_text=item.get("original_reference_range_text"),
        original_report_date_text=item.get("original_report_date_text"),
        extraction_method=item["extraction_method"], validation_state=item["validation_state"],
    ) for item in row["evidence"])
    if not evidence:
        # A persisted observation without linked source evidence cannot enter the laboratory workspace.
        evidence = (SourceEvidence(source_document_id=row["source_document_id"], original_extracted_text="Source evidence unavailable.",
                                   extraction_method="unknown", validation_state="needs_review"),)
    return LaboratoryObservation(
        observation_id=row["observation_id"], report_id=row["report_id"], owner_id="server-derived",
        analyte_name=row["current_analyte_name"], result=result, reference_interval=interval,
        reported_flag=flag, extraction_confidence={"state": "unknown"}, confirmation=confirmation, evidence=evidence,
    )


def present_observation(row: dict[str, Any]) -> dict[str, Any]:
    observation = _result(row)
    assessment = assess_observation(observation)
    eligible = (
        row["confirmation_state"] == "confirmed"
        and row["evidence_validation_state"] == "validated"
        and bool(row["evidence"])
        and all(item["validation_state"] == "validated" for item in row["evidence"])
        and row["result_kind"] == "numeric"
        and row["current_result_state"] == "present"
        and row["current_unit_state"] == "present"
        and row["reference_state"] == "present"
        and row["reference_unit_state"] == "present"
        and not assessment.requires_confirmation
    )
    result = {key: row.get(key) for key in LaboratoryObservationResult.model_fields}
    result["evidence"] = [{key: evidence.get(key) for key in (
        "evidence_id", "source_document_id", "page_number", "section_heading", "table_heading",
        "original_extracted_text", "original_measurement_text", "original_unit_text",
        "original_reference_range_text", "original_report_date_text", "extraction_method", "validation_state",
    )} for evidence in row["evidence"]]
    result.update({
        "lower_inclusive": bool(row["lower_inclusive"]), "upper_inclusive": bool(row["upper_inclusive"]),
        "comparison_outcome": assessment.outcome, "comparison_reason_codes": list(assessment.reason_codes),
        "eligible_for_range_summary": eligible,
    })
    return LaboratoryObservationResult.model_validate(result).model_dump()


class LaboratoryService:
    def __init__(self, repository: MedicalRepository) -> None:
        self.repository = repository

    def page(self, owner_id: str, *, record_id: str, report_id: str | None, confirmation_state: str | None,
             search: str | None, range_status: str | None, limit: int, offset: int, category: str | None = "laboratory") -> dict[str, Any]:
        selected: list[dict[str, Any]] = []
        scan_offset = 0
        batch_size = 100
        total = 0
        scan_limited = False
        while scan_offset < MAX_LABORATORY_SCAN_ROWS:
            rows = self.repository.laboratory_observations(owner_id, record_id=record_id, report_id=report_id,
                confirmation_state=confirmation_state, category=category, search=search,
                limit=min(batch_size, MAX_LABORATORY_SCAN_ROWS - scan_offset), offset=scan_offset)
            for row in rows:
                item = present_observation(row)
                if range_status and item["comparison_outcome"] != range_status:
                    continue
                if offset <= total < offset + limit:
                    selected.append(item)
                total += 1
            scan_offset += len(rows)
            if len(rows) < batch_size:
                break
        else:
            scan_limited = True
        return {"observations": selected, "total": total, "limit": limit, "offset": offset, "scan_limited": scan_limited,
                "record_id": record_id, "category": category, "ordering": "report_date_desc_nulls_last_report_id_asc_observation_id_asc"}

    def detail(self, owner_id: str, observation_id: str) -> dict[str, Any] | None:
        row = self.repository.laboratory_observation(owner_id, observation_id)
        return present_observation(row) if row else None

    def summary(self, owner_id: str, record_id: str, category: str | None = "laboratory") -> dict[str, Any]:
        page = self.page(owner_id, record_id=record_id, report_id=None, confirmation_state=None,
                         search=None, range_status=None, limit=MAX_LABORATORY_SCAN_ROWS, offset=0, category=category)
        items = page["observations"]
        counts = {status: 0 for status in ("within_supplied_range", "below_supplied_range", "above_supplied_range")}
        confirmed = corrected = awaiting = eligible = cannot = qualitative = flag_conflicts = 0
        for item in items:
            state = item["confirmation_state"]
            confirmed += state == "confirmed"
            corrected += state == "corrected"
            qualitative += item["result_kind"] == "qualitative"
            awaiting += state == "unconfirmed" or item["evidence_validation_state"] != "validated" or item["comparison_outcome"] == "requires_confirmation"
            flag_conflicts += "report_flag_conflicts_with_supplied_range" in item["comparison_reason_codes"]
            if item["eligible_for_range_summary"]:
                eligible += 1
                outcome = item["comparison_outcome"]
                if outcome in counts:
                    counts[outcome] += 1
            elif state == "confirmed" and item["result_kind"] == "numeric":
                cannot += 1
        return LaboratorySummary(
            record_id=record_id, category=category, complete=not page["scan_limited"], total_observations=len(items), confirmed_observations=confirmed,
            corrected_observations=corrected, observations_awaiting_review=awaiting,
            eligible_confirmed_observations=eligible, within_supplied_range=counts["within_supplied_range"],
            below_supplied_range=counts["below_supplied_range"], above_supplied_range=counts["above_supplied_range"],
            cannot_be_assessed=cannot, qualitative_observations=qualitative, conflicting_report_flags=flag_conflicts,
            counts_note="Within/below/above counts include only owner-confirmed numeric observations with validated evidence, exact matching units, and an assessable report-supplied interval. Corrected and unconfirmed values are excluded. Qualitative, corrected, flagged-conflict, and review counts may overlap other categories.",
        ).model_dump()
