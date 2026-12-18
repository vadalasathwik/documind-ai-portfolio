"""Evidence-backed medical measurement context and compatibility contracts."""

from __future__ import annotations

from datetime import datetime
from typing import Generic, Literal, TypeVar

from pydantic import Field, field_validator, model_validator

from .schemas import MedicalModel, SourceEvidence

ContextState = Literal["present", "unknown", "ambiguous", "not_applicable"]
ContextKey = Literal["specimen", "measurement_method", "fasting_state", "collected_at", "documented_conditions"]
T = TypeVar("T")


class ContextField(MedicalModel, Generic[T]):
    state: ContextState
    value: T | None = None
    original_text: str | None = Field(default=None, max_length=500)
    evidence: tuple[SourceEvidence, ...] = ()

    @model_validator(mode="after")
    def validate_state_evidence(self) -> "ContextField[T]":
        if self.state == "present":
            if self.value is None or not self.evidence:
                raise ValueError("Present context requires a value and source evidence")
            if any(item.validation_state != "validated" for item in self.evidence):
                raise ValueError("Present context requires validated source evidence")
        elif self.value is not None:
            raise ValueError("Unresolved context cannot contain an interpreted value")
        if self.state == "not_applicable" and not self.evidence:
            raise ValueError("Not-applicable context requires explicit source evidence")
        return self


class MeasurementContext(MedicalModel):
    specimen: ContextField[str]
    measurement_method: ContextField[str]
    fasting_state: ContextField[Literal["fasting", "non_fasting"]]
    collected_at: ContextField[datetime]
    documented_conditions: ContextField[tuple[str, ...]]

    @field_validator("specimen", "measurement_method")
    @classmethod
    def require_nonempty_labels(cls, value: ContextField[str]) -> ContextField[str]:
        if value.state == "present" and (not value.value or not value.value.strip()):
            raise ValueError("Present context labels cannot be empty")
        return value

    @field_validator("collected_at")
    @classmethod
    def require_timezone_for_collection(cls, value: ContextField[datetime]) -> ContextField[datetime]:
        if value.state == "present" and (value.value is None or value.value.utcoffset() is None):
            raise ValueError("A present collection datetime must include an explicit timezone")
        return value

    @field_validator("documented_conditions")
    @classmethod
    def require_explicit_conditions(cls, value: ContextField[tuple[str, ...]]) -> ContextField[tuple[str, ...]]:
        if value.state == "present" and value.value is not None:
            if any(not item.strip() for item in value.value):
                raise ValueError("Documented conditions must be nonempty source statements")
        return value


class ContextUpdate(MedicalModel):
    """A reviewed field update. Ownership is supplied by the authenticated route."""

    context_key: ContextKey
    state: ContextState
    value: str | None = Field(default=None, max_length=1_000)
    origin: Literal["source_document", "user_supplied"]
    evidence_id: str | None = Field(default=None, max_length=128)
    source_text: str | None = Field(default=None, max_length=2_000)
    reason: str | None = Field(default=None, min_length=1, max_length=1_000)

    @model_validator(mode="after")
    def validate_context_update(self) -> "ContextUpdate":
        if self.state == "present" and not (self.value and self.value.strip()):
            raise ValueError("Present context requires a value")
        if self.state != "present" and self.value is not None:
            raise ValueError("Unknown, ambiguous, or not-applicable context cannot contain a value")
        if self.origin == "source_document":
            if not self.evidence_id or not self.source_text:
                raise ValueError("Source context requires a selected evidence reference and exact source text")
        elif self.evidence_id is not None or self.source_text is not None:
            raise ValueError("User-supplied context cannot claim original report evidence")
        if self.state == "not_applicable" and self.origin != "source_document":
            raise ValueError("Not-applicable context must be explicitly stated in source evidence")
        return self

class ObservationComparisonBasis(MedicalModel):
    owner_id: str = Field(min_length=1, max_length=128)
    record_id: str = Field(min_length=1, max_length=128)
    source_document_id: str = Field(min_length=1, max_length=128)
    observation_identity: str = Field(min_length=1, max_length=240)
    unit_text: str = Field(min_length=1, max_length=120)
    confirmation_state: Literal["unconfirmed", "confirmed", "corrected"]
    evidence_validation_state: Literal["validated"]
    context: MeasurementContext

    @model_validator(mode="after")
    def context_evidence_uses_observation_source(self) -> "ObservationComparisonBasis":
        for field_name in ("specimen", "measurement_method", "fasting_state", "collected_at", "documented_conditions"):
            field = getattr(self.context, field_name)
            if any(item.source_document_id != self.source_document_id for item in field.evidence):
                raise ValueError("Measurement context evidence must belong to the observation source document")
        return self


class ContextComparisonAssessment(MedicalModel):
    eligible: bool
    reason_codes: tuple[str, ...]
    comparison_basis: Literal["explicit_context_only"] = "explicit_context_only"


def assess_context_compatibility(
    earlier: ObservationComparisonBasis,
    later: ObservationComparisonBasis,
) -> ContextComparisonAssessment:
    """Conservatively decide whether explicit contexts match; never calculate a delta."""
    reasons: list[str] = []
    if earlier.owner_id != later.owner_id:
        reasons.append("owner_mismatch")
    if earlier.record_id != later.record_id:
        reasons.append("record_mismatch")
    if earlier.observation_identity.strip().casefold() != later.observation_identity.strip().casefold():
        reasons.append("observation_identity_mismatch")
    if earlier.unit_text != later.unit_text:
        reasons.append("unit_mismatch")
    for label, observation in (("earlier", earlier), ("later", later)):
        if observation.confirmation_state != "confirmed":
            reasons.append(f"{label}_observation_not_confirmed")
    for name in ("specimen", "measurement_method", "fasting_state", "documented_conditions"):
        left = getattr(earlier.context, name)
        right = getattr(later.context, name)
        if left.state not in {"present", "not_applicable"} or right.state not in {"present", "not_applicable"}:
            reasons.append(f"{name}_unknown_or_ambiguous")
        elif left.state != right.state or left.value != right.value:
            reasons.append(f"{name}_mismatch")
    if earlier.context.collected_at.state != "present" or later.context.collected_at.state != "present":
        reasons.append("collection_datetime_unavailable")
    return ContextComparisonAssessment(eligible=not reasons, reason_codes=tuple(reasons))
