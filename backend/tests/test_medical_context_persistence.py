from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.documents.repository import DocumentRepository
from app.medical.context_contracts import ContextUpdate
from app.medical.prescription_contracts import (
    PrescriptionCandidate,
    PrescriptionEvidence,
    PrescriptionField,
    PrescribedMedicationCandidate,
)
from app.medical.repository import MedicalRepository


def _repository(tmp_path: Path) -> MedicalRepository:
    path = tmp_path / "documents.sqlite3"
    DocumentRepository(path).initialize()
    repo = MedicalRepository(path)
    repo.initialize()
    return repo


def _synthetic_upload(repo: MedicalRepository, owner: str, record: str | None = None) -> tuple[str, str, str]:
    document_id = uuid.uuid4().hex
    record_id = record or uuid.uuid4().hex
    repo.create_upload(owner_id=owner, record_id=record_id, document={
        "document_id": document_id, "original_filename": "synthetic-results.txt", "file_type": "txt",
        "file_size": 64, "sha256": uuid.uuid4().hex + uuid.uuid4().hex,
        "storage_key": f"{uuid.uuid4()}/{document_id}.txt",
    })
    repo.set_document_status(owner, document_id, "processing")
    report_id, observation_id, evidence_id = uuid.uuid4().hex, uuid.uuid4().hex, uuid.uuid4().hex
    source_text = "Specimen: synthetic-serum. Sodium 140 unit-x."
    report = {
        "report_id": report_id, "category_state": "present", "category": "laboratory",
        "report_date_state": "present", "report_date": "2026-01-02",
        "original_report_date_text": "2026-01-02", "title": "Synthetic results",
        "evidence": [{"evidence_id": uuid.uuid4().hex, "original_extracted_text": source_text,
                      "original_report_date_text": "2026-01-02", "extraction_method": "text_layer",
                      "validation_state": "validated"}],
    }
    values = {
        "analyte_name": "Sodium", "result_kind": "numeric", "result_state": "present",
        "measurement_text": "140 unit-x", "numeric_value": "140", "qualitative_term": None,
        "unit_state": "present", "unit_text": "unit-x", "range_state": "present", "range_lower": "130",
        "range_upper": "150", "lower_inclusive": True, "upper_inclusive": True,
        "range_text": "130-150 unit-x", "range_unit_state": "present", "range_unit_text": "unit-x",
        "reported_flag_label": None, "reported_flag_meaning": None, "comparison_outcome": "requires_confirmation",
        "comparison_reason_codes": [], "evidence_validation_state": "validated",
    }
    observations = [{"observation_id": observation_id, "values": values, "evidence": [{
        "evidence_id": evidence_id, "original_extracted_text": source_text,
        "original_measurement_text": "140 unit-x", "original_unit_text": "unit-x",
        "original_report_date_text": None, "extraction_method": "text_layer", "validation_state": "validated",
    }]}]
    assert repo.persist_extraction(owner, document_id, report, observations)
    return document_id, record_id, observation_id


def _prescription(owner: str, record: str, document: str) -> PrescriptionCandidate:
    evidence = PrescriptionEvidence(
        source_document_id=document, page_number=1,
        exact_source_text="Fictional medicine 25 mg; take 1 tablet twice daily.",
        extraction_method="deterministic", validation_state="validated",
    )
    field = lambda value: PrescriptionField(state="present", value=value, original_text=str(value), evidence=(evidence,))
    medicine = PrescribedMedicationCandidate(
        medication_candidate_id="synthetic-medication-candidate",
        original_medicine_name=field("Fictional medicine"),
        strength=field({"amount": "25", "unit_text": "mg"}),
        prescribed_dose=field({"amount": "1", "unit_text": "tablet"}),
        dosage_form=field("tablet"), route=field("oral"), frequency=field("twice daily"),
        duration=PrescriptionField(state="unknown"),
        explicit_start_date=PrescriptionField(state="missing"),
        explicit_end_date=PrescriptionField(state="missing"),
        doctor_instructions=PrescriptionField(state="missing"), evidence=(evidence,),
    )
    return PrescriptionCandidate(
        prescription_id="synthetic-prescription", owner_id=owner, record_id=record,
        source_document_id=document, prescriber=PrescriptionField(state="unknown"),
        written_date=PrescriptionField(state="missing"),
        original_instruction_text="Fictional medicine 25 mg; take 1 tablet twice daily.",
        medicines=(medicine,), evidence=(evidence,),
    )


def test_migration_005_upgrade_preserves_v4_observation_and_keeps_context_unknown(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    document, record, observation = _synthetic_upload(repo, "synthetic-owner")
    before = repo.observation("synthetic-owner", observation)
    with repo.connect() as db:
        down6 = (Path(__file__).parents[1] / "app/medical/migrations/006_prescription_header_review.down.sql").read_text()
        db.executescript("BEGIN IMMEDIATE;\n" + down6 + "\nCOMMIT;")
        down = (Path(__file__).parents[1] / "app/medical/migrations/005_medical_context_and_prescriptions.down.sql").read_text()
        db.executescript("BEGIN IMMEDIATE;\n" + down + "\nCOMMIT;")
        assert db.execute("SELECT version FROM schema_migrations WHERE version=4").fetchone()
        assert db.execute("SELECT COUNT(*) FROM medical_observations WHERE observation_id=?", (observation,)).fetchone()[0] == 1
    repo.initialize()
    after = repo.observation("synthetic-owner", observation)
    assert after is not None and before is not None
    assert after["current_numeric_value"] == before["current_numeric_value"] == "140"
    assert repo.observation_context("synthetic-owner", observation) == []
    assert repo.document("synthetic-owner", document) is not None
    with repo.connect() as db:
        assert db.execute("SELECT 1 FROM schema_migrations WHERE version=5").fetchone()
        assert db.execute("SELECT 1 FROM schema_migrations WHERE version=6").fetchone()
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_context_create_confirmation_correction_and_owner_record_isolation(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    _, record, observation = _synthetic_upload(repo, "synthetic-owner-a")
    update = ContextUpdate(
        context_key="specimen", state="present", value="synthetic-serum", origin="source_document",
        evidence_id=repo.report("synthetic-owner-a", repo.history_observations("synthetic-owner-a", record)[0]["report_id"])
        ["observations"][0]["evidence"][0]["evidence_id"],
        source_text="Specimen: synthetic-serum",
    )
    created = repo.save_observation_context("synthetic-owner-a", record, observation, update)
    assert created is not None and created["confirmation_state"] == "unconfirmed"
    assert repo.confirm_observation_context("synthetic-owner-b", observation, "specimen") is None
    confirmed = repo.confirm_observation_context("synthetic-owner-a", observation, "specimen")
    assert confirmed is not None and confirmed["confirmation_state"] == "confirmed"
    corrected = repo.save_observation_context(
        "synthetic-owner-a", record, observation,
        ContextUpdate(context_key="specimen", state="present", value="serum user supplied",
                      origin="user_supplied", reason="Synthetic correction"),
    )
    assert corrected is not None
    assert corrected["original_value"] == "synthetic-serum"
    assert corrected["original_evidence_id"] == update.evidence_id
    assert corrected["current_origin"] == "user_supplied"
    assert corrected["confirmation_state"] == "unconfirmed"
    revisions = repo.revisions("synthetic-owner-a", observation)
    context_revisions = [json.loads(row["new_snapshot"]) for row in revisions if json.loads(row["new_snapshot"]).get("context_key")]
    assert len(context_revisions) == 3
    assert repo.save_observation_context("synthetic-owner-b", record, observation, update) is None
    assert repo.save_observation_context(
        "synthetic-owner-a", "another-record", observation, update,
    ) is None


def test_context_rejects_unsupported_source_and_failing_foreign_keys(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    _, record, observation = _synthetic_upload(repo, "synthetic-owner")
    with pytest.raises(ValueError):
        repo.save_observation_context(
            "synthetic-owner", record, observation,
            ContextUpdate(context_key="specimen", state="present", value="plasma", origin="source_document",
                          evidence_id="unknown-evidence", source_text="Specimen: plasma"),
        )
    with repo.connect() as db, pytest.raises(sqlite3.IntegrityError):
        db.execute(
            """INSERT INTO medical_observation_context(owner_id,observation_id,context_key,original_state,
            original_value,original_text,original_evidence_id,current_state,current_value,current_text,current_origin,
            current_evidence_id,confirmation_state,confirmed_by_owner_id,confirmed_at,current_revision,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("synthetic-other-owner", observation, "specimen", "unknown", None, None, None,
             "unknown", None, None, "user_supplied", None, "unconfirmed", None, None, 1, "now", "now"),
        )


def test_unknown_and_ambiguous_context_states_persist_without_a_guessed_value(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    _, record, observation = _synthetic_upload(repo, "synthetic-owner")
    for state in ("unknown", "ambiguous"):
        result = repo.save_observation_context(
            "synthetic-owner", record, observation,
            ContextUpdate(context_key="measurement_method", state=state, value=None,
                          origin="user_supplied", reason="Update synthetic context state" if state == "ambiguous" else None),
        )
        assert result is not None
        assert result["current_state"] == state
        assert result["current_value"] is None
    with pytest.raises(ValueError):
        repo.confirm_observation_context("synthetic-owner", observation, "measurement_method")


def test_context_revision_write_rolls_back_with_context_update(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    _, record, observation = _synthetic_upload(repo, "synthetic-owner")
    with repo.connect() as db:
        db.execute("""CREATE TRIGGER synthetic_fail_context_revision BEFORE INSERT ON medical_revisions
        WHEN NEW.observation_id IS NOT NULL BEGIN SELECT RAISE(ABORT,'synthetic revision failure'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        repo.save_observation_context(
            "synthetic-owner", record, observation,
            ContextUpdate(context_key="specimen", state="present", value="synthetic-serum",
                          origin="user_supplied"),
        )
    assert repo.observation_context("synthetic-owner", observation) == []


def test_prescription_transactional_persistence_and_owner_record_boundaries(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    document, record, _ = _synthetic_upload(repo, "synthetic-owner-a")
    one = _prescription("synthetic-owner-a", record, document)
    candidate_data = one.model_dump(mode="json")
    second_medicine = candidate_data["medicines"][0].copy()
    second_medicine["medication_candidate_id"] = "synthetic-medication-candidate-two"
    candidate = PrescriptionCandidate.model_validate({**candidate_data, "medicines": [candidate_data["medicines"][0], second_medicine]})
    saved = repo.save_prescription("synthetic-owner-a", record, candidate)
    assert saved["original_instruction_text"] == candidate.original_instruction_text
    assert len(saved["medications"]) == 2
    data = saved["medications"][0]["current_candidate"]
    assert data["strength"]["value"]["amount"] == "25"
    assert data["prescribed_dose"]["value"]["amount"] == "1"
    assert saved["medications"][0]["evidence"]
    assert saved["medications"][0]["revisions"][0]["actor"] == "extraction"
    assert repo.get_prescription("synthetic-owner-b", record, candidate.prescription_id) is None
    assert repo.get_prescription("synthetic-owner-a", "other-record", candidate.prescription_id) is None
    with pytest.raises(ValueError):
        repo.save_prescription("synthetic-owner-b", record, candidate)
    with pytest.raises(ValueError):
        repo.save_prescription("synthetic-owner-a", "other-record", candidate)
    assert repo.list_prescriptions("synthetic-owner-a", record)[0]["prescription_id"] == candidate.prescription_id
    with repo.connect() as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_document_deletion_cascades_context_prescription_evidence_and_revisions(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    document, record, observation = _synthetic_upload(repo, "synthetic-owner")
    context_evidence = repo.report("synthetic-owner", repo.history_observations("synthetic-owner", record)[0]["report_id"])["observations"][0]["evidence"][0]
    repo.save_observation_context(
        "synthetic-owner", record, observation,
        ContextUpdate(context_key="specimen", state="present", value="synthetic-serum", origin="source_document",
                      evidence_id=context_evidence["evidence_id"], source_text="Specimen: synthetic-serum"),
    )
    repo.save_prescription("synthetic-owner", record, _prescription("synthetic-owner", record, document))
    repo.delete_document("synthetic-owner", document)
    with repo.connect() as db:
        for table in ("medical_observation_context", "medical_prescriptions", "medical_prescribed_medications",
                      "medical_prescription_evidence", "medical_prescription_revisions"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
