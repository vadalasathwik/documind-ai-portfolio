"""Unregistered schemas and policy metadata for future Medical Assistant tools."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

from pydantic import Field, field_validator, model_validator

from .schemas import ComparisonAssessment, MedicalModel, MedicalReport, LaboratoryObservation


class MedicalToolInput(MedicalModel):
    selected_document_ids: tuple[str, ...] = Field(min_length=1, max_length=20)

    @field_validator("selected_document_ids")
    @classmethod
    def require_distinct_sources(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not all(item.strip() for item in value) or len(value) != len(set(value)):
            raise ValueError("Selected medical sources must be non-empty and distinct")
        return value


class ExtractMedicalReportInput(MedicalToolInput):
    source_document_id: str = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def source_must_be_selected(self) -> "ExtractMedicalReportInput":
        if self.source_document_id not in self.selected_document_ids:
            raise ValueError("The source document must be in the selected medical scope")
        return self


class GetLabResultsInput(MedicalToolInput):
    report_ids: tuple[str, ...] = Field(min_length=1, max_length=20)

    @field_validator("report_ids")
    @classmethod
    def require_distinct_report_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not all(item.strip() for item in value) or len(value) != len(set(value)):
            raise ValueError("Report identifiers must be non-empty and distinct")
        return value


class CheckReferenceRangeInput(MedicalToolInput):
    observation_id: str = Field(min_length=1, max_length=128)


class CompareLabResultsInput(MedicalToolInput):
    observation_ids: tuple[str, ...] = Field(min_length=2, max_length=20)

    @field_validator("observation_ids")
    @classmethod
    def require_distinct_observation_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not all(item.strip() for item in value) or len(value) != len(set(value)):
            raise ValueError("Observation identifiers must be non-empty and distinct")
        return value


class SearchMedicalDocumentsInput(MedicalToolInput):
    query: str = Field(min_length=1, max_length=1000)


class GenerateHealthTimelineInput(MedicalToolInput):
    start_date: date | None = None
    end_date: date | None = None

    @model_validator(mode="after")
    def validate_date_order(self) -> "GenerateHealthTimelineInput":
        if self.start_date is not None and self.end_date is not None and self.start_date > self.end_date:
            raise ValueError("Timeline start date cannot follow its end date")
        return self


class PrepareAppointmentSummaryInput(MedicalToolInput):
    report_ids: tuple[str, ...] = Field(min_length=1, max_length=20)
    user_questions: tuple[str, ...] = Field(default=(), max_length=20)


class MedicalReportExtractionOutput(MedicalModel):
    report: MedicalReport
    observations: tuple[LaboratoryObservation, ...] = ()
    requires_user_confirmation: Literal[True] = True


class MedicalObservationListOutput(MedicalModel):
    observations: tuple[LaboratoryObservation, ...]


class ReferenceRangeOutput(MedicalModel):
    assessment: ComparisonAssessment


class MedicalComparisonOutput(MedicalModel):
    assessments: tuple[ComparisonAssessment, ...]


class MedicalEvidenceOutput(MedicalModel):
    evidence_ids: tuple[str, ...]


class MedicalTimelineOutput(MedicalModel):
    report_ids: tuple[str, ...]
    observation_ids: tuple[str, ...]


class AppointmentPreparationOutput(MedicalModel):
    source_report_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    draft_questions: tuple[str, ...]
    clinician_review_required: Literal[True] = True


ToolExecutionKind = Literal["deterministic", "retrieval_based", "model_assisted"]


@dataclass(frozen=True, slots=True)
class MedicalToolContract:
    tool_id: str
    input_schema: type[MedicalToolInput]
    output_schema: type[MedicalModel]
    execution_kind: ToolExecutionKind
    enabled: bool = False


MEDICAL_TOOL_CONTRACTS = (
    MedicalToolContract("extract_medical_report", ExtractMedicalReportInput, MedicalReportExtractionOutput, "model_assisted"),
    MedicalToolContract("get_lab_results", GetLabResultsInput, MedicalObservationListOutput, "deterministic"),
    MedicalToolContract("check_reference_range", CheckReferenceRangeInput, ReferenceRangeOutput, "deterministic"),
    MedicalToolContract("compare_lab_results", CompareLabResultsInput, MedicalComparisonOutput, "deterministic"),
    MedicalToolContract("search_medical_documents", SearchMedicalDocumentsInput, MedicalEvidenceOutput, "retrieval_based"),
    MedicalToolContract("generate_health_timeline", GenerateHealthTimelineInput, MedicalTimelineOutput, "deterministic"),
    MedicalToolContract("prepare_appointment_summary", PrepareAppointmentSummaryInput, AppointmentPreparationOutput, "model_assisted"),
)
