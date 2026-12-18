from __future__ import annotations

import sqlite3
import uuid
from datetime import date
from pathlib import Path

import pytest

from app.documents.repository import DocumentRepository
from app.medical.prescription_contracts import PrescriptionHeaderCorrection
from app.medical.repository import MedicalRepository

MIGRATIONS = Path(__file__).parents[1] / "app" / "medical" / "migrations"
UP = MIGRATIONS / "006_prescription_header_review.up.sql"
DOWN = MIGRATIONS / "006_prescription_header_review.down.sql"


def _apply_script(db: sqlite3.Connection, path: Path) -> None:
    try:
        db.executescript("BEGIN IMMEDIATE;\n" + path.read_text(encoding="utf-8") + "\nCOMMIT;")
    except Exception:
        db.rollback()
        raise


def _legacy_database(path: Path, *, with_evidence: bool = True) -> tuple[MedicalRepository, str, str, str]:
    DocumentRepository(path).initialize()
    repository = MedicalRepository(path)
    repository.initialize()
    with repository.connect() as db:
        _apply_script(db, DOWN)

    owner, record_id, document_id, prescription_id = (
        "synthetic-owner-a", "synthetic-record-a", "synthetic-document-a", "synthetic-prescription-a"
    )
    repository.create_upload(owner_id=owner, record_id=record_id, document={
        "document_id": document_id, "original_filename": "synthetic-header-order.txt", "file_type": "txt",
        "file_size": 128, "sha256": uuid.uuid4().hex * 2, "storage_key": "synthetic/header-order.txt",
    }, require_existing_record=False)
    timestamp = "2026-01-01T00:00:00+00:00"
    with repository.connect() as db:
        db.execute("""INSERT INTO medical_prescriptions
            (owner_id,prescription_id,record_id,source_document_id,prescriber_state,prescriber_original_text,
             written_date_state,written_date,written_date_original_text,original_instruction_text,
             confirmation_state,confirmed_by_owner_id,confirmed_at,current_revision,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,'unconfirmed',NULL,NULL,1,?,?)""",
            (owner,prescription_id,record_id,document_id,"present","Dr. Fictional Example",
             "present","2026-01-12","2026-01-12",
             "Prescription date: 2026-01-12\nPrescriber: Dr. Fictional Example",timestamp,timestamp))
        if with_evidence:
            for evidence_id, key, text in (
                ("synthetic-evidence-prescriber","prescriber","Prescriber: Dr. Fictional Example"),
                ("synthetic-evidence-date","written_date","Prescription date: 2026-01-12"),
            ):
                db.execute("""INSERT INTO medical_prescription_evidence
                    (owner_id,prescription_evidence_id,prescription_id,record_id,source_document_id,
                     medication_candidate_id,field_key,page_number,section_heading,exact_source_text,
                     extraction_method,validation_state,created_at)
                    VALUES(?,?,?,?,?,NULL,?,1,'Synthetic header',?,'deterministic','validated',?)""",
                    (owner,evidence_id,prescription_id,record_id,document_id,key,text,timestamp))
    return repository, owner, record_id, prescription_id


def test_fresh_install_and_upgrade_backfill_preserve_original_headers(tmp_path):
    fresh_path = tmp_path / "fresh.sqlite3"
    DocumentRepository(fresh_path).initialize()
    fresh = MedicalRepository(fresh_path)
    fresh.initialize()
    with fresh.connect() as db:
        assert db.execute("SELECT 1 FROM schema_migrations WHERE version=6").fetchone()
        assert {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")} >= {
            "medical_prescription_header_fields", "medical_prescription_header_revisions"}

    repo, owner, record_id, prescription_id = _legacy_database(tmp_path / "upgrade.sqlite3")
    repo.initialize()
    detail = repo.get_prescription(owner,record_id,prescription_id)
    assert detail is not None
    assert detail["header_fields"]["prescriber"]["original_value"] == "Dr. Fictional Example"
    assert detail["header_fields"]["written_date"]["original_value"] == "2026-01-12"
    assert detail["header_fields"]["prescriber"]["original_source_text"] == "Prescriber: Dr. Fictional Example"
    assert [revision["actor"] for revision in detail["header_fields"]["written_date"]["revisions"]] == ["extraction"]
    assert repo.get_prescription("synthetic-owner-b",record_id,prescription_id) is None
    assert repo.get_prescription(owner,"synthetic-record-b",prescription_id) is None


def test_migration_preflight_rejects_present_header_without_validated_evidence(tmp_path):
    repo, _, _, _ = _legacy_database(tmp_path / "preflight.sqlite3",with_evidence=False)
    with repo.connect() as db:
        with pytest.raises(sqlite3.IntegrityError):
            _apply_script(db,UP)
        assert db.execute("SELECT 1 FROM schema_migrations WHERE version=5").fetchone()
        assert db.execute("SELECT 1 FROM schema_migrations WHERE version=6").fetchone() is None
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='medical_prescription_header_fields'").fetchone() is None


def test_header_correction_requires_matching_source_evidence_and_reconfirmation(tmp_path):
    repo, owner, record_id, prescription_id = _legacy_database(tmp_path / "correction.sqlite3")
    repo.initialize()

    source_corrected = repo.correct_prescription_header(owner,record_id,prescription_id,"prescriber",
        PrescriptionHeaderCorrection(value="Dr. Fictional Example",reason="Synthetic source review",
                                     source_evidence_id="synthetic-evidence-prescriber"))
    assert source_corrected is not None
    field = source_corrected["header_fields"]["prescriber"]
    assert field["value_origin"] == "source_document"
    assert field["current_evidence_id"] == "synthetic-evidence-prescriber"
    assert field["confirmation_state"] == "unconfirmed"
    assert field["original_value"] == "Dr. Fictional Example"
    assert len(field["revisions"]) == 2

    with pytest.raises(ValueError,match="must appear"):
        repo.correct_prescription_header(owner,record_id,prescription_id,"prescriber",
            PrescriptionHeaderCorrection(value="Dr. Unsupported",reason="Synthetic mismatch",
                                         source_evidence_id="synthetic-evidence-prescriber"))
    with pytest.raises(ValueError,match="valid YYYY-MM-DD"):
        repo.correct_prescription_header(owner,record_id,prescription_id,"written_date",
            PrescriptionHeaderCorrection(value="2026-02-30",reason="Invalid synthetic date"))

    user_corrected = repo.correct_prescription_header(owner,record_id,prescription_id,"written_date",
        PrescriptionHeaderCorrection(value="2026-02-14",reason="User supplied synthetic date"))
    assert user_corrected is not None
    current_date = user_corrected["header_fields"]["written_date"]
    assert current_date["current_value"] == "2026-02-14"
    assert current_date["value_origin"] == "user_entered"
    assert current_date["current_evidence_id"] is None
    assert current_date["original_value"] == "2026-01-12"
    assert current_date["confirmation_state"] == "unconfirmed"

    confirmed = repo.confirm_prescription_header(owner,record_id,prescription_id,"written_date")
    assert confirmed is not None
    date_field = confirmed["header_fields"]["written_date"]
    assert date_field["confirmation_state"] == "corrected"
    assert date_field["confirmed_by_owner_id"] == owner
    assert [revision["actor"] for revision in date_field["revisions"]] == [
        "extraction", "user_confirmation", "user_confirmation"
    ]

    # Any subsequent change, including after confirmation, requires a new review.
    changed = repo.correct_prescription_header(owner,record_id,prescription_id,"written_date",
        PrescriptionHeaderCorrection(value="2026-03-03",reason="Second synthetic correction"))
    assert changed is not None
    assert changed["header_fields"]["written_date"]["confirmation_state"] == "unconfirmed"
    assert repo.confirm_prescription_header("synthetic-owner-b",record_id,prescription_id,"written_date") is None


def test_header_rollback_fails_closed_then_safe_rollback_reapply_and_delete(tmp_path):
    repo, owner, record_id, prescription_id = _legacy_database(tmp_path / "rollback.sqlite3")
    repo.initialize()
    repo.confirm_prescription_header(owner,record_id,prescription_id,"prescriber")
    with repo.connect() as db:
        with pytest.raises(sqlite3.IntegrityError):
            _apply_script(db,DOWN)
        assert db.execute("SELECT 1 FROM schema_migrations WHERE version=6").fetchone()
        assert db.execute("SELECT COUNT(*) FROM medical_prescription_header_revisions").fetchone()[0] == 3

        # A second untouched synthetic 005 database can safely down/reapply migration 006.
    safe_repo, safe_owner, safe_record, safe_prescription = _legacy_database(tmp_path / "safe-rollback.sqlite3")
    safe_repo.initialize()
    with safe_repo.connect() as db:
        _apply_script(db,DOWN)
        assert db.execute("SELECT 1 FROM schema_migrations WHERE version=6").fetchone() is None
        _apply_script(db,UP)
        assert db.execute("SELECT COUNT(*) FROM medical_prescription_header_revisions").fetchone()[0] == 2
    deleted = safe_repo.delete_document(safe_owner,"synthetic-document-a")
    assert deleted is not None
    assert safe_repo.get_prescription(safe_owner,safe_record,safe_prescription) is None
    with safe_repo.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM medical_prescription_header_fields").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM medical_prescription_header_revisions").fetchone()[0] == 0
