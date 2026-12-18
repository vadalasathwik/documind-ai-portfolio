"""Typed, persistence-neutral contracts for synthetic medical-domain work."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class MedicalModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


ReportCategory = Literal[
    "laboratory", "imaging", "pathology", "visit_note", "discharge_summary", "other"
]
ExtractionMethod = Literal["text_layer", "table_parser", "ocr", "user_entered", "unknown"]
ValidationState = Literal["validated", "needs_review", "invalid", "unsupported"]
ConfirmationState = Literal["unconfirmed", "confirmed", "corrected"]
FieldState = Literal["present", "unknown", "missing", "ambiguous", "unsupported"]
MeasurementState = Literal["present", "unknown", "missing", "ambiguous", "invalid", "unsupported"]
RangeState = Literal["present", "unknown", "missing", "ambiguous", "unsupported"]
QualitativeState = Literal["present", "unknown", "missing", "ambiguous", "unsupported"]
RangeOutcome = Literal[
    "within_supplied_range",
    "below_supplied_range",
    "above_supplied_range",
    "not_assessable",
    "requires_confirmation",
    "incompatible_measurement",
]


class ReportDate(MedicalModel):
    state: FieldState
    value: date | None = None
    original_text: str | None = Field(default=None, max_length=240)

    @model_validator(mode="after")
    def require_date_for_present_state(self) -> "ReportDate":
        if (self.state == "present") != (self.value is not None):
            raise ValueError("A report date value is required only when its state is present")
        return self


class SourceEvidence(MedicalModel):
    source_document_id: str = Field(min_length=1, max_length=128)
    page_number: int | None = Field(default=None, ge=1)
    section_heading: str | None = Field(default=None, max_length=300)
    table_heading: str | None = Field(default=None, max_length=300)
    original_extracted_text: str = Field(min_length=1, max_length=12_000)
    original_measurement_text: str | None = Field(default=None, max_length=240)
    original_unit_text: str | None = Field(default=None, max_length=120)
    original_reference_range_text: str | None = Field(default=None, max_length=300)
    original_report_date_text: str | None = Field(default=None, max_length=240)
    extraction_method: ExtractionMethod
    validation_state: ValidationState


class UnitValue(MedicalModel):
    state: FieldState
    original_text: str | None = Field(default=None, max_length=120)

    @model_validator(mode="after")
    def require_text_for_present_state(self) -> "UnitValue":
        if self.state == "present" and not (self.original_text and self.original_text.strip()):
            raise ValueError("A present unit must retain its original text")
        if self.state != "present" and self.original_text is not None:
            raise ValueError("Unresolved units must not be represented as present values")
        return self


class NumericMeasurement(MedicalModel):
    kind: Literal["numeric"] = "numeric"
    state: MeasurementState
    value: Decimal | None = None
    original_display_text: str = Field(min_length=1, max_length=240)
    unit: UnitValue

    @field_validator("value")
    @classmethod
    def require_finite_decimal(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and not value.is_finite():
            raise ValueError("Numeric measurements must be finite decimals")
        return value

    @model_validator(mode="after")
    def match_value_to_state(self) -> "NumericMeasurement":
        if (self.state == "present") != (self.value is not None):
            raise ValueError("A numeric value is required only when its state is present")
        return self


class QualitativeMeasurement(MedicalModel):
    kind: Literal["qualitative"] = "qualitative"
    state: QualitativeState
    reported_term: str | None = Field(default=None, max_length=240)
    original_display_text: str = Field(min_length=1, max_length=240)

    @model_validator(mode="after")
    def retain_reported_term(self) -> "QualitativeMeasurement":
        if self.state == "present" and not (self.reported_term and self.reported_term.strip()):
            raise ValueError("Present qualitative results must retain the report term")
        if self.state != "present" and self.reported_term is not None:
            raise ValueError("Unresolved qualitative results cannot claim a reported term")
        return self


ObservationResult = Annotated[
    NumericMeasurement | QualitativeMeasurement,
    Field(discriminator="kind"),
]


class ReferenceInterval(MedicalModel):
    state: RangeState
    lower: Decimal | None = None
    upper: Decimal | None = None
    lower_inclusive: bool = True
    upper_inclusive: bool = True
    unit: UnitValue
    original_text: str | None = Field(default=None, max_length=300)

    @field_validator("lower", "upper")
    @classmethod
    def require_finite_bound(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and not value.is_finite():
            raise ValueError("Reference bounds must be finite decimals")
        return value

    @model_validator(mode="after")
    def validate_bounds(self) -> "ReferenceInterval":
        if self.state == "present":
            if self.lower is None and self.upper is None:
                raise ValueError("A present interval requires at least one bound")
            if not (self.original_text and self.original_text.strip()):
                raise ValueError("A present interval must retain the report's original range text")
            if self.lower is not None and self.upper is not None and self.lower > self.upper:
                raise ValueError("The lower reference bound cannot exceed the upper bound")
        elif self.lower is not None or self.upper is not None:
            raise ValueError("Unresolved intervals cannot contain interpreted numeric bounds")
        return self


class ReportedFlag(MedicalModel):
    original_label: str = Field(min_length=1, max_length=120)
    meaning: Literal["normal", "abnormal", "low", "high", "critical", "positive", "negative", "other"]


class ExtractionConfidence(MedicalModel):
    state: Literal["scored", "unknown"]
    score: Decimal | None = None

    @field_validator("score")
    @classmethod
    def validate_score(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and (not value.is_finite() or value < 0 or value > 1):
            raise ValueError("Extraction confidence must be a finite value from zero to one")
        return value

    @model_validator(mode="after")
    def score_matches_state(self) -> "ExtractionConfidence":
        if (self.state == "scored") != (self.score is not None):
            raise ValueError("A confidence score is required only when its state is scored")
        return self


class UserConfirmation(MedicalModel):
    state: ConfirmationState = "unconfirmed"
    confirmed_by_owner_id: str | None = Field(default=None, max_length=128)
    confirmed_at: datetime | None = None
    correction_reason: str | None = Field(default=None, max_length=1000)
    corrected_display_text: str | None = Field(default=None, max_length=240)

    @model_validator(mode="after")
    def validate_confirmation(self) -> "UserConfirmation":
        if self.state == "unconfirmed" and any((self.confirmed_by_owner_id, self.confirmed_at, self.correction_reason, self.corrected_display_text)):
            raise ValueError("Unconfirmed values cannot contain confirmation or correction data")
        if self.state in {"confirmed", "corrected"} and (not self.confirmed_by_owner_id or self.confirmed_at is None):
            raise ValueError("Confirmed values require an owner and timestamp")
        if self.state == "corrected" and not self.correction_reason:
            raise ValueError("Corrections require an explanation; original evidence remains immutable")
        if self.state == "corrected" and not self.corrected_display_text:
            raise ValueError("Corrections require the user-confirmed replacement display value")
        if self.state != "corrected" and (self.correction_reason is not None or self.corrected_display_text is not None):
            raise ValueError("Correction details are valid only for corrected values")
        return self


class RecordProvenance(MedicalModel):
    source_document_id: str = Field(min_length=1, max_length=128)
    extraction_method: ExtractionMethod
    extracted_at: datetime | None = None
    extractor_version: str | None = Field(default=None, max_length=120)
    evidence: tuple[SourceEvidence, ...] = Field(min_length=1)


class MedicalRevision(MedicalModel):
    revision_id: str = Field(min_length=1, max_length=128)
    owner_id: str = Field(min_length=1, max_length=128)
    report_id: str = Field(min_length=1, max_length=128)
    revision_number: int = Field(ge=1)
    created_at: datetime
    actor: Literal["extraction", "user_confirmation"]
    confirmation: UserConfirmation
    provenance: RecordProvenance


class MedicalRecord(MedicalModel):
    record_id: str = Field(min_length=1, max_length=128)
    owner_id: str = Field(min_length=1, max_length=128)
    subject_attribution: Literal["unknown", "owner_confirmed", "other_person_confirmed"] = "unknown"
    subject_profile_ref: str | None = Field(default=None, max_length=128, description="Reserved opaque reference; profile sharing is not implemented.")
    subject_confirmation: UserConfirmation = Field(default_factory=UserConfirmation)
    created_at: datetime
    confirmation: UserConfirmation = Field(default_factory=UserConfirmation)

    @model_validator(mode="after")
    def do_not_assume_report_subject(self) -> "MedicalRecord":
        if self.subject_attribution == "unknown":
            if self.subject_profile_ref is not None or self.subject_confirmation.state != "unconfirmed":
                raise ValueError("Unknown report subjects cannot carry an inferred profile or confirmation")
        elif self.subject_confirmation.state != "confirmed" or self.subject_confirmation.confirmed_by_owner_id != self.owner_id:
            raise ValueError("Subject attribution requires explicit confirmation by the record owner")
        if self.subject_attribution == "owner_confirmed" and self.subject_profile_ref is not None:
            raise ValueError("Owner attribution does not use a separate patient profile reference")
        return self


class MedicalReport(MedicalModel):
    report_id: str = Field(min_length=1, max_length=128)
    record_id: str = Field(min_length=1, max_length=128)
    owner_id: str = Field(min_length=1, max_length=128)
    source_document_id: str = Field(min_length=1, max_length=128)
    category: ReportCategory
    report_date: ReportDate
    title: str | None = Field(default=None, max_length=300)
    extraction_confidence: ExtractionConfidence
    confirmation: UserConfirmation = Field(default_factory=UserConfirmation)
    provenance: RecordProvenance
    evidence: tuple[SourceEvidence, ...] = ()
    revision: int = Field(default=1, ge=1)


class LaboratoryObservation(MedicalModel):
    observation_id: str = Field(min_length=1, max_length=128)
    report_id: str = Field(min_length=1, max_length=128)
    owner_id: str = Field(min_length=1, max_length=128)
    analyte_name: str = Field(min_length=1, max_length=240)
    result: ObservationResult
    reference_interval: ReferenceInterval
    reported_flag: ReportedFlag | None = None
    extraction_confidence: ExtractionConfidence
    confirmation: UserConfirmation = Field(default_factory=UserConfirmation)
    evidence: tuple[SourceEvidence, ...] = Field(min_length=1)


class ComparisonAssessment(MedicalModel):
    outcome: RangeOutcome
    requires_confirmation: bool
    reason_codes: tuple[str, ...] = ()
    computed_from_supplied_range_only: Literal[True] = True
    reported_flag: ReportedFlag | None = None
