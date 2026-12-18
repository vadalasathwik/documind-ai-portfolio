from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from app.documents.repository import DocumentRepository
from app.medical.prescription_contracts import (
    MedicationQuantity,
    PrescriptionCandidate,
    PrescriptionEvidence,
    PrescriptionField,
    PrescribedMedicationCandidate,
)
from app.medical.repository import MedicalRepository


def _candidate(owner: str, record: str, document: str) -> PrescriptionCandidate:
    evidence = PrescriptionEvidence(source_document_id=document, page_number=1,
        section_heading="Synthetic order", exact_source_text="Strength: 24 mg/capsule",
        extraction_method="deterministic", validation_state="validated")
    date_evidence = PrescriptionEvidence(source_document_id=document, page_number=1,
        section_heading="Synthetic order", exact_source_text="Prescription date: 2026-01-12",
        extraction_method="deterministic", validation_state="validated")
    present = lambda value: PrescriptionField(state="present", value=value, original_text=str(value), evidence=(evidence,))
    medication = PrescribedMedicationCandidate(
        medication_candidate_id=uuid.uuid4().hex,
        original_medicine_name=present("Fictional Compound Alpha"),
        strength=present(MedicationQuantity(amount=Decimal("24"), unit_text="mg/capsule")),
        prescribed_dose=present(MedicationQuantity(amount=Decimal("1"), unit_text="capsule")),
        dosage_form=present("capsule"), route=present("oral"), frequency=present("once each morning"),
        duration=present(MedicationQuantity(amount=Decimal("5"), unit_text="days")),
        explicit_start_date=PrescriptionField(state="missing"), explicit_end_date=PrescriptionField(state="missing"),
        doctor_instructions=present("Fictional meal wording"), evidence=(evidence,),
    )
    return PrescriptionCandidate(prescription_id=uuid.uuid4().hex, owner_id=owner, record_id=record,
        source_document_id=document, prescriber=PrescriptionField(state="missing"),
        written_date=PrescriptionField(state="present", value=date(2026, 1, 12), original_text="2026-01-12", evidence=(date_evidence,)),
        original_instruction_text="Synthetic fictional prescription source.", medicines=(medication,), evidence=(evidence,))


def _repo(tmp_path):
    path = tmp_path / "documents.sqlite3"
    DocumentRepository(path).initialize()
    repo = MedicalRepository(path)
    repo.initialize()
    return repo


def test_prescription_owner_scope_review_correction_revision_and_delete(tmp_path):
    repo = _repo(tmp_path)
    owner, other = "synthetic-owner-a", "synthetic-owner-b"
    record, document = uuid.uuid4().hex, uuid.uuid4().hex
    repo.create_upload(owner_id=owner, record_id=record, document={"document_id": document,
        "original_filename": "fictional-order.txt", "file_type": "txt", "file_size": 64,
        "sha256": uuid.uuid4().hex + uuid.uuid4().hex, "storage_key": f"{uuid.uuid4()}/{document}.txt"})
    repo.set_document_status(owner, document, "processing")
    candidate = _candidate(owner, record, document)
    saved = repo.save_prescription(owner, record, candidate, diagnostics={"model_calls": 0,
        "reconciliation_outcomes": [{"outcome": "deterministic_only"}]})
    assert saved and saved["prescription_id"] == candidate.prescription_id
    assert saved["header_fields"]["prescriber"]["current_state"] == "missing"
    assert saved["header_fields"]["prescriber"]["current_value"] is None
    reviewed_missing = repo.confirm_prescription_header(owner,record,candidate.prescription_id,"prescriber")
    assert reviewed_missing is not None
    assert reviewed_missing["header_fields"]["prescriber"]["current_state"] == "missing"
    assert reviewed_missing["header_fields"]["prescriber"]["confirmation_state"] == "confirmed"
    assert repo.list_documents(owner) == []
    assert repo.get_prescription(other, record, candidate.prescription_id) is None
    assert repo.get_prescription(owner, uuid.uuid4().hex, candidate.prescription_id) is None

    medication_id = candidate.medicines[0].medication_candidate_id
    field_names = {"original_medicine_name", "strength", "prescribed_dose", "dosage_form", "route", "frequency",
                   "duration", "explicit_start_date", "explicit_end_date", "doctor_instructions"}
    confirmed = repo.confirm_prescribed_medication(owner, record, candidate.prescription_id, medication_id, field_names)
    assert confirmed and confirmed["medications"][0]["confirmation_state"] == "confirmed"
    corrected = repo.correct_prescribed_medication(owner, record, candidate.prescription_id, medication_id,
        "frequency", "once each evening", "Synthetic correction test")
    assert corrected
    current = corrected["medications"][0]["current_candidate"]
    assert current["frequency"]["value"] == "once each evening"
    assert current["frequency"]["value_origin"] == "user_entered"
    assert current["corrections"][-1]["reason"] == "Synthetic correction test"
    assert [item["actor"] for item in corrected["medications"][0]["revisions"]] == [
        "extraction", "user_confirmation", "user_confirmation"]

    deleted = repo.delete_document(owner, document)
    assert deleted
    assert repo.get_prescription(owner, record, candidate.prescription_id) is None


def test_missing_header_date_is_not_inferred_and_cannot_be_confirmed_as_present(tmp_path):
    repo = _repo(tmp_path)
    owner, record, document = "synthetic-owner", "synthetic-record", "synthetic-document"
    repo.create_upload(owner_id=owner,record_id=record,document={"document_id":document,
        "original_filename":"synthetic-order.txt","file_type":"txt","file_size":20,
        "sha256":uuid.uuid4().hex*2,"storage_key":"synthetic/order.txt"})
    candidate = _candidate(owner,record,document).model_copy(update={
        "written_date": PrescriptionField(state="missing"),
    })
    saved = repo.save_prescription(owner,record,candidate)
    assert saved is not None
    header = saved["header_fields"]["written_date"]
    assert header["original_state"] == "missing"
    assert header["current_state"] == "missing"
    assert header["original_value"] is None and header["current_value"] is None
    reviewed = repo.confirm_prescription_header(owner,record,candidate.prescription_id,"written_date")
    assert reviewed is not None
    assert reviewed["header_fields"]["written_date"]["current_value"] is None
    assert reviewed["header_fields"]["written_date"]["confirmation_state"] == "confirmed"


def test_interrupted_prescription_processing_recovers_as_failed_without_losing_review_data(tmp_path):
    repo = _repo(tmp_path)
    owner, record, document = "synthetic-owner", uuid.uuid4().hex, uuid.uuid4().hex
    repo.create_upload(owner_id=owner, record_id=record, document={"document_id": document,
        "original_filename": "synthetic-interrupted-order.txt", "file_type": "txt", "file_size": 50,
        "sha256": uuid.uuid4().hex + uuid.uuid4().hex, "storage_key": f"{uuid.uuid4()}/{document}.txt"})
    candidate = _candidate(owner, record, document)
    repo.save_prescription(owner, record, candidate, diagnostics={"processing_state": "queued"})

    assert repo.recover_interrupted_prescriptions() == 1
    row = repo.document(owner, document)
    assert row and row["processing_status"] == "failed"
    assert row["extraction_error_code"] == "processing_interrupted"
    assert repo.get_prescription(owner, record, candidate.prescription_id)["original_instruction_text"] == "Synthetic fictional prescription source."
    assert repo.recover_interrupted_prescriptions() == 0
