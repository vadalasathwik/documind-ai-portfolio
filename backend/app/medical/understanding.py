"""Fresh, deterministic patient-understanding views over persisted Medical data."""

from __future__ import annotations

from typing import Any

from .history import MedicalHistoryService
from .laboratory import LaboratoryService
from .repository import MedicalRepository
from .references import APPROVED_REFERENCE_CATALOG


INSTRUCTION_FIELDS = (
    ("prescribed_dose", "dose"), ("route", "route"), ("frequency", "frequency"),
    ("duration", "duration"), ("doctor_instructions", "food_or_other_instructions"),
)


def _field_value(field: dict[str, Any] | None) -> str | None:
    if not field or field.get("state") != "present":
        return None
    value = field.get("value")
    if isinstance(value, dict):
        amount, unit = value.get("amount"), value.get("unit_text")
        return f"{amount} {unit}".strip() if amount is not None else None
    return str(value) if value is not None else None


class PatientUnderstandingService:
    """Combines only persisted, owner- and record-scoped facts; never calls a model."""

    def __init__(self, repository: MedicalRepository) -> None:
        self.repository = repository

    def build(self, owner_id: str, record_id: str) -> dict[str, Any] | None:
        if not self.repository.record_exists(owner_id, record_id):
            return None

        documents = [item for item in self.repository.list_workspace_documents(owner_id, record_id=record_id)
                     if item.get("deletion_state") is None]
        lab_page = LaboratoryService(self.repository).page(
            owner_id, record_id=record_id, report_id=None, confirmation_state=None,
            search=None, range_status=None, limit=10_000, offset=0, category="laboratory",
        )
        reviewed_labs: list[dict[str, Any]] = []
        missing: list[dict[str, str]] = []
        questions: list[dict[str, str]] = []
        references: list[dict[str, str]] = []
        for item in lab_page["observations"]:
            if item["confirmation_state"] not in {"confirmed", "corrected"}:
                continue
            result = {
                "observation_id": item["observation_id"], "report_id": item["report_id"],
                "source_document_id": item["source_document_id"], "source_filename": item["original_filename"],
                "test_name": item["current_analyte_name"], "recorded_value": item["current_measurement_text"],
                "unit": item["current_unit_text"] if item["current_unit_state"] == "present" else None,
                "report_interval": item["original_reference_range_text"],
                "assessment": item["comparison_outcome"] if item["eligible_for_range_summary"] else "not_assessable",
                "assessment_note": "Compared only with this report's supplied interval." if item["eligible_for_range_summary"] else "No range assessment is available from the confirmed source values.",
                "confirmation_state": item["confirmation_state"],
                "evidence": item["evidence"],
                "general_explanation": (reference.english_text if (reference := APPROVED_REFERENCE_CATALOG.lookup(
                    "laboratory_explanation", item["current_analyte_name"])) else None),
                "general_explanation_telugu": reference.telugu_text if reference else None,
                "reference_status": "available" if reference else "unavailable_no_approved_reference_content",
                "reference_provenance": reference.model_dump(mode="json") if reference else None,
            }
            reviewed_labs.append(result)
            references.append({"source_document_id": item["source_document_id"], "filename": item["original_filename"], "kind": "laboratory_result"})
            if item["reference_state"] != "present":
                missing.append({"kind": "laboratory_reference_interval", "source_document_id": item["source_document_id"], "detail": f"No usable report interval for {item['current_analyte_name']}."})
            questions.append({"source_document_id": item["source_document_id"], "text_key": "ask_healthcare_professional_about_reported_result"})

        history_service = MedicalHistoryService(self.repository)
        trend_result = history_service.trends(owner_id, record_id)
        comparisons: list[dict[str, Any]] = []
        for series in trend_result.series:
            for earlier_point, point in zip(series.points, series.points[1:]):
                # A globally unchartable series can still contain a compatible adjacent
                # pair. Reuse the same report-comparison policy for each bounded pair.
                pair = history_service.compare(owner_id, record_id, earlier_point.report_id, point.report_id)
                matching = next((item for item in pair.entries
                                 if " ".join(item.analyte_name.split()).casefold()
                                 == " ".join(series.analyte_name.split()).casefold()), None)
                if matching is not None and matching.status == "compatible_measurement_context" and matching.delta_later_minus_earlier is not None:
                    earlier_measurement = matching.earlier_measurements[0]
                    later_measurement = matching.later_measurements[0]
                    comparisons.append({
                        "analyte_name": matching.analyte_name, "unit": matching.unit,
                        "earlier_report_date": pair.earlier_report.report_date,
                        "report_date": pair.later_report.report_date,
                        "earlier_value": earlier_measurement.current_numeric_value,
                        "value": later_measurement.current_numeric_value,
                        "difference_from_previous": matching.delta_later_minus_earlier,
                        "earlier_report_id": pair.earlier_report.report_id,
                        "earlier_source_document_id": earlier_measurement.source_document_id,
                        "earlier_source_filename": earlier_measurement.source_filename,
                        "report_id": pair.later_report.report_id,
                        "source_document_id": later_measurement.source_document_id,
                        "source_filename": later_measurement.source_filename,
                        "comparison_note": "Descriptive Decimal difference for compatible, confirmed measurements; not a clinical interpretation.",
                    })

        prescriptions = self.repository.list_prescriptions(owner_id, record_id, limit=100, offset=0)
        reviewed_medicines: list[dict[str, Any]] = []
        for prescription in prescriptions:
            source_id = prescription["source_document_id"]
            references.append({"source_document_id": source_id, "filename": prescription["original_filename"], "kind": "prescription"})
            if prescription["processing_status"] != "ready":
                missing.append({"kind": "prescription_review", "source_document_id": source_id, "detail": "Prescription extraction is not ready for review."})
                continue
            for medication in prescription.get("medications", []):
                candidate = medication.get("current_candidate", {})
                confirmation = candidate.get("confirmation", {}).get("state", medication.get("confirmation_state"))
                header_fields = prescription.get("header_fields", {})
                date_header = header_fields.get("written_date", {})
                prescriber_header = header_fields.get("prescriber", {})
                confirmed_date = date_header.get("current_value") if date_header.get("confirmation_state") in {"confirmed", "corrected"} else None
                confirmed_prescriber = prescriber_header.get("current_value") if prescriber_header.get("confirmation_state") in {"confirmed", "corrected"} else None
                identity = _field_value(candidate.get("original_medicine_name"))
                if confirmation not in {"confirmed", "corrected"}:
                    missing.append({"kind": "prescription_confirmation", "source_document_id": source_id, "detail": "A medicine candidate remains unconfirmed."})
                if not identity:
                    missing.append({"kind": "medicine_identity", "source_document_id": source_id, "detail": "Medicine identity is missing or unresolved."})
                instructions: dict[str, str | None] = {}
                for field_key, output_key in INSTRUCTION_FIELDS:
                    value = _field_value(candidate.get(field_key))
                    instructions[output_key] = value if confirmation in {"confirmed", "corrected"} else None
                    if confirmation in {"confirmed", "corrected"} and value is None:
                        missing.append({"kind": output_key, "source_document_id": source_id, "detail": f"Confirmed prescription is missing or has unresolved {output_key.replace('_', ' ')}."})
                if confirmation in {"confirmed", "corrected"}:
                    reference = APPROVED_REFERENCE_CATALOG.lookup("medicine", identity or "")
                    reviewed_medicines.append({
                        "prescription_id": prescription["prescription_id"],
                        "medication_candidate_id": medication["medication_candidate_id"],
                        "source_document_id": source_id, "source_filename": prescription["original_filename"],
                        "prescription_date": confirmed_date,
                        "prescriber": confirmed_prescriber,
                        "identity_as_recorded": identity,
                        "generic_name": reference.generic_name if reference else None,
                        "active_ingredients": list(reference.active_ingredients) if reference else [], "strength": _field_value(candidate.get("strength")),
                        "formulation": _field_value(candidate.get("dosage_form")),
                        "reference_status": "available" if reference else "unavailable_no_approved_reference_content",
                        "reference_provenance": reference.model_dump(mode="json") if reference else None,
                        "instructions": instructions,
                        "original_instruction_text": prescription.get("original_instruction_text"),
                        "confirmation_state": confirmation,
                        "revisions": medication.get("revisions", []),
                        "reference_uses": reference.uses_text if reference else None,
                        "reference_precautions": reference.precautions_text if reference else None,
                        "reference_uses_telugu": reference.uses_telugu_text if reference else None,
                        "reference_precautions_telugu": reference.precautions_telugu_text if reference else None,
                    })

        for document in documents:
            if document["classification"] == "needs_review" or document["processing_status"] != "ready":
                missing.append({"kind": "document_review", "source_document_id": document["document_id"], "detail": "Document classification or processing needs review."})
            references.append({"source_document_id": document["document_id"], "filename": document["original_filename"], "kind": "document"})

        # Only supported structured report formats are summarized as observations above.
        # Other report formats contribute source provenance, not fabricated extraction.
        timeline = MedicalHistoryService(self.repository).timeline(owner_id, record_id)
        for report in timeline.reports:
            if report.report_category and report.report_category != "laboratory":
                references.append({"source_document_id": report.source_document_id, "filename": report.source_filename,
                                   "kind": "source_only_medical_summary" if report.report_category in {"visit_note", "discharge_summary"} else "reviewed_source_document"})

        references_by_document: dict[str, dict[str, str]] = {}
        for reference in references:
            document_id = reference["source_document_id"]
            current = references_by_document.get(document_id)
            if current is None or current["kind"] == "document":
                references_by_document[document_id] = reference

        return {
            "record_id": record_id,
            "documents": [{"document_id": item["document_id"], "filename": item["original_filename"],
                            "classification": item["classification"], "processing_status": item["processing_status"],
                            "report_id": item.get("report_id"), "prescription_id": item.get("prescription_id"),
                            "source_document_id": item["document_id"]} for item in documents],
            "documents_requiring_review": [item for item in documents if item["classification"] == "needs_review" or item["processing_status"] != "ready"],
            "laboratory_findings": reviewed_labs,
            "eligible_historical_comparisons": comparisons,
            "historical_comparisons_complete": trend_result.complete,
            "medicines_recorded_in_reviewed_prescriptions": reviewed_medicines,
            "missing_information": missing,
            "healthcare_professional_questions": questions,
            "source_references": list(references_by_document.values()),
            "reference_content_status": "unavailable_no_approved_local_catalog_entries",
            "model_calls": 0,
            "summary_method": "deterministic_persisted_records_no_model",
        }
