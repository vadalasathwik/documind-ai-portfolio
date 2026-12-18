"""Seed a marked temporary browser-test runtime with fictional persisted lab rows."""

from __future__ import annotations

import json
import os
import sys
import uuid
from pathlib import Path

from app.medical.repository import MedicalRepository


def main() -> None:
    owner_id = sys.argv[1]
    data_dir = Path(os.environ["DOCUMIND_MEDICAL_TEST_DATA_DIR"]).resolve(strict=True)
    if data_dir.parent != Path("/private/tmp").resolve() or not data_dir.name.startswith("documind-phase63-browser-"):
        raise SystemExit("Refusing to seed outside the owned Phase 6.3 temporary browser runtime")
    marker = json.loads((data_dir / ".documind-runtime.json").read_text(encoding="utf-8"))
    if marker.get("runtime_environment") != "testing":
        raise SystemExit("Refusing to seed a non-testing runtime")

    repository = MedicalRepository(data_dir / "documents.sqlite3")
    record_id = uuid.uuid4().hex
    for title, analyte, value, date in (
        ("Synthetic chemistry panel", "Fictional analyte", "9.00", "2026-11-30"),
        ("Synthetic qualitative panel", "Fictional qualitative marker", None, None),
    ):
        document_id, report_id, observation_id = (uuid.uuid4().hex for _ in range(3))
        repository.create_upload(owner_id=owner_id, record_id=record_id if title != "Synthetic chemistry panel" else None,
            require_existing_record=title != "Synthetic chemistry panel", document={
                "document_id": document_id, "original_filename": f"{title.lower().replace(' ', '-')}.txt",
                "file_type": "txt", "file_size": 40, "sha256": uuid.uuid4().hex + uuid.uuid4().hex,
                "storage_key": f"{owner_id}/{document_id}.txt"})
        if title == "Synthetic chemistry panel":
            record_id = repository.document(owner_id, document_id)["record_id"]
        repository.set_document_status(owner_id, document_id, "processing")
        numeric = value is not None
        values = {
            "analyte_name": analyte, "result_kind": "numeric" if numeric else "qualitative", "result_state": "present",
            "measurement_text": value or "Non-reactive", "numeric_value": value,
            "qualitative_term": None if numeric else "Non-reactive", "unit_state": "present" if numeric else "missing",
            "unit_text": "units/L" if numeric else None, "range_state": "present" if numeric else "missing",
            "range_lower": "10" if numeric else None, "range_upper": "20" if numeric else None,
            "lower_inclusive": True, "upper_inclusive": True, "range_text": "10–20 units/L" if numeric else None,
            "range_unit_state": "present" if numeric else "missing", "range_unit_text": "units/L" if numeric else None,
            "reported_flag_label": None, "reported_flag_meaning": None,
            "comparison_outcome": "below_supplied_range" if numeric else "not_assessable",
            "comparison_reason_codes": [], "evidence_validation_state": "validated",
        }
        report = {"report_id": report_id, "category_state": "present", "category": "laboratory",
            "report_date_state": "present" if date else "missing", "report_date": date,
            "original_report_date_text": date, "title": title, "evidence": []}
        observation = {"observation_id": observation_id, "values": values, "evidence": [{
            "evidence_id": uuid.uuid4().hex, "original_extracted_text": f"{analyte}: {value or 'Non-reactive'}",
            "original_measurement_text": value or "Non-reactive", "original_unit_text": "units/L" if numeric else None,
            "page_number": 1, "section_heading": "Synthetic test section", "extraction_method": "text_layer",
            "validation_state": "validated",
        }]}
        if not repository.persist_extraction(owner_id, document_id, report, [observation]):
            raise SystemExit("Synthetic observation was not persisted")


if __name__ == "__main__":
    main()
