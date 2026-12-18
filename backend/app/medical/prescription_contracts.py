"""Persistence-neutral prescription and medication-management contracts.

Candidate extraction remains untrusted. These models do not enable ingestion,
prescribing, scheduling, adherence advice, or medication persistence.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Generic, Literal, TypeVar

from pydantic import Field, field_validator, model_validator

from .schemas import MedicalModel, UserConfirmation

CandidateState = Literal[
    "present", "missing", "unknown", "ambiguous", "illegible", "not_applicable", "unsupported"
]
T = TypeVar("T")


class PrescriptionEvidence(MedicalModel):
    source_document_id: str = Field(min_length=1, max_length=128)
    page_number: int | None = Field(default=None, ge=1)
    section_heading: str | None = Field(default=None, max_length=300)
    exact_source_text: str = Field(min_length=1, max_length=12_000)
    extraction_method: Literal["text_layer", "deterministic", "qwen_structured", "user_entered", "unknown"]
    validation_state: Literal["validated", "needs_review", "invalid", "unsupported"]
    confidence_state: Literal["scored", "unknown"] = "unknown"
    confidence: Decimal | None = None

    @field_validator("confidence")
    @classmethod
    def confidence_is_finite_and_bounded(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and (not value.is_finite() or value < 0 or value > 1):
            raise ValueError("Evidence confidence must be finite and between zero and one")
        return value

    @model_validator(mode="after")
    def confidence_matches_state(self) -> "PrescriptionEvidence":
        if (self.confidence_state == "scored") != (self.confidence is not None):
            raise ValueError("A confidence value is required only for a scored candidate")
        return self


class PrescriptionField(MedicalModel, Generic[T]):
    state: CandidateState
    value: T | None = None
    original_text: str | None = Field(default=None, max_length=2_000)
    evidence: tuple[PrescriptionEvidence, ...] = ()
    value_origin: Literal["source_document", "user_entered", "unknown"] = "source_document"

    @model_validator(mode="after")
    def validate_candidate(self) -> "PrescriptionField[T]":
        if (self.state == "present") != (self.value is not None):
            raise ValueError("A value is required only for a present candidate")
        if self.state == "present" and self.value_origin == "source_document" and not self.evidence:
            raise ValueError("Present prescription fields require source evidence")
        if self.state != "present" and self.value_origin == "user_entered":
            raise ValueError("Only present corrected fields can be user-entered")
        return self


class MedicationQuantity(MedicalModel):
    amount: Decimal
    unit_text: str = Field(min_length=1, max_length=120)

    @field_validator("amount")
    @classmethod
    def finite_positive_amount(cls, value: Decimal) -> Decimal:
        if not value.is_finite() or value <= 0:
            raise ValueError("Medication quantities must be finite and positive")
        return value


class PrescriptionCorrection(MedicalModel):
    field_name: str = Field(min_length=1, max_length=120)
    previous_value: str | None = Field(default=None, max_length=2_000)
    corrected_value: str = Field(min_length=1, max_length=2_000)
    reason: str = Field(min_length=1, max_length=1_000)
    actor_owner_id: str = Field(min_length=1, max_length=128)
    corrected_at: datetime
    evidence: tuple[PrescriptionEvidence, ...] = ()


class PrescriptionHeaderCorrection(MedicalModel):
    """Owner-reviewed header correction; evidence ownership is checked in the repository."""

    value: str = Field(min_length=1, max_length=2_000)
    reason: str = Field(min_length=1, max_length=1_000)
    source_evidence_id: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("value", "reason")
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("A non-empty value is required")
        return cleaned


class PrescriptionHeaderReview(MedicalModel):
    field_key: Literal["prescriber", "written_date"]
    original_state: CandidateState
    original_value: str | None
    original_source_text: str | None
    original_evidence_id: str | None
    current_state: CandidateState
    current_value: str | None
    current_source_text: str | None
    current_evidence_id: str | None
    value_origin: Literal["source_document", "user_entered"]
    confirmation_state: Literal["unconfirmed", "confirmed", "corrected"]
    confirmed_by_owner_id: str | None
    confirmed_at: datetime | None

    @model_validator(mode="after")
    def states_match_values(self) -> "PrescriptionHeaderReview":
        if (self.original_state == "present") != (self.original_value is not None):
            raise ValueError("Original present header values must be retained")
        if (self.current_state == "present") != (self.current_value is not None):
            raise ValueError("Current present header values must be retained")
        if self.value_origin == "source_document" and self.current_state == "present" and not self.current_evidence_id:
            raise ValueError("Source-supported current header values require evidence")
        if self.confirmation_state == "unconfirmed":
            if self.confirmed_by_owner_id is not None or self.confirmed_at is not None:
                raise ValueError("Unconfirmed header values cannot contain confirmation metadata")
        elif not self.confirmed_by_owner_id or self.confirmed_at is None:
            raise ValueError("Reviewed header values require owner and timestamp")
        return self


class PrescriptionHeaderRevision(MedicalModel):
    revision_number: int = Field(ge=1)
    actor: Literal["extraction", "user_confirmation"]
    reason: str | None
    previous_snapshot_json: str | None
    new_snapshot_json: str
    source_evidence_id: str | None
    created_at: datetime


class PrescribedMedicationCandidate(MedicalModel):
    medication_candidate_id: str = Field(min_length=1, max_length=128)
    original_medicine_name: PrescriptionField[str]
    confirmed_display_name: str | None = Field(default=None, max_length=240)
    strength: PrescriptionField[MedicationQuantity]
    prescribed_dose: PrescriptionField[MedicationQuantity]
    dosage_form: PrescriptionField[str]
    route: PrescriptionField[str]
    frequency: PrescriptionField[str]
    duration: PrescriptionField[MedicationQuantity]
    explicit_start_date: PrescriptionField[date]
    explicit_end_date: PrescriptionField[date]
    doctor_instructions: PrescriptionField[str]
    confirmation: UserConfirmation = Field(default_factory=UserConfirmation)
    evidence: tuple[PrescriptionEvidence, ...] = Field(min_length=1)
    corrections: tuple[PrescriptionCorrection, ...] = ()

    @model_validator(mode="after")
    def validate_confirmed_name_and_date_order(self) -> "PrescribedMedicationCandidate":
        if self.confirmed_display_name and self.confirmation.state == "unconfirmed":
            raise ValueError("A normalized display name requires explicit owner confirmation")
        start = self.explicit_start_date.value
        end = self.explicit_end_date.value
        if start is not None and end is not None and end < start:
            raise ValueError("An explicit end date cannot precede an explicit start date")
        return self


class PrescriptionCandidate(MedicalModel):
    prescription_id: str = Field(min_length=1, max_length=128)
    owner_id: str = Field(min_length=1, max_length=128, description="Bound from authenticated server context")
    record_id: str = Field(min_length=1, max_length=128)
    source_document_id: str = Field(min_length=1, max_length=128)
    prescriber: PrescriptionField[str]
    written_date: PrescriptionField[date]
    original_instruction_text: str = Field(min_length=1, max_length=12_000)
    medicines: tuple[PrescribedMedicationCandidate, ...] = Field(min_length=1, max_length=100)
    confirmation: UserConfirmation = Field(default_factory=UserConfirmation)
    evidence: tuple[PrescriptionEvidence, ...] = Field(min_length=1)
    corrections: tuple[PrescriptionCorrection, ...] = ()

    @model_validator(mode="after")
    def validate_source_and_confirmation_ownership(self) -> "PrescriptionCandidate":
        if any(item.source_document_id != self.source_document_id for item in self.evidence):
            raise ValueError("Prescription evidence must belong to its selected source document")
        if self.confirmation.state != "unconfirmed" and self.confirmation.confirmed_by_owner_id != self.owner_id:
            raise ValueError("Prescription confirmation must be performed by its owner")
        for medicine in self.medicines:
            evidence = list(medicine.evidence)
            for field_name in (
                "original_medicine_name", "strength", "prescribed_dose", "dosage_form", "route",
                "frequency", "duration", "explicit_start_date", "explicit_end_date", "doctor_instructions",
            ):
                evidence.extend(getattr(medicine, field_name).evidence)
            if any(item.source_document_id != self.source_document_id for item in evidence):
                raise ValueError("Medication candidate evidence must belong to the prescription source")
            if medicine.confirmation.state != "unconfirmed" and medicine.confirmation.confirmed_by_owner_id != self.owner_id:
                raise ValueError("Medication confirmation must be performed by the prescription owner")
            if any(item.actor_owner_id != self.owner_id for item in medicine.corrections):
                raise ValueError("Medication correction actor must be the prescription owner")
        if any(item.actor_owner_id != self.owner_id for item in self.corrections):
            raise ValueError("Prescription correction actor must be its owner")
        return self


class UserRecordedMedication(MedicalModel):
    """A person's explicit list entry; it does not assert prescription or use."""

    medication_record_id: str = Field(min_length=1, max_length=128)
    owner_id: str = Field(min_length=1, max_length=128, description="Bound by authenticated service")
    record_id: str = Field(min_length=1, max_length=128)
    name_as_recorded: str = Field(min_length=1, max_length=240)
    source: Literal["user_recorded"] = "user_recorded"
    current_status: Literal["unknown", "explicitly_current", "explicitly_not_current"] = "unknown"
    recorded_at: datetime
    confirmation: UserConfirmation = Field(default_factory=UserConfirmation)

    @model_validator(mode="after")
    def confirmation_belongs_to_owner(self) -> "UserRecordedMedication":
        if self.confirmation.state != "unconfirmed" and self.confirmation.confirmed_by_owner_id != self.owner_id:
            raise ValueError("Medication list confirmation must be performed by its owner")
        return self


class ConfirmedMedicationInstructions(MedicalModel):
    owner_id: str = Field(min_length=1, max_length=128)
    record_id: str = Field(min_length=1, max_length=128)
    prescription_id: str = Field(min_length=1, max_length=128)
    medication_candidate_id: str = Field(min_length=1, max_length=128)
    original_instruction_text: str = Field(min_length=1, max_length=2_000)
    confirmation: UserConfirmation
    evidence: tuple[PrescriptionEvidence, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def require_confirmed_instructions(self) -> "ConfirmedMedicationInstructions":
        if self.confirmation.state not in {"confirmed", "corrected"}:
            raise ValueError("Instructions must be explicitly confirmed before this contract is used")
        if self.confirmation.confirmed_by_owner_id != self.owner_id:
            raise ValueError("Instructions must be confirmed by the record owner")
        return self


class MedicationSchedule(MedicalModel):
    owner_id: str = Field(min_length=1, max_length=128)
    record_id: str = Field(min_length=1, max_length=128)
    instruction_id: str = Field(min_length=1, max_length=128)
    source_instructions: ConfirmedMedicationInstructions
    schedule_text: str = Field(min_length=1, max_length=2_000)
    explicit_local_times: tuple[str, ...] | None = None
    explicit_time_evidence: tuple[PrescriptionEvidence, ...] = ()
    timezone_name: str | None = Field(default=None, max_length=100)
    start_date: date | None = None
    end_date: date | None = None
    confirmation: UserConfirmation

    @model_validator(mode="after")
    def require_confirmed_explicit_schedule(self) -> "MedicationSchedule":
        if self.confirmation.state not in {"confirmed", "corrected"}:
            raise ValueError("A schedule requires explicit owner confirmation")
        if self.confirmation.confirmed_by_owner_id != self.owner_id:
            raise ValueError("A schedule must be confirmed by its owner")
        if self.source_instructions.owner_id != self.owner_id or self.source_instructions.record_id != self.record_id:
            raise ValueError("Schedule instructions must belong to the same owner and record")
        if self.explicit_local_times and not self.timezone_name:
            raise ValueError("Explicit local times require an explicitly selected timezone")
        if self.explicit_local_times and not self.explicit_time_evidence:
            raise ValueError("Explicit local times require source evidence")
        source_ids = {item.source_document_id for item in self.source_instructions.evidence}
        if any(item.source_document_id not in source_ids for item in self.explicit_time_evidence):
            raise ValueError("Schedule time evidence must refer to the confirmed instruction source")
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("Schedule end date cannot precede start date")
        return self


class UserMedicationAdministration(MedicalModel):
    """A user-entered historical event, never an inference from a prescription."""

    owner_id: str = Field(min_length=1, max_length=128)
    record_id: str = Field(min_length=1, max_length=128)
    medication_record_id: str = Field(min_length=1, max_length=128)
    administered_at: datetime
    user_reported_text: str = Field(min_length=1, max_length=1_000)
    recorded_at: datetime
    confirmation: UserConfirmation


class ExplicitMedicationChange(MedicalModel):
    owner_id: str = Field(min_length=1, max_length=128)
    record_id: str = Field(min_length=1, max_length=128)
    medication_record_id: str = Field(min_length=1, max_length=128)
    changed_at: datetime
    change_as_recorded: str = Field(min_length=1, max_length=2_000)
    source: Literal["user_recorded", "confirmed_source_document"]
    evidence: tuple[PrescriptionEvidence, ...] = ()


__all__ = [
    "ConfirmedMedicationInstructions", "ExplicitMedicationChange", "MedicationSchedule",
    "MedicationQuantity", "PrescriptionCandidate", "PrescriptionCorrection",
    "PrescriptionEvidence", "PrescriptionField", "PrescribedMedicationCandidate", "UserMedicationAdministration",
    "UserRecordedMedication",
]
