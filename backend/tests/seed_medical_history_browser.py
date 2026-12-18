"""Seed a marked temporary browser-test runtime with fictional medical history."""

from __future__ import annotations

import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

from app.medical.repository import MedicalRepository
from app.medical.context_contracts import ContextUpdate


def seed_report(repository: MedicalRepository, owner_id: str, record_id: str | None, *,
                filename: str, report_date: str | None, measurements: list[dict[str, Any]]) -> dict[str, Any]:
    document_id, report_id = uuid.uuid4().hex, uuid.uuid4().hex
    text_date = report_date or "Report date not stated"
    measurement_context = measurements[0].get("context") if measurements else None
    context_text = ""
    if measurement_context:
        collection = measurement_context["collected_at"]
        context_text = (f"Specimen: {measurement_context['specimen']}. Measurement method: {measurement_context['method']}. "
                        f"Fasting state: {measurement_context['fasting_state']}. Collected at {collection}. "
                        f"Conditions: {measurement_context['conditions']}.")
    source = f"Fictional laboratory report. Report date: {text_date}. {context_text} " + " ".join(
        f"{item['analyte']}: {item['measurement']} {item.get('unit') or ''}." for item in measurements
    )
    document = repository.create_upload(owner_id=owner_id, record_id=record_id, document={
        "document_id": document_id, "original_filename": filename, "file_type": "txt", "file_size": len(source),
        "sha256": uuid.uuid4().hex + uuid.uuid4().hex, "storage_key": f"{owner_id}/{document_id}.txt",
    })
    repository.set_document_status(owner_id, document_id, "processing")
    report_evidence = [] if report_date is None else [{
        "evidence_id": uuid.uuid4().hex, "original_extracted_text": source,
        "original_report_date_text": report_date, "extraction_method": "text_layer", "validation_state": "validated",
    }]
    report = {
        "report_id": report_id, "category_state": "present", "category": "laboratory",
        "report_date_state": "present" if report_date else "missing", "report_date": report_date,
        "original_report_date_text": report_date, "title": filename.removesuffix(".txt"), "evidence": report_evidence,
    }
    observations = []
    for item in measurements:
        observation_id = uuid.uuid4().hex
        numeric = item["kind"] == "numeric"
        unit = item.get("unit")
        ref = item.get("reference")
        values = {
            "analyte_name": item["analyte"], "result_kind": item["kind"], "result_state": "present",
            "measurement_text": item["measurement"], "numeric_value": item.get("value"),
            "qualitative_term": None if numeric else item["measurement"],
            "unit_state": "present" if unit else "missing", "unit_text": unit,
            "range_state": "present" if ref else "missing", "range_lower": item.get("lower"), "range_upper": item.get("upper"),
            "lower_inclusive": True, "upper_inclusive": True, "range_text": ref,
            "range_unit_state": "present" if ref and unit else "missing", "range_unit_text": unit if ref else None,
            "reported_flag_label": None, "reported_flag_meaning": None,
            "comparison_outcome": "not_assessable", "comparison_reason_codes": [],
            "evidence_validation_state": "validated",
        }
        evidence_id = uuid.uuid4().hex
        observations.append({"observation_id": observation_id, "values": values, "evidence": [{
            "evidence_id": evidence_id, "original_extracted_text": source,
            "original_measurement_text": item["measurement"], "original_unit_text": unit,
            "original_reference_range_text": ref, "page_number": 1, "section_heading": "Fictional test results",
            "extraction_method": "text_layer", "validation_state": "validated",
        }]})
        item["observation_id"] = observation_id
        item["observation_evidence_id"] = evidence_id
    if not repository.persist_extraction(owner_id, document_id, report, observations):
        raise RuntimeError("Synthetic medical history could not be persisted")
    for item in measurements:
        if item.get("confirmed"):
            repository.confirm_observation(owner_id, item["observation_id"])
        context = item.get("context")
        if context:
            context_values = {
                "specimen": (context["specimen"], f"Specimen: {context['specimen']}"),
                "measurement_method": (context["method"], f"Measurement method: {context['method']}"),
                "fasting_state": (context["fasting_state"], f"Fasting state: {context['fasting_state']}"),
                "collected_at": (context["collected_at"], f"Collected at {context['collected_at']}"),
                "documented_conditions": (context["conditions"], f"Conditions: {context['conditions']}"),
            }
            for key, (value, source_text) in context_values.items():
                repository.save_observation_context(owner_id, document["record_id"], item["observation_id"], ContextUpdate(
                    context_key=key, state="present", value=value, origin="source_document",
                    evidence_id=item["observation_evidence_id"], source_text=source_text,
                ))
                repository.confirm_observation_context(owner_id, item["observation_id"], key)
    return {"document_id": document_id, "report_id": report_id}


def main() -> None:
    owner_id = sys.argv[1]
    data_dir = Path(os.environ["DOCUMIND_MEDICAL_TEST_DATA_DIR"]).resolve(strict=True)
    if data_dir.parent != Path("/private/tmp").resolve() or not data_dir.name.startswith("documind-phase64-history-"):
        raise SystemExit("Refusing to seed outside the owned Phase 6.4 temporary browser runtime")
    marker = json.loads((data_dir / ".documind-runtime.json").read_text(encoding="utf-8"))
    if marker.get("runtime_environment") != "testing":
        raise SystemExit("Refusing to seed a non-testing runtime")

    repository = MedicalRepository(data_dir / "documents.sqlite3")
    record_a = uuid.uuid4().hex
    early = seed_report(repository, owner_id, record_a, filename="synthetic-early-panel.txt", report_date="2026-01-02", measurements=[
        {"analyte": "Fictional analyte", "kind": "numeric", "measurement": "9.00", "value": "9.00", "unit": "units/L", "reference": "8-10 units/L", "lower": "8", "upper": "10", "confirmed": True,
         "context": {"specimen": "synthetic-serum", "method": "method-x", "fasting_state": "fasting", "collected_at": "2026-01-02T08:00:00+00:00", "conditions": "synthetic condition A"}},
        {"analyte": "Fictional qualitative result", "kind": "qualitative", "measurement": "Negative", "reference": None, "confirmed": True},
    ])
    late = seed_report(repository, owner_id, record_a, filename="synthetic-late-panel.txt", report_date="2026-02-02", measurements=[
        {"analyte": "Fictional analyte", "kind": "numeric", "measurement": "12.00", "value": "12.00", "unit": "units/L", "reference": "11-13 units/L", "lower": "11", "upper": "13", "confirmed": True,
         "context": {"specimen": "synthetic-serum", "method": "method-x", "fasting_state": "fasting", "collected_at": "2026-02-02T08:00:00+00:00", "conditions": "synthetic condition A"}},
        {"analyte": "Fictional qualitative result", "kind": "qualitative", "measurement": "Negative", "reference": None, "confirmed": True},
        {"analyte": "Fictional later-only result", "kind": "qualitative", "measurement": "Present", "reference": None, "confirmed": True},
    ])
    mismatch = seed_report(repository, owner_id, record_a, filename="synthetic-unit-change.txt", report_date="2026-03-02", measurements=[
        {"analyte": "Fictional analyte", "kind": "numeric", "measurement": "15", "value": "15", "unit": "mg/dL", "reference": "14-16 mg/dL", "lower": "14", "upper": "16", "confirmed": True},
    ])
    pending = seed_report(repository, owner_id, record_a, filename="synthetic-review-pending.txt", report_date="2026-04-02", measurements=[
        {"analyte": "Fictional pending result", "kind": "numeric", "measurement": "6", "value": "6", "unit": "units/L", "reference": "5-7 units/L", "lower": "5", "upper": "7", "confirmed": False},
    ])
    undated = seed_report(repository, owner_id, record_a, filename="synthetic-undated-panel.txt", report_date=None, measurements=[
        {"analyte": "Fictional undated result", "kind": "numeric", "measurement": "4", "value": "4", "unit": "units/L", "confirmed": True},
    ])
    duplicate = seed_report(repository, owner_id, record_a, filename="synthetic-duplicate-date.txt", report_date="2026-01-02", measurements=[
        {"analyte": "Fictional duplicate result", "kind": "numeric", "measurement": "10.00", "value": "10.00", "unit": "units/L", "reference": "9-11 units/L", "lower": "9", "upper": "11", "confirmed": True},
    ])
    record_b = uuid.uuid4().hex
    other_record = seed_report(repository, owner_id, record_b, filename="synthetic-separate-record.txt", report_date="2026-05-02", measurements=[
        {"analyte": "Fictional analyte", "kind": "numeric", "measurement": "999", "value": "999", "unit": "units/L", "reference": "998-1000 units/L", "lower": "998", "upper": "1000", "confirmed": True},
    ])
    other_record_later = seed_report(repository, owner_id, record_b, filename="synthetic-separate-record-later.txt", report_date="2026-06-02", measurements=[
        {"analyte": "Fictional analyte", "kind": "numeric", "measurement": "1000", "value": "1000", "unit": "units/L", "reference": "999-1001 units/L", "lower": "999", "upper": "1001", "confirmed": True},
    ])
    print(json.dumps({"record_a": record_a, "record_b": record_b, "early": early, "late": late,
                      "mismatch": mismatch, "pending": pending, "undated": undated,
                      "duplicate": duplicate, "other_record": other_record,
                      "other_record_later": other_record_later}, separators=(",", ":")))


if __name__ == "__main__":
    main()
