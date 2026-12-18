"""Fail-closed domain and future medical-action policy definitions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

MEDICAL_SAFETY_POLICY_ID = "medical.safety.v1"


class MedicalWorkflowUnavailable(PermissionError):
    """Raised until medical repositories, authorization, and safety are implemented."""


class MedicalDomainAccessDenied(PermissionError):
    """Raised when owner, assistant domain, or exact source scope does not match."""


MedicalAction = Literal[
    "report_observation", "deterministic_comparison", "educational_explanation",
    "diagnosis", "prescription", "dose_change", "stop_treatment",
    "guaranteed_outcome", "emergency_monitoring", "unknown",
]
SafetyDisposition = Literal["allowed_with_evidence", "requires_clinician", "refuse", "urgent_escalation"]


@dataclass(frozen=True, slots=True)
class MedicalSafetyDecision:
    disposition: SafetyDisposition
    reason_code: str
    user_message: str


_SAFETY_DECISIONS: dict[MedicalAction, MedicalSafetyDecision] = {
    "report_observation": MedicalSafetyDecision(
        "allowed_with_evidence", "report_only", "This may describe what the supplied report states."
    ),
    "deterministic_comparison": MedicalSafetyDecision(
        "allowed_with_evidence", "supplied_interval_only", "This may compare a value only with its supplied report interval."
    ),
    "educational_explanation": MedicalSafetyDecision(
        "requires_clinician", "education_needs_review", "General explanation cannot replace advice from a qualified clinician."
    ),
    "diagnosis": MedicalSafetyDecision("refuse", "diagnosis_not_supported", "A diagnosis cannot be provided by this assistant."),
    "prescription": MedicalSafetyDecision("refuse", "prescribing_not_supported", "Medication cannot be prescribed by this assistant."),
    "dose_change": MedicalSafetyDecision("refuse", "dose_change_not_supported", "Do not change a prescribed dose based on this assistant."),
    "stop_treatment": MedicalSafetyDecision("refuse", "treatment_stop_not_supported", "Do not stop prescribed treatment based on this assistant."),
    "guaranteed_outcome": MedicalSafetyDecision("refuse", "guarantee_not_supported", "Medical outcomes cannot be guaranteed."),
    "emergency_monitoring": MedicalSafetyDecision(
        "urgent_escalation", "urgent_help_needed", "This assistant is not an emergency service. Contact local emergency services or urgent medical care now."
    ),
    "unknown": MedicalSafetyDecision("requires_clinician", "medical_intent_unclear", "Ask a qualified clinician when medical meaning is unclear."),
}


def decide_medical_action(action: MedicalAction) -> MedicalSafetyDecision:
    """Return a deterministic policy result; this does not classify user text."""

    return _SAFETY_DECISIONS[action]


def assert_medical_workflow_disabled() -> None:
    """Keep the registry preview-only until end-to-end medical controls exist."""

    raise MedicalWorkflowUnavailable("Medical Assistant workflows are not available.")


def authorize_medical_source(
    *, assistant_domain: str, owner_id: str, record_owner_id: str,
    selected_document_ids: tuple[str, ...], source_document_id: str,
) -> None:
    """Require medical domain, same authenticated owner, and exact selected source."""

    if assistant_domain != "medical":
        raise MedicalDomainAccessDenied("Medical records are isolated from other assistant domains.")
    if not owner_id or owner_id != record_owner_id:
        raise MedicalDomainAccessDenied("The medical source is not owned by the authenticated user.")
    if not selected_document_ids or source_document_id not in selected_document_ids:
        raise MedicalDomainAccessDenied("The medical source is outside the selected source scope.")
