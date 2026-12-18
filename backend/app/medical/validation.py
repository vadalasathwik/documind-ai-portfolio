"""Pure comparison rules; these do not interpret clinical significance."""

from __future__ import annotations

from .schemas import (
    ComparisonAssessment,
    LaboratoryObservation,
    NumericMeasurement,
    ReferenceInterval,
)


def _unit_text(value: object) -> str | None:
    unit = getattr(value, "unit", None)
    if unit is None or unit.state != "present" or not unit.original_text:
        return None
    return unit.original_text.strip()


def _range_outcome(value: NumericMeasurement, interval: ReferenceInterval) -> str:
    assert value.value is not None
    if interval.lower is not None and (
        value.value < interval.lower or (value.value == interval.lower and not interval.lower_inclusive)
    ):
        return "below_supplied_range"
    if interval.upper is not None and (
        value.value > interval.upper or (value.value == interval.upper and not interval.upper_inclusive)
    ):
        return "above_supplied_range"
    return "within_supplied_range"


def assess_observation(observation: LaboratoryObservation) -> ComparisonAssessment:
    """Compare a numeric result only with the exact interval supplied in its report.

    Missing or unresolved inputs never receive a guessed value, unit, interval, or
    conversion. Report flags are retained and checked for simple contradictions.
    """

    result = observation.result
    interval = observation.reference_interval
    flag = observation.reported_flag
    if not isinstance(result, NumericMeasurement):
        return ComparisonAssessment(
            outcome="not_assessable", requires_confirmation=observation.confirmation.state != "confirmed",
            reason_codes=("qualitative_result_not_numeric",), reported_flag=flag,
        )
    if observation.confirmation.state == "corrected":
        return ComparisonAssessment(
            outcome="requires_confirmation", requires_confirmation=True,
            reason_codes=("corrected_measurement_requires_revalidation",), reported_flag=flag,
        )
    if result.state != "present" or result.value is None:
        return ComparisonAssessment(
            outcome="requires_confirmation", requires_confirmation=True,
            reason_codes=(f"numeric_value_{result.state}",), reported_flag=flag,
        )
    if result.unit.state != "present":
        return ComparisonAssessment(
            outcome="requires_confirmation", requires_confirmation=True,
            reason_codes=(f"measurement_unit_{result.unit.state}",), reported_flag=flag,
        )
    if interval.state == "missing":
        return ComparisonAssessment(
            outcome="not_assessable", requires_confirmation=False,
            reason_codes=("reference_interval_missing",), reported_flag=flag,
        )
    if interval.state != "present":
        return ComparisonAssessment(
            outcome="requires_confirmation", requires_confirmation=True,
            reason_codes=(f"reference_interval_{interval.state}",), reported_flag=flag,
        )
    if interval.unit.state != "present":
        return ComparisonAssessment(
            outcome="requires_confirmation", requires_confirmation=True,
            reason_codes=(f"reference_interval_unit_{interval.unit.state}",), reported_flag=flag,
        )
    if _unit_text(result) != _unit_text(interval):
        return ComparisonAssessment(
            outcome="incompatible_measurement", requires_confirmation=True,
            reason_codes=("unit_mismatch_no_conversion_applied",), reported_flag=flag,
        )

    outcome = _range_outcome(result, interval)
    reasons: list[str] = []
    if flag is not None:
        if flag.meaning == "critical":
            reasons.append("report_flag_critical_requires_review")
        elif flag.meaning == "high" and outcome != "above_supplied_range":
            reasons.append("report_flag_conflicts_with_supplied_range")
        elif flag.meaning == "low" and outcome != "below_supplied_range":
            reasons.append("report_flag_conflicts_with_supplied_range")
        elif flag.meaning == "abnormal" and outcome == "within_supplied_range":
            reasons.append("report_flag_conflicts_with_supplied_range")
        elif flag.meaning == "normal" and outcome != "within_supplied_range":
            reasons.append("report_flag_conflicts_with_supplied_range")
    if reasons:
        return ComparisonAssessment(
            outcome="requires_confirmation", requires_confirmation=True,
            reason_codes=tuple(reasons), reported_flag=flag,
        )
    if observation.confirmation.state != "confirmed":
        return ComparisonAssessment(
            outcome=outcome, requires_confirmation=True,
            reason_codes=("extracted_measurement_not_user_confirmed",), reported_flag=flag,
        )
    return ComparisonAssessment(
        outcome=outcome, requires_confirmation=False, reported_flag=flag,
    )
