"""Deterministic historical medical views over one owner's selected record."""

from __future__ import annotations

import re
import json
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .repository import MedicalRepository
from .context_contracts import MeasurementContext, ObservationComparisonBasis, ContextField, assess_context_compatibility
from .schemas import SourceEvidence

MAX_HISTORY_REPORTS = 1_000
MAX_HISTORY_OBSERVATIONS = 1_000
MAX_COMPARE_OBSERVATIONS = 1_000
MAX_DECIMAL_DIGITS = 80
MAX_DECIMAL_EXPONENT = 80
MAX_SOURCE_EXCERPT_CHARS = 2_400
_SPACE = re.compile(r"\s+")


class HistoryEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_document_id: str
    source_filename: str
    page_number: int | None
    section_heading: str | None
    table_heading: str | None
    extracted_text: str
    excerpt_truncated: bool
    validation_state: str


class TimelineEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    report_id: str
    report_title: str | None
    report_category: str | None
    report_date: str | None
    date_status: Literal["supported", "missing", "unsupported"]
    original_report_date_text: str | None
    source_document_id: str
    source_filename: str
    report_confirmation_state: str
    observation_count: int
    confirmed_observation_count: int
    date_evidence: list[HistoryEvidence]


class TimelineResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    record_id: str
    complete: bool
    reports: list[TimelineEvent]
    counts_note: str


class TrendPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    observation_id: str
    report_id: str
    report_date: str
    report_title: str | None
    source_document_id: str
    source_filename: str
    original_value: str
    value: str
    unit: str
    confirmation_state: str
    evidence: list[HistoryEvidence]
    x_percent: str | None
    y_percent: str | None
    change_from_previous: str | None


class TrendSeries(BaseModel):
    model_config = ConfigDict(extra="forbid")
    analyte_name: str
    unit: str | None
    point_count: int
    chartable: bool
    measurement_context: Literal["compatible", "unknown", "incompatible"]
    points: list[TrendPoint]
    excluded_counts: dict[str, int]


class TrendResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    record_id: str
    complete: bool
    analytes: list[str]
    series: list[TrendSeries]
    counts_note: str


class ComparisonReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    report_id: str
    title: str | None
    report_date: str
    original_report_date_text: str
    source_document_id: str
    source_filename: str
    date_evidence: list[HistoryEvidence]


class ComparedMeasurement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    report_id: str
    report_date: str
    source_document_id: str
    source_filename: str
    result_kind: str
    original_analyte_name: str
    analyte_name: str
    original_measurement_text: str
    current_measurement_text: str
    original_numeric_value: str | None
    current_numeric_value: str | None
    original_qualitative_term: str | None
    current_qualitative_term: str | None
    unit: str | None
    source_reference_interval_text: str | None
    confirmation_state: str
    correction_reason: str | None
    evidence: list[HistoryEvidence]


class ReportComparisonEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    analyte_name: str
    earlier_measurements: list[ComparedMeasurement]
    later_measurements: list[ComparedMeasurement]
    status: Literal[
        "qualitative_display_only", "present_in_earlier_only",
        "present_in_later_only", "duplicate_observation", "requires_confirmation",
        "source_not_validated", "incompatible_result_kind", "incompatible_units",
        "unsupported_numeric_value", "measurement_context_unavailable",
        "incompatible_measurement_context", "compatible_measurement_context",
    ]
    delta_later_minus_earlier: str | None
    unit: str | None
    compatibility_reasons: list[str] = Field(default_factory=list)


class ReportComparison(BaseModel):
    model_config = ConfigDict(extra="forbid")
    record_id: str
    earlier_report: ComparisonReport
    later_report: ComparisonReport
    entries: list[ReportComparisonEntry]
    counts_note: str


class HistoryRequestError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def _normalized_label(value: str) -> str:
    return _SPACE.sub(" ", value.strip()).casefold()


def _decimal(value: object) -> Decimal | None:
    if value is None:
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite():
        return None
    parts = number.as_tuple()
    if len(parts.digits) > MAX_DECIMAL_DIGITS or abs(parts.exponent) > MAX_DECIMAL_EXPONENT:
        return None
    if number and abs(number.adjusted()) > MAX_DECIMAL_EXPONENT:
        return None
    return number


def _decimal_text(value: Decimal) -> str:
    return format(value, "f")


_CONTEXT_KEYS = ("specimen", "measurement_method", "fasting_state", "collected_at", "documented_conditions")


def _measurement_context(row: dict[str, Any]) -> tuple[MeasurementContext | None, list[str]]:
    records = {item["context_key"]: item for item in row.get("measurement_context", [])}
    missing = [key for key in _CONTEXT_KEYS if key not in records]
    if missing:
        return None, [f"{key}_unknown_or_ambiguous" for key in missing]
    fields: dict[str, Any] = {}
    reasons: list[str] = []
    for key in _CONTEXT_KEYS:
        item = records[key]
        origin = item.get("current_origin")
        state = item.get("current_state")
        confirmation = item.get("confirmation_state")
        evidence_row = item.get("current_evidence")
        if origin != "source_document":
            reasons.append(f"{key}_not_source_supported")
        if confirmation != "confirmed":
            reasons.append(f"{key}_not_confirmed")
        evidence: tuple[SourceEvidence, ...] = ()
        if evidence_row is not None:
            if evidence_row.get("validation_state") != "validated" or evidence_row.get("source_document_id") != row.get("source_document_id"):
                reasons.append(f"{key}_evidence_not_validated")
            else:
                evidence = (SourceEvidence(
                    source_document_id=evidence_row["source_document_id"],
                    page_number=evidence_row.get("page_number"),
                    section_heading=evidence_row.get("section_heading"),
                    table_heading=evidence_row.get("table_heading"),
                    original_extracted_text=evidence_row["original_extracted_text"],
                    extraction_method=evidence_row.get("extraction_method", "unknown"),
                    validation_state=evidence_row["validation_state"],
                ),)
        elif state in {"present", "not_applicable"}:
            reasons.append(f"{key}_evidence_missing")
        value: Any = item.get("current_value")
        if state == "present" and value is not None:
            try:
                if key == "collected_at":
                    value = datetime.fromisoformat(value)
                elif key == "documented_conditions":
                    parsed = json.loads(value)
                    if not isinstance(parsed, list) or not all(isinstance(entry, str) for entry in parsed):
                        raise ValueError
                    value = tuple(parsed)
            except (TypeError, ValueError, json.JSONDecodeError):
                reasons.append(f"{key}_value_unsupported")
                continue
        original_text = item.get("current_text")
        if state == "present" and not evidence:
            continue
        try:
            fields[key] = ContextField(
                state=state, value=value if state == "present" else None,
                original_text=original_text[:500] if isinstance(original_text, str) else None,
                evidence=evidence,
            )
        except Exception:
            reasons.append(f"{key}_value_unsupported")
    if reasons or len(fields) != len(_CONTEXT_KEYS):
        return None, sorted(set(reasons or ["measurement_context_unavailable"]))
    try:
        return MeasurementContext(**fields), []
    except Exception:
        return None, ["measurement_context_unavailable"]


def _comparison_basis(row: dict[str, Any]) -> tuple[ObservationComparisonBasis | None, list[str]]:
    context, reasons = _measurement_context(row)
    if context is None:
        return None, reasons
    unit = row.get("current_unit_text")
    if not isinstance(unit, str) or not unit.strip():
        return None, ["unit_mismatch"]
    try:
        basis = ObservationComparisonBasis(
            owner_id=row["owner_id"], record_id=row["record_id"], source_document_id=row["source_document_id"],
            observation_identity=row["current_analyte_name"], unit_text=unit,
            confirmation_state=row["confirmation_state"], evidence_validation_state=row["evidence_validation_state"],
            context=context,
        )
    except Exception:
        return None, ["measurement_context_unavailable"]
    return basis, []


def _source_evidence(items: list[dict[str, Any]], filename: str) -> list[HistoryEvidence]:
    evidence: list[HistoryEvidence] = []
    for item in items[:3]:
        source_text = item["original_extracted_text"]
        truncated = len(source_text) > MAX_SOURCE_EXCERPT_CHARS
        if truncated:
            needle = item.get("original_measurement_text") or item.get("original_report_date_text")
            position = source_text.find(needle) if isinstance(needle, str) and needle else -1
            start = max(0, position - MAX_SOURCE_EXCERPT_CHARS // 3) if position >= 0 else 0
            end = min(len(source_text), start + MAX_SOURCE_EXCERPT_CHARS)
            excerpt = ("…" if start else "") + source_text[start:end] + ("…" if end < len(source_text) else "")
        else:
            excerpt = source_text
        evidence.append(HistoryEvidence(
            source_document_id=item["source_document_id"], source_filename=filename,
            page_number=item.get("page_number"), section_heading=item.get("section_heading"),
            table_heading=item.get("table_heading"), extracted_text=excerpt,
            excerpt_truncated=truncated, validation_state=item["validation_state"],
        ))
    return evidence


def _report_date(report: dict[str, Any]) -> tuple[date | None, Literal["supported", "missing", "unsupported"]]:
    if report.get("report_date_state") != "present" or not report.get("report_date"):
        return None, "missing"
    value = report["report_date"]
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError):
        return None, "unsupported"
    if parsed.isoformat() != value:
        return None, "unsupported"
    source_text = report.get("original_report_date_text")
    if not isinstance(source_text, str) or not source_text.strip():
        return None, "unsupported"
    matching_evidence = [item for item in report.get("date_evidence", [])
                         if item.get("original_report_date_text") == source_text
                         and item.get("validation_state") == "validated"
                         and item.get("source_document_id") == report.get("source_document_id")
                         and _normalized_label(source_text) in _normalized_label(item.get("original_extracted_text", ""))]
    if not matching_evidence:
        return None, "unsupported"
    return parsed, "supported"


def _evidence_is_valid(row: dict[str, Any]) -> bool:
    evidence = row.get("evidence") or []
    expected_count = row.get("evidence_count")
    return bool(evidence) and (expected_count is None or expected_count == len(evidence)) and row.get("evidence_validation_state") == "validated" and all(
        item.get("validation_state") == "validated"
        and item.get("source_document_id") == row.get("source_document_id")
        for item in evidence
    )


def _measurement(row: dict[str, Any], report_date: str) -> ComparedMeasurement:
    return ComparedMeasurement(
        report_id=row["report_id"], report_date=report_date,
        source_document_id=row["source_document_id"], source_filename=row["original_filename"],
        result_kind=row["result_kind"], original_analyte_name=row["analyte_name"],
        analyte_name=row["current_analyte_name"],
        original_measurement_text=row["original_measurement_text"],
        current_measurement_text=row["current_measurement_text"],
        source_reference_interval_text=row.get("original_reference_range_text"),
        original_numeric_value=row.get("original_numeric_value"),
        current_numeric_value=row.get("current_numeric_value"),
        original_qualitative_term=row.get("original_qualitative_term"),
        current_qualitative_term=row.get("current_qualitative_term"),
        unit=row.get("current_unit_text") if row.get("current_unit_state") == "present" else None,
        confirmation_state=row["confirmation_state"], correction_reason=row.get("correction_reason"),
        evidence=_source_evidence(row.get("evidence", []), row["original_filename"]),
    )


class MedicalHistoryService:
    def __init__(self, repository: MedicalRepository) -> None:
        self.repository = repository

    def timeline(self, owner_id: str, record_id: str) -> TimelineResult:
        if not self.repository.record_exists(owner_id, record_id):
            raise HistoryRequestError(404, "Medical record not found.")
        rows = self.repository.history_reports(owner_id, record_id, limit=MAX_HISTORY_REPORTS + 1)
        complete = len(rows) <= MAX_HISTORY_REPORTS
        events: list[tuple[date | None, str, TimelineEvent]] = []
        for report in rows[:MAX_HISTORY_REPORTS]:
            report_date, status = _report_date(report)
            date_evidence = [item for item in report.get("date_evidence", [])
                             if item.get("original_report_date_text") == report.get("original_report_date_text")
                             and item.get("source_document_id") == report.get("source_document_id")]
            if not report.get("original_report_date_text"):
                date_evidence = []
            event = TimelineEvent(
                report_id=report["report_id"], report_title=report.get("title"),
                report_category=report.get("category") if report.get("category_state") == "present" else None,
                report_date=report_date.isoformat() if report_date else None, date_status=status,
                original_report_date_text=report.get("original_report_date_text"),
                source_document_id=report["source_document_id"], source_filename=report["original_filename"],
                report_confirmation_state=report["confirmation_state"],
                observation_count=int(report["observation_count"]),
                confirmed_observation_count=int(report["confirmed_observation_count"]),
                date_evidence=_source_evidence(date_evidence, report["original_filename"]),
            )
            events.append((report_date, report["report_id"], event))
        events.sort(key=lambda item: (item[0] is None, item[0] or date.max, item[1]))
        return TimelineResult(
            record_id=record_id, complete=complete, reports=[item[2] for item in events],
            counts_note="Dates come only from validated report-source text. Missing or unsupported dates are shown separately; upload time is never substituted.",
        )

    def trends(self, owner_id: str, record_id: str, analyte_name: str | None = None) -> TrendResult:
        if not self.repository.record_exists(owner_id, record_id):
            raise HistoryRequestError(404, "Medical record not found.")
        rows = self.repository.history_observations(owner_id, record_id, limit=MAX_HISTORY_OBSERVATIONS + 1)
        report_rows = self.repository.history_reports(owner_id, record_id, limit=MAX_HISTORY_REPORTS + 1)
        complete = len(rows) <= MAX_HISTORY_OBSERVATIONS and len(report_rows) <= MAX_HISTORY_REPORTS
        rows = rows[:MAX_HISTORY_OBSERVATIONS]
        rows = [row for row in rows if row.get("category_state") == "present" and row.get("category") == "laboratory"]
        report_by_id = {row["report_id"]: row for row in report_rows}
        requested = _normalized_label(analyte_name) if analyte_name else None
        labels: dict[str, str] = {}
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            key = _normalized_label(row["current_analyte_name"])
            labels.setdefault(key, row["current_analyte_name"].strip())
            if requested is None or key == requested:
                grouped[key].append(row)

        series: list[TrendSeries] = []
        for key in sorted(grouped):
            unit_groups: dict[str | None, list[tuple[date, dict[str, Any], Decimal]]] = defaultdict(list)
            excluded: Counter[str] = Counter()
            for row in grouped[key]:
                report_meta = report_by_id.get(row["report_id"])
                report_date, date_status = _report_date(report_meta) if report_meta is not None else (None, "unsupported")
                if report_date is None:
                    excluded["unsupported_report_date" if date_status == "unsupported" else "missing_report_date"] += 1
                    continue
                if row["result_kind"] != "numeric" or row["current_result_state"] != "present":
                    excluded["not_a_present_numeric_measurement"] += 1
                    continue
                if row["confirmation_state"] != "confirmed":
                    excluded["requires_owner_confirmation"] += 1
                    continue
                if not _evidence_is_valid(row):
                    excluded["source_evidence_not_validated"] += 1
                    continue
                number = _decimal(row.get("current_numeric_value"))
                if number is None:
                    excluded["unsupported_numeric_value"] += 1
                    continue
                if row["current_unit_state"] != "present" or not isinstance(row.get("current_unit_text"), str) or not row["current_unit_text"].strip():
                    excluded["unit_missing_or_unsupported"] += 1
                    continue
                unit_groups[row["current_unit_text"]].append((report_date, row, number))

            for unit, candidates in sorted(unit_groups.items(), key=lambda item: item[0] or ""):
                per_report: Counter[str] = Counter(item[1]["report_id"] for item in candidates)
                per_date: Counter[date] = Counter(item[0] for item in candidates)
                eligible: list[tuple[date, dict[str, Any], Decimal]] = []
                for candidate in candidates:
                    when, row, _ = candidate
                    if per_report[row["report_id"]] > 1:
                        excluded["duplicate_analyte_in_report"] += 1
                    elif per_date[when] > 1:
                        excluded["duplicate_measurement_date"] += 1
                    else:
                        eligible.append(candidate)
                eligible.sort(key=lambda item: (item[0], item[1]["report_id"], item[1]["observation_id"]))
                points: list[TrendPoint] = []
                for when, row, value in eligible:
                    points.append(TrendPoint(
                        observation_id=row["observation_id"], report_id=row["report_id"],
                        report_date=when.isoformat(), report_title=row.get("report_title"),
                        source_document_id=row["source_document_id"], source_filename=row["original_filename"],
                        original_value=row["original_numeric_value"], value=_decimal_text(value), unit=unit,
                        confirmation_state=row["confirmation_state"],
                        evidence=_source_evidence(row.get("evidence", []), row["original_filename"]),
                        x_percent=None, y_percent=None,
                        change_from_previous=None,
                    ))
                context_state: Literal["compatible", "unknown", "incompatible"] = "unknown"
                chartable = False
                if len(eligible) >= 2:
                    bases: list[ObservationComparisonBasis | None] = []
                    for _, row, _ in eligible:
                        basis, context_reasons = _comparison_basis(row)
                        bases.append(basis)
                        if context_reasons:
                            excluded["measurement_context_unavailable"] += 1
                    pair_results = [
                        assess_context_compatibility(bases[index - 1], bases[index])
                        for index in range(1, len(bases))
                        if bases[index - 1] is not None and bases[index] is not None
                    ]
                    compatible = len(pair_results) == len(bases) - 1 and all(item.eligible for item in pair_results)
                    if compatible:
                        context_state = "compatible"
                        chartable = True
                        values = [candidate[2] for candidate in eligible]
                        low, high = min(values), max(values)
                        with localcontext() as decimal_context:
                            decimal_context.prec = MAX_DECIMAL_DIGITS * 2
                            span = high - low
                            for index, (point, value) in enumerate(zip(points, values, strict=True)):
                                x = Decimal(5) + Decimal(90) * Decimal(index) / Decimal(len(points) - 1)
                                y = Decimal(50) if span == 0 else Decimal(95) - (value - low) * Decimal(90) / span
                                point.x_percent = _decimal_text(x.quantize(Decimal("0.01")))
                                point.y_percent = _decimal_text(y.quantize(Decimal("0.01")))
                                if index > 0:
                                    point.change_from_previous = _decimal_text(value - values[index - 1])
                    elif any("_mismatch" in reason for result in pair_results for reason in result.reason_codes):
                        context_state = "incompatible"
                series.append(TrendSeries(
                    analyte_name=labels[key], unit=unit, point_count=len(points), chartable=chartable,
                    measurement_context=context_state,
                    points=points, excluded_counts=dict(sorted(excluded.items())),
                ))
            if not unit_groups:
                series.append(TrendSeries(
                    analyte_name=labels[key], unit=None, point_count=0, chartable=False,
                    measurement_context="unknown",
                    points=[], excluded_counts=dict(sorted(excluded.items())),
                ))

        return TrendResult(
            record_id=record_id, complete=complete, analytes=[labels[key] for key in sorted(labels)],
            series=series,
            counts_note="Source observations are listed only when dates, confirmation, evidence, analyte labels, and units meet deterministic checks. A chart or descriptive Decimal difference is shown only when all compared observations have owner-confirmed, validated, source-documented compatible specimen, method, fasting state, collection time, and documented conditions. Unknown or user-supplied-only context stays visible without cross-date arithmetic. No percentage changes, unit conversions, or clinical interpretation are performed.",
        )

    def compare(
        self,
        owner_id: str,
        record_id: str,
        report_id_a: str,
        report_id_b: str,
    ) -> ReportComparison:
        if report_id_a == report_id_b:
            raise HistoryRequestError(422, "Select two different reports.")
        if not self.repository.record_exists(owner_id, record_id):
            raise HistoryRequestError(404, "Medical record not found.")
        report_rows = self.repository.history_reports(owner_id, record_id, limit=MAX_HISTORY_REPORTS + 1)
        by_id = {row["report_id"]: row for row in report_rows[:MAX_HISTORY_REPORTS]}
        first, second = by_id.get(report_id_a), by_id.get(report_id_b)
        if first is None or second is None:
            raise HistoryRequestError(404, "Medical report not found in this record.")
        first_date, first_status = _report_date(first)
        second_date, second_status = _report_date(second)
        if first_status != "supported" or second_status != "supported" or first_date is None or second_date is None:
            raise HistoryRequestError(422, "Comparison requires two reports with explicitly supported source dates.")
        if first_date == second_date:
            raise HistoryRequestError(422, "Reports with the same supported date cannot be ordered for historical comparison.")
        earlier, earlier_date, later, later_date = (first, first_date, second, second_date) if first_date < second_date else (second, second_date, first, first_date)
        if any(row.get("category_state") != "present" or row.get("category") != "laboratory" for row in (earlier, later)):
            raise HistoryRequestError(422, "Side-by-side measurement comparison is available only for categorized laboratory reports.")
        rows = self.repository.history_observations(
            owner_id, record_id, report_ids=(earlier["report_id"], later["report_id"]),
            limit=MAX_COMPARE_OBSERVATIONS + 1,
        )
        if len(rows) > MAX_COMPARE_OBSERVATIONS:
            raise HistoryRequestError(422, "Selected reports exceed the bounded comparison size.")
        reports = {earlier["report_id"]: earlier, later["report_id"]: later}
        dates = {earlier["report_id"]: earlier_date.isoformat(), later["report_id"]: later_date.isoformat()}
        groups: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
        display_labels: dict[str, str] = {}
        for row in rows:
            key = _normalized_label(row["current_analyte_name"])
            display_labels.setdefault(key, row["current_analyte_name"].strip())
            groups[key][row["report_id"]].append(row)
        entries: list[ReportComparisonEntry] = []
        for key in sorted(groups):
            left_rows = groups[key].get(earlier["report_id"], [])
            right_rows = groups[key].get(later["report_id"], [])
            left = [_measurement(row, dates[earlier["report_id"]]) for row in left_rows]
            right = [_measurement(row, dates[later["report_id"]]) for row in right_rows]
            status: str
            delta_text: str | None = None
            unit: str | None = None
            compatibility_reasons: list[str] = []
            if len(left_rows) > 1 or len(right_rows) > 1:
                status = "duplicate_observation"
            elif not left_rows:
                status = "present_in_later_only"
            elif not right_rows:
                status = "present_in_earlier_only"
            else:
                left_row, right_row = left_rows[0], right_rows[0]
                if left_row["result_kind"] != right_row["result_kind"]:
                    status = "incompatible_result_kind"
                elif left_row["confirmation_state"] != "confirmed" or right_row["confirmation_state"] != "confirmed":
                    status = "requires_confirmation"
                elif not _evidence_is_valid(left_row) or not _evidence_is_valid(right_row):
                    status = "source_not_validated"
                elif left_row["result_kind"] == "qualitative":
                    status = "qualitative_display_only"
                elif left_row["current_result_state"] != "present" or right_row["current_result_state"] != "present":
                    status = "unsupported_numeric_value"
                elif left_row["current_unit_state"] != "present" or right_row["current_unit_state"] != "present":
                    status = "incompatible_units"
                elif left_row.get("current_unit_text") != right_row.get("current_unit_text"):
                    status = "incompatible_units"
                else:
                    left_value = _decimal(left_row.get("current_numeric_value"))
                    right_value = _decimal(right_row.get("current_numeric_value"))
                    if left_value is None or right_value is None:
                        status = "unsupported_numeric_value"
                    else:
                        left_basis, left_reasons = _comparison_basis(left_row)
                        right_basis, right_reasons = _comparison_basis(right_row)
                        compatibility_reasons = sorted(set(left_reasons + right_reasons))
                        assessment = None
                        if left_basis is not None and right_basis is not None:
                            assessment = assess_context_compatibility(left_basis, right_basis)
                            compatibility_reasons.extend(assessment.reason_codes)
                        if assessment is None or not assessment.eligible:
                            compatibility_reasons = sorted(set(compatibility_reasons or ["measurement_context_unavailable"]))
                            status = "incompatible_measurement_context" if any("_mismatch" in item for item in compatibility_reasons) else "measurement_context_unavailable"
                        else:
                            with localcontext() as decimal_context:
                                decimal_context.prec = MAX_DECIMAL_DIGITS * 2
                                delta_text = _decimal_text(right_value - left_value)
                            unit = left_row["current_unit_text"]
                            status = "compatible_measurement_context"
            entries.append(ReportComparisonEntry(
                analyte_name=display_labels[key], earlier_measurements=left, later_measurements=right,
                status=status, delta_later_minus_earlier=delta_text, unit=unit,
                compatibility_reasons=compatibility_reasons,
            ))

        return ReportComparison(
            record_id=record_id,
            earlier_report=self._comparison_report(earlier, earlier_date),
            later_report=self._comparison_report(later, later_date),
            entries=entries,
            counts_note="Qualitative values are displayed without arithmetic. Descriptive Decimal differences are calculated only when both source dates, owner-confirmed observations, validated evidence, exact observation identity/units, and all applicable source-supported context fields meet the conservative compatibility policy. Each report's own supplied reference interval is displayed independently. A numerical difference does not indicate clinical improvement, deterioration, or significance.",
        )

    @staticmethod
    def _comparison_report(row: dict[str, Any], report_date: date) -> ComparisonReport:
        date_evidence = [item for item in row.get("date_evidence", [])
                         if item.get("original_report_date_text") == row.get("original_report_date_text")
                         and item.get("validation_state") == "validated"
                         and item.get("source_document_id") == row.get("source_document_id")]
        return ComparisonReport(
            report_id=row["report_id"], title=row.get("title"), report_date=report_date.isoformat(),
            original_report_date_text=row["original_report_date_text"],
            source_document_id=row["source_document_id"], source_filename=row["original_filename"],
            date_evidence=_source_evidence(date_evidence, row["original_filename"]),
        )
