from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.medical.context_contracts import (
    ContextField,
    MeasurementContext,
    ObservationComparisonBasis,
    assess_context_compatibility,
)
from app.medical.prescription_contracts import (
    MedicationQuantity,
    MedicationSchedule,
    PrescriptionCandidate,
    PrescriptionEvidence,
    PrescriptionField,
    PrescribedMedicationCandidate,
    UserMedicationAdministration,
    UserRecordedMedication,
)
from app.medical.schemas import SourceEvidence, UserConfirmation


def _evidence(text: str = "Synthetic source statement") -> SourceEvidence:
    return SourceEvidence(
        source_document_id="synthetic-document",
        page_number=1,
        original_extracted_text=text,
        extraction_method="text_layer",
        validation_state="validated",
    )


def _prescription_evidence(text: str = "Synthetic prescription source") -> PrescriptionEvidence:
    return PrescriptionEvidence(
        source_document_id="synthetic-document", page_number=1,
        exact_source_text=text, extraction_method="deterministic", validation_state="validated",
    )


def _context(
    *, specimen: str = "synthetic-serum", method: str = "method-x",
    fasting: str = "fasting", conditions: tuple[str, ...] = ("synthetic condition A",),
    collected_at: datetime | None = None,
) -> MeasurementContext:
    evidence = (_evidence(),)
    return MeasurementContext(
        specimen=ContextField(state="present", value=specimen, evidence=evidence),
        measurement_method=ContextField(state="present", value=method, evidence=evidence),
        fasting_state=ContextField(state="present", value=fasting, evidence=evidence),
        collected_at=ContextField(
            state="present", value=collected_at or datetime(2026, 1, 2, tzinfo=UTC), evidence=evidence,
        ),
        documented_conditions=ContextField(state="present", value=conditions, evidence=evidence),
    )


def _basis(*, context: MeasurementContext | None = None, **overrides: str) -> ObservationComparisonBasis:
    data: dict[str, object] = {
        "owner_id": "synthetic-owner",
        "record_id": "synthetic-record",
        "source_document_id": "synthetic-document",
        "observation_identity": "Fictional analyte",
        "unit_text": "unit-x",
        "confirmation_state": "confirmed",
        "evidence_validation_state": "validated",
        "context": context or _context(),
    }
    data.update(overrides)
    return ObservationComparisonBasis.model_validate(data)


def _candidate_field(value: object, source: str = "Synthetic source") -> dict[str, object]:
    return {"state": "present", "value": value, "original_text": source, "evidence": (_prescription_evidence(source),)}


def _medicine(**overrides: object) -> PrescribedMedicationCandidate:
    fields: dict[str, object] = {
        "medication_candidate_id": "synthetic-medication-candidate",
        "original_medicine_name": _candidate_field("Fictional medicine"),
        "strength": _candidate_field({"amount": "25", "unit_text": "mg"}, "25 mg tablet"),
        "prescribed_dose": _candidate_field({"amount": "1", "unit_text": "tablet"}, "Take 1 tablet"),
        "dosage_form": _candidate_field("tablet"),
        "route": _candidate_field("oral"),
        "frequency": _candidate_field("twice daily"),
        "duration": {"state": "unknown"},
        "explicit_start_date": {"state": "missing"},
        "explicit_end_date": {"state": "missing"},
        "doctor_instructions": {"state": "missing"},
        "evidence": (_prescription_evidence(),),
    }
    fields.update(overrides)
    return PrescribedMedicationCandidate.model_validate(fields)


def test_measurement_context_needs_evidence_and_explicit_timezone() -> None:
    with pytest.raises(ValidationError):
        ContextField[str](state="present", value="serum")
    with pytest.raises(ValidationError):
        MeasurementContext(
            specimen=ContextField(state="present", value="serum", evidence=(_evidence(),)),
            measurement_method=ContextField(state="present", value="method-x", evidence=(_evidence(),)),
            fasting_state=ContextField(state="present", value="fasting", evidence=(_evidence(),)),
            collected_at=ContextField(
                state="present", value=datetime(2026, 1, 2), evidence=(_evidence(),),
            ),
            documented_conditions=ContextField(state="unknown"),
        )


def test_measurement_context_unknown_or_ambiguous_is_not_comparable() -> None:
    left = _context()
    right = _context()
    right = right.model_copy(update={"fasting_state": ContextField(state="ambiguous")})
    result = assess_context_compatibility(_basis(context=left), _basis(context=right))
    assert not result.eligible
    assert "fasting_state_unknown_or_ambiguous" in result.reason_codes


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("specimen", "synthetic-plasma"),
        ("measurement_method", "method-y"),
        ("fasting_state", "non_fasting"),
        ("documented_conditions", ("synthetic condition B",)),
    ],
)
def test_incompatible_explicit_contexts_are_ineligible(field: str, value: object) -> None:
    base = _context()
    evidence = (_evidence(),)
    changed = base.model_copy(update={field: ContextField(state="present", value=value, evidence=evidence)})
    result = assess_context_compatibility(_basis(context=base), _basis(context=changed))
    assert not result.eligible
    assert f"{field}_mismatch" in result.reason_codes


def test_different_owner_record_identity_and_unit_are_ineligible() -> None:
    result = assess_context_compatibility(
        _basis(), _basis(owner_id="another-owner", record_id="another-record", unit_text="unit-y"),
    )
    assert not result.eligible
    assert {"owner_mismatch", "record_mismatch", "unit_mismatch"} <= set(result.reason_codes)


def test_unconfirmed_observations_and_cross_document_context_evidence_are_rejected() -> None:
    result = assess_context_compatibility(_basis(confirmation_state="unconfirmed"), _basis())
    assert not result.eligible
    assert "earlier_observation_not_confirmed" in result.reason_codes
    foreign_evidence = SourceEvidence(
        source_document_id="other-synthetic-document", original_extracted_text="Synthetic source",
        extraction_method="text_layer", validation_state="validated",
    )
    context = _context().model_copy(update={
        "specimen": ContextField(state="present", value="synthetic-serum", evidence=(foreign_evidence,)),
    })
    with pytest.raises(ValidationError):
        _basis(context=context)


def test_matching_evidenced_context_is_eligible_without_calculating_a_delta() -> None:
    first = _basis(context=_context(collected_at=datetime(2026, 1, 2, tzinfo=UTC)))
    second = _basis(context=_context(collected_at=datetime(2026, 2, 2, tzinfo=UTC)))
    result = assess_context_compatibility(first, second)
    assert result.eligible
    assert result.reason_codes == ()
    assert result.comparison_basis == "explicit_context_only"


def test_unknown_measurement_method_keeps_comparison_ineligible() -> None:
    context = _context().model_copy(update={"measurement_method": ContextField(state="unknown")})
    result = assess_context_compatibility(_basis(context=context), _basis())
    assert not result.eligible
    assert "measurement_method_unknown_or_ambiguous" in result.reason_codes


def test_strength_is_separate_from_dose_and_may_not_be_implied() -> None:
    medicine = _medicine(
        strength={"state": "missing"},
        prescribed_dose=_candidate_field({"amount": "1", "unit_text": "tablet"}, "Take one tablet"),
    )
    assert medicine.strength.state == "missing"
    assert medicine.prescribed_dose.value == MedicationQuantity(amount=Decimal("1"), unit_text="tablet")


def test_ambiguous_frequency_missing_route_and_unconfirmed_candidates_remain_explicit() -> None:
    medicine = _medicine(
        frequency={"state": "ambiguous", "original_text": "daily or twice daily"},
        route={"state": "missing"},
    )
    assert medicine.frequency.state == "ambiguous"
    assert medicine.frequency.value is None
    assert medicine.route.state == "missing"
    assert medicine.confirmation.state == "unconfirmed"


def test_conflicting_frequency_candidates_remain_ambiguous_with_both_source_evidence() -> None:
    first = _prescription_evidence("Frequency: once daily")
    second = _prescription_evidence("Frequency: twice daily")
    medicine = _medicine(frequency={
        "state": "ambiguous", "original_text": "once daily / twice daily", "evidence": (first, second),
    })
    assert medicine.frequency.value is None
    assert len(medicine.frequency.evidence) == 2
    assert PrescriptionEvidence(
        source_document_id="synthetic-document", exact_source_text="Synthetic Qwen candidate",
        extraction_method="qwen_structured", validation_state="needs_review",
    ).confidence_state == "unknown"


def test_multiple_medicines_and_prescription_original_instructions_are_retained() -> None:
    one = _medicine(medication_candidate_id="synthetic-med-a")
    two = _medicine(medication_candidate_id="synthetic-med-b", original_medicine_name=_candidate_field("Fictional medicine B"))
    prescription = PrescriptionCandidate(
        prescription_id="synthetic-prescription",
        owner_id="synthetic-owner",
        record_id="synthetic-record",
        source_document_id="synthetic-document",
        prescriber={"state": "unknown"},
        written_date={"state": "missing"},
        original_instruction_text="Synthetic original instruction text; do not infer omitted fields.",
        medicines=(one, two),
        evidence=(_prescription_evidence(),),
    )
    assert len(prescription.medicines) == 2
    assert "do not infer" in prescription.original_instruction_text
    assert prescription.confirmation.state == "unconfirmed"


def test_prescription_evidence_cannot_cross_source_or_owner_confirmation() -> None:
    with pytest.raises(ValidationError):
        PrescriptionCandidate(
            prescription_id="synthetic-prescription", owner_id="synthetic-owner",
            record_id="synthetic-record", source_document_id="synthetic-document",
            prescriber={"state": "unknown"}, written_date={"state": "missing"},
            original_instruction_text="Synthetic instruction text", medicines=(_medicine(),),
            evidence=(PrescriptionEvidence(
                source_document_id="other-synthetic-document", exact_source_text="Other source",
                extraction_method="text_layer", validation_state="validated",
            ),),
        )
    with pytest.raises(ValidationError):
        PrescriptionCandidate(
            prescription_id="synthetic-prescription", owner_id="synthetic-owner",
            record_id="synthetic-record", source_document_id="synthetic-document",
            prescriber={"state": "unknown"}, written_date={"state": "missing"},
            original_instruction_text="Synthetic instruction text", medicines=(_medicine(),),
            evidence=(_prescription_evidence(),),
            confirmation={
                "state": "confirmed", "confirmed_by_owner_id": "different-owner",
                "confirmed_at": datetime(2026, 1, 2, tzinfo=UTC),
            },
        )


def test_conflicting_explicit_dates_and_nonpositive_quantities_are_rejected() -> None:
    with pytest.raises(ValidationError):
        _medicine(
            explicit_start_date=_candidate_field(date(2026, 2, 1)),
            explicit_end_date=_candidate_field(date(2026, 1, 1)),
        )
    with pytest.raises(ValidationError):
        MedicationQuantity(amount=Decimal("0"), unit_text="mg")


def test_user_list_entry_does_not_assert_prescription_or_administration() -> None:
    entry = UserRecordedMedication(
        medication_record_id="synthetic-list-entry", owner_id="synthetic-owner",
        record_id="synthetic-record", name_as_recorded="Fictional medicine",
        recorded_at=datetime(2026, 1, 2, tzinfo=UTC),
    )
    assert entry.current_status == "unknown"
    with pytest.raises(ValidationError):
        UserMedicationAdministration(
            owner_id="synthetic-owner", record_id="synthetic-record",
            medication_record_id="synthetic-list-entry", administered_at=datetime.now(UTC),
            user_reported_text="", recorded_at=datetime.now(UTC), confirmation=UserConfirmation(),
        )


def test_schedule_requires_confirmed_owner_scoped_instructions_and_explicit_time_evidence() -> None:
    instructions = {
        "owner_id": "synthetic-owner", "record_id": "synthetic-record",
        "prescription_id": "synthetic-prescription", "medication_candidate_id": "synthetic-medication",
        "original_instruction_text": "Synthetic instruction: twice daily",
        "confirmation": {
            "state": "confirmed", "confirmed_by_owner_id": "synthetic-owner",
            "confirmed_at": datetime(2026, 1, 2, tzinfo=UTC),
        },
        "evidence": (_prescription_evidence("Synthetic instruction: twice daily"),),
    }
    with pytest.raises(ValidationError):
        MedicationSchedule(
            owner_id="synthetic-owner", record_id="synthetic-record", instruction_id="synthetic-instruction",
            source_instructions=instructions, schedule_text="twice daily", explicit_local_times=("08:00",),
            timezone_name="Etc/UTC", confirmation={
                "state": "confirmed", "confirmed_by_owner_id": "synthetic-owner",
                "confirmed_at": datetime(2026, 1, 2, tzinfo=UTC),
            },
        )
    with pytest.raises(ValidationError):
        MedicationSchedule(
            owner_id="synthetic-owner", record_id="another-record", instruction_id="synthetic-instruction",
            source_instructions=instructions, schedule_text="twice daily",
            confirmation={
                "state": "confirmed", "confirmed_by_owner_id": "synthetic-owner",
                "confirmed_at": datetime(2026, 1, 2, tzinfo=UTC),
            },
        )
