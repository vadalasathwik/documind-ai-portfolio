import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.agent_runtime.registry import default_agent_registry
from app.rag.agentic import ApprovedToolRegistry
from app.medical.policy import (
    MedicalDomainAccessDenied,
    MedicalWorkflowUnavailable,
    assert_medical_workflow_disabled,
    authorize_medical_source,
    decide_medical_action,
)
from app.medical.schemas import (
    ExtractionConfidence,
    LaboratoryObservation,
    MedicalRecord,
    MedicalReport,
    MedicalRevision,
    RecordProvenance,
    NumericMeasurement,
    ReferenceInterval,
    ReportDate,
    SourceEvidence,
    UnitValue,
    UserConfirmation,
)
from app.medical.tool_contracts import (
    ExtractMedicalReportInput,
    GenerateHealthTimelineInput,
    MEDICAL_TOOL_CONTRACTS,
)
from app.medical.validation import assess_observation


FIXTURE_PATH = Path(__file__).parent / "fixtures" / "medical_observations.json"


def _observation(**overrides: object) -> LaboratoryObservation:
    data: dict[str, object] = {
        "observation_id": "synthetic-observation",
        "report_id": "synthetic-report",
        "owner_id": "synthetic-owner",
        "analyte_name": "Fictional analyte",
        "result": {
            "kind": "numeric", "state": "present", "value": "5.0", "original_display_text": "5.0",
            "unit": {"state": "present", "original_text": "unit-x"},
        },
        "reference_interval": {
            "state": "present", "lower": "4", "upper": "6",
            "unit": {"state": "present", "original_text": "unit-x"}, "original_text": "4–6 unit-x",
        },
        "reported_flag": None,
        "extraction_confidence": {"state": "scored", "score": "0.8"},
        "confirmation": {"state": "unconfirmed"},
        "evidence": [{
            "source_document_id": "synthetic-doc", "page_number": 1,
            "original_extracted_text": "Fictional analyte: 5.0 unit-x (4–6 unit-x)",
            "extraction_method": "table_parser", "validation_state": "needs_review",
        }],
    }
    data.update(overrides)
    return LaboratoryObservation.model_validate(data)


def test_synthetic_fixture_comparison_results_are_deterministic() -> None:
    fixtures = json.loads(FIXTURE_PATH.read_text())
    assert "not clinical" in fixtures["notice"]
    for fixture in fixtures["fixtures"]:
        observation = _observation(
            observation_id=fixture["id"], analyte_name=fixture["analyte_name"],
            result=fixture["result"], reference_interval=fixture["reference_interval"],
            reported_flag=fixture["reported_flag"],
        )
        assert assess_observation(observation).outcome == fixture["expected_outcome"], fixture["id"]


def test_decimal_precision_one_sided_bounds_and_boundary_inclusivity() -> None:
    interval = ReferenceInterval(
        state="present", lower=Decimal("0.1"), upper=Decimal("0.3"), upper_inclusive=False,
        unit=UnitValue(state="present", original_text="unit-x"), original_text="0.1 to less than 0.3 unit-x",
    )
    assert _observation(
        result={"kind": "numeric", "state": "present", "value": "0.3", "original_display_text": "0.3", "unit": {"state": "present", "original_text": "unit-x"}},
        reference_interval=interval,
    ).result.value == Decimal("0.3")
    assert assess_observation(_observation(reference_interval=interval)).outcome == "above_supplied_range"
    assert assess_observation(_observation(reference_interval=ReferenceInterval(
        state="present", upper=Decimal("5"), unit=UnitValue(state="present", original_text="unit-x"),
        original_text="up to 5 unit-x",
    ))).outcome == "within_supplied_range"


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_measurements_are_rejected(value: str) -> None:
    with pytest.raises(ValidationError):
        NumericMeasurement(
            state="present", value=Decimal(value), original_display_text=value,
            unit=UnitValue(state="present", original_text="unit-x"),
        )


def test_reference_bounds_must_be_finite_and_ordered() -> None:
    unit = UnitValue(state="present", original_text="unit-x")
    with pytest.raises(ValidationError):
        ReferenceInterval(state="present", lower=Decimal("6"), upper=Decimal("4"), unit=unit)
    with pytest.raises(ValidationError):
        ReferenceInterval(state="present", lower=Decimal("NaN"), unit=unit)
    with pytest.raises(ValidationError):
        ReferenceInterval(state="present", unit=unit)


def test_missing_ambiguous_qualitative_and_incompatible_states_are_explicit() -> None:
    missing = _observation(reference_interval={"state": "missing", "unit": {"state": "missing"}})
    assert assess_observation(missing).outcome == "not_assessable"
    unknown = _observation(result={
        "kind": "numeric", "state": "unknown", "value": None, "original_display_text": "not known",
        "unit": {"state": "unknown"},
    })
    assert assess_observation(unknown).outcome == "requires_confirmation"
    ambiguous = _observation(result={
        "kind": "numeric", "state": "present", "value": "5", "original_display_text": "5",
        "unit": {"state": "ambiguous"},
    })
    assert assess_observation(ambiguous).outcome == "requires_confirmation"
    qualitative = _observation(result={
        "kind": "qualitative", "state": "present", "reported_term": "inconclusive",
        "original_display_text": "Inconclusive",
    })
    assert assess_observation(qualitative).outcome == "not_assessable"


def test_report_flag_conflict_is_preserved_and_requires_confirmation() -> None:
    assessment = assess_observation(_observation(reported_flag={"original_label": "H", "meaning": "high"}))
    assert assessment.outcome == "requires_confirmation"
    assert assessment.reported_flag is not None and assessment.reported_flag.original_label == "H"
    assert "report_flag_conflicts_with_supplied_range" in assessment.reason_codes


def test_comparison_of_extracted_values_remains_unconfirmed_until_user_confirms() -> None:
    assessment = assess_observation(_observation())
    assert assessment.outcome == "within_supplied_range"
    assert assessment.requires_confirmation is True
    assert "extracted_measurement_not_user_confirmed" in assessment.reason_codes
    confirmed = _observation(confirmation={
        "state": "confirmed", "confirmed_by_owner_id": "synthetic-owner",
        "confirmed_at": datetime(2026, 1, 2, tzinfo=UTC),
    })
    assert assess_observation(confirmed).requires_confirmation is False
    corrected = _observation(confirmation={
        "state": "corrected", "confirmed_by_owner_id": "synthetic-owner",
        "confirmed_at": datetime(2026, 1, 2, tzinfo=UTC), "correction_reason": "Synthetic correction",
        "corrected_display_text": "5.2",
    })
    result = assess_observation(corrected)
    assert result.outcome == "requires_confirmation"
    assert "corrected_measurement_requires_revalidation" in result.reason_codes


def test_source_evidence_original_text_is_required_and_preserved() -> None:
    evidence = SourceEvidence(
        source_document_id="synthetic-doc", page_number=2, table_heading="Fictional results",
        original_extracted_text="Observed: 5.00 unit-x", original_measurement_text="5.00",
        original_unit_text="unit-x", original_reference_range_text="4.00–6.00 unit-x",
        original_report_date_text="2026-01-02", extraction_method="table_parser",
        validation_state="needs_review",
    )
    assert evidence.original_measurement_text == "5.00"
    assert evidence.original_reference_range_text == "4.00–6.00 unit-x"
    confirmation = UserConfirmation(
        state="corrected", confirmed_by_owner_id="synthetic-owner",
        confirmed_at=datetime(2026, 1, 2, tzinfo=UTC), correction_reason="Checked against fictional source",
        corrected_display_text="5.10",
    )
    observation = _observation(evidence=(evidence,), confirmation=confirmation)
    assert observation.evidence[0].original_measurement_text == "5.00"
    assert observation.confirmation.corrected_display_text == "5.10"
    with pytest.raises(ValidationError):
        SourceEvidence(source_document_id="doc", original_extracted_text="", extraction_method="unknown", validation_state="invalid")


def test_report_date_unknown_and_user_confirmation_contracts() -> None:
    assert ReportDate(state="unknown").value is None
    assert ReportDate(state="missing").value is None
    assert ReportDate(state="ambiguous", original_text="Jan or Jun").value is None
    with pytest.raises(ValidationError):
        ReportDate(state="present", value=None)
    confirmed = UserConfirmation(
        state="corrected", confirmed_by_owner_id="synthetic-owner",
        confirmed_at=datetime(2026, 1, 2, tzinfo=UTC), correction_reason="Confirmed against fictional source",
        corrected_display_text="5.1",
    )
    assert confirmed.state == "corrected"
    assert UserConfirmation().state == "unconfirmed"
    with pytest.raises(ValidationError):
        UserConfirmation(state="corrected", confirmed_by_owner_id="owner", confirmed_at=datetime.now(UTC))


def test_owner_domain_and_exact_selected_document_scope_are_required() -> None:
    authorize_medical_source(
        assistant_domain="medical", owner_id="owner-a", record_owner_id="owner-a",
        selected_document_ids=("med-doc",), source_document_id="med-doc",
    )
    for kwargs in (
        {"assistant_domain": "document", "owner_id": "owner-a", "record_owner_id": "owner-a", "selected_document_ids": ("med-doc",), "source_document_id": "med-doc"},
        {"assistant_domain": "medical", "owner_id": "owner-a", "record_owner_id": "owner-b", "selected_document_ids": ("med-doc",), "source_document_id": "med-doc"},
        {"assistant_domain": "medical", "owner_id": "owner-a", "record_owner_id": "owner-a", "selected_document_ids": ("another-doc",), "source_document_id": "med-doc"},
    ):
        with pytest.raises(MedicalDomainAccessDenied):
            authorize_medical_source(**kwargs)


def test_registry_and_policy_keep_all_medical_execution_disabled() -> None:
    registry = default_agent_registry()
    assert registry._definitions["medical"].execution_policy_id == "medical.safety.v1"
    with pytest.raises(HTTPException) as error:
        registry.resolve("medical", "medical.preview")
    assert error.value.status_code == 404
    with pytest.raises(MedicalWorkflowUnavailable):
        assert_medical_workflow_disabled()
    assert len(MEDICAL_TOOL_CONTRACTS) == 7
    assert all(not contract.enabled for contract in MEDICAL_TOOL_CONTRACTS)
    assert all("owner_id" not in contract.input_schema.model_fields for contract in MEDICAL_TOOL_CONTRACTS)
    assert not {contract.tool_id for contract in MEDICAL_TOOL_CONTRACTS} & ApprovedToolRegistry.NAMES


def test_future_tool_inputs_are_bounded_scoped_and_reject_client_owner() -> None:
    with pytest.raises(ValidationError):
        ExtractMedicalReportInput(selected_document_ids=("doc-a",), source_document_id="doc-a", owner_id="client-owner")
    with pytest.raises(ValidationError):
        ExtractMedicalReportInput(selected_document_ids=("doc-a",), source_document_id="doc-b")
    with pytest.raises(ValidationError):
        GenerateHealthTimelineInput(selected_document_ids=("doc-a",), start_date="2026-02-02", end_date="2026-01-01")


@pytest.mark.parametrize("action", ["diagnosis", "prescription", "dose_change", "stop_treatment", "guaranteed_outcome"])
def test_unsupported_clinical_actions_are_refused(action: str) -> None:
    assert decide_medical_action(action).disposition == "refuse"  # type: ignore[arg-type]


def test_urgent_and_educational_actions_do_not_claim_clinical_authority() -> None:
    assert decide_medical_action("emergency_monitoring").disposition == "urgent_escalation"
    assert decide_medical_action("educational_explanation").disposition == "requires_clinician"


def test_record_models_require_owner_and_report_observations_require_evidence() -> None:
    with pytest.raises(ValidationError):
        MedicalRecord(record_id="record", created_at=datetime.now(UTC))
    unassigned_subject = MedicalRecord(
        record_id="synthetic-record", owner_id="synthetic-owner", created_at=datetime.now(UTC),
    )
    assert unassigned_subject.subject_attribution == "unknown"
    with pytest.raises(ValidationError):
        MedicalRecord(
            record_id="synthetic-record-2", owner_id="synthetic-owner", created_at=datetime.now(UTC),
            subject_attribution="owner_confirmed",
        )
    other_subject = MedicalRecord(
        record_id="synthetic-record-3", owner_id="synthetic-owner", created_at=datetime.now(UTC),
        subject_attribution="other_person_confirmed", subject_profile_ref="opaque-future-profile",
        subject_confirmation=UserConfirmation(
            state="confirmed", confirmed_by_owner_id="synthetic-owner",
            confirmed_at=datetime.now(UTC),
        ),
    )
    assert other_subject.subject_attribution == "other_person_confirmed"
    with pytest.raises(ValidationError):
        _observation(evidence=[])


def test_report_and_revision_contracts_retain_owner_and_provenance() -> None:
    evidence = SourceEvidence(
        source_document_id="synthetic-doc", original_extracted_text="Fictional report title",
        extraction_method="text_layer", validation_state="needs_review",
    )
    provenance = RecordProvenance(
        source_document_id="synthetic-doc", extraction_method="text_layer",
        evidence=(evidence,), extractor_version="fixture-v1",
    )
    report = MedicalReport(
        report_id="synthetic-report", record_id="synthetic-record", owner_id="synthetic-owner",
        source_document_id="synthetic-doc", category="laboratory", report_date=ReportDate(state="missing"),
        extraction_confidence=ExtractionConfidence(state="unknown"), provenance=provenance,
    )
    revision = MedicalRevision(
        revision_id="synthetic-revision", owner_id="synthetic-owner", report_id=report.report_id,
        revision_number=1, created_at=datetime(2026, 1, 2, tzinfo=UTC), actor="extraction",
        confirmation=UserConfirmation(), provenance=provenance,
    )
    assert report.owner_id == revision.owner_id == "synthetic-owner"
    assert report.report_date.value is None
