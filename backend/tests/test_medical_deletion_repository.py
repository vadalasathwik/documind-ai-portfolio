from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from app.documents.repository import DocumentRepository
from app.medical.repository import MedicalRepository
from app.medical.prescription_contracts import (
    PrescriptionCandidate, PrescriptionEvidence, PrescriptionField, PrescribedMedicationCandidate,
)


def _repo(tmp_path: Path) -> MedicalRepository:
    path = tmp_path / "synthetic-documents.sqlite3"
    DocumentRepository(path).initialize()
    repo = MedicalRepository(path)
    repo.initialize()
    return repo


def _upload(repo: MedicalRepository, owner: str, *, record: str = "record-a", document: str = "document-a") -> None:
    repo.create_upload(owner_id=owner, record_id=record, document={
        "document_id": document, "original_filename": f"{document}.txt", "file_type": "txt",
        "file_size": 12, "sha256": (document.encode().hex() * 64)[:64].ljust(64, "0"),
        "storage_key": f"{owner}/{document}.txt",
    })
    repo.set_document_status(owner, document, "ready")


def _down_009(repo: MedicalRepository) -> None:
    path = Path(__file__).parents[1] / "app/medical/migrations/009_durable_document_deletion.down.sql"
    with repo.connect() as db:
        db.executescript("BEGIN IMMEDIATE;\n" + path.read_text() + "\nCOMMIT;")


def test_migration_009_is_additive_idempotent_and_preserves_008_cursors(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _upload(repo, "synthetic-owner")
    repo.set_document_status("synthetic-owner", "document-a", "processing")
    report_id = "synthetic-report"
    assert repo.persist_extraction("synthetic-owner", "document-a", {
        "report_id": report_id, "category_state": "present", "category": "laboratory",
        "report_date_state": "missing", "report_date": None, "original_report_date_text": None,
        "title": "Synthetic report", "evidence": [{"evidence_id": "synthetic-evidence",
            "original_extracted_text": "Synthetic report text", "extraction_method": "text_layer",
            "validation_state": "validated"}],
    }, [])
    prescription_evidence = PrescriptionEvidence(source_document_id="document-a", page_number=1,
        exact_source_text="Fictional medicine 5 mg", extraction_method="deterministic", validation_state="validated")
    candidate = PrescribedMedicationCandidate(
        medication_candidate_id="synthetic-candidate", original_medicine_name=PrescriptionField(
            state="present", value="Fictional medicine", original_text="Fictional medicine", evidence=(prescription_evidence,)),
        strength=PrescriptionField(state="unknown"), prescribed_dose=PrescriptionField(state="unknown"),
        dosage_form=PrescriptionField(state="unknown"), route=PrescriptionField(state="unknown"),
        frequency=PrescriptionField(state="unknown"), duration=PrescriptionField(state="unknown"),
        explicit_start_date=PrescriptionField(state="missing"), explicit_end_date=PrescriptionField(state="missing"),
        doctor_instructions=PrescriptionField(state="missing"), evidence=(prescription_evidence,),
    )
    prescription = PrescriptionCandidate(prescription_id="synthetic-prescription", owner_id="synthetic-owner",
        record_id="record-a", source_document_id="document-a", prescriber=PrescriptionField(state="unknown"),
        written_date=PrescriptionField(state="missing"), original_instruction_text="Fictional medicine 5 mg",
        medicines=(candidate,), evidence=(prescription_evidence,))
    assert repo.save_prescription("synthetic-owner", "record-a", prescription) is not None
    repo.append_chat_turn("synthetic-owner", "record-a", "conversation-a", "Synthetic question", "Synthetic answer",
                          [{"citation_id": "S1", "document_id": "document-a"}])
    repo.recovery_candidates(1)
    with repo.connect() as db:
        before_cursor = tuple(db.execute("SELECT * FROM medical_recovery_scheduler").fetchone())
        before_owner_cursor = tuple(db.execute("SELECT * FROM medical_recovery_owner_cursors").fetchone())
        assert db.execute("SELECT COUNT(*) FROM medical_chat_messages").fetchone()[0] == 2
        assert db.execute("SELECT json_extract(citations_json, '$[0].document_id') FROM medical_chat_messages WHERE role='assistant'").fetchone()[0] == "document-a"
        assert db.execute("SELECT COUNT(*) FROM medical_reports WHERE report_id=?", (report_id,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM medical_prescriptions WHERE prescription_id='synthetic-prescription'").fetchone()[0] == 1

    _down_009(repo)
    with repo.connect() as db:
        db.execute("UPDATE medical_recovery_scheduler SET last_owner_id=? WHERE scheduler_id=1", (before_cursor[1],))
    repo.initialize()
    repo.initialize()

    with repo.connect() as db:
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 9
        assert db.execute("SELECT deletion_state,deletion_attempt_count FROM medical_documents WHERE document_id='document-a'").fetchone()[:] == (None, 0)
        assert db.execute("SELECT medical_chat_context_epoch FROM medical_records WHERE record_id='record-a'").fetchone()[0] == 0
        assert db.execute("SELECT DISTINCT context_epoch FROM medical_chat_messages").fetchone()[0] == 0
        assert tuple(db.execute("SELECT * FROM medical_recovery_scheduler").fetchone()) == before_cursor
        assert tuple(db.execute("SELECT * FROM medical_recovery_owner_cursors").fetchone()) == before_owner_cursor
        assert db.execute("SELECT COUNT(*) FROM medical_chat_messages").fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM medical_reports WHERE report_id=?", (report_id,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM medical_prescriptions WHERE prescription_id='synthetic-prescription'").fetchone()[0] == 1

    repo.accept_document_deletion("synthetic-owner", "record-a", "document-a")
    repo.finalize_document_deletion("synthetic-owner", "record-a", "document-a")
    with repo.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM medical_reports WHERE report_id=?", (report_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM medical_prescriptions WHERE prescription_id='synthetic-prescription'").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM medical_chat_conversations WHERE conversation_id='conversation-a'").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM medical_chat_messages WHERE conversation_id='conversation-a'").fetchone()[0] == 2


def test_failed_migration_rolls_back_all_schema_changes(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _down_009(repo)
    up = Path(__file__).parents[1] / "app/medical/migrations/009_durable_document_deletion.up.sql"
    with repo.connect() as db:
        script = "BEGIN IMMEDIATE;\n" + up.read_text() + "\nSELECT * FROM deliberately_missing_c1_table;\nCOMMIT;"
        with pytest.raises(sqlite3.OperationalError):
            try:
                db.executescript(script)
            except sqlite3.Error:
                db.rollback()
                raise
    with repo.connect() as db:
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 8
        assert "deletion_state" not in {row[1] for row in db.execute("PRAGMA table_info(medical_documents)")}
        assert db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='medical_deletion_scheduler'").fetchone() is None
    repo.initialize()
    with repo.connect() as db:
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 9


def test_safe_downgrade_rejects_pending_intent_and_preserves_schema(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _upload(repo, "synthetic-owner")
    repo.accept_document_deletion("synthetic-owner", "record-a", "document-a")
    with pytest.raises(sqlite3.IntegrityError):
        _down_009(repo)
    with repo.connect() as db:
        db.rollback()
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 9
        assert db.execute("SELECT deletion_state FROM medical_documents WHERE document_id='document-a'").fetchone()[0] == "pending"


def test_safe_downgrade_rejects_used_epoch_and_preserves_schema(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _upload(repo, "synthetic-owner")
    repo.accept_document_deletion("synthetic-owner", "record-a", "document-a")
    repo.finalize_document_deletion("synthetic-owner", "record-a", "document-a")
    with pytest.raises(sqlite3.IntegrityError):
        _down_009(repo)
    with repo.connect() as db:
        db.rollback()
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 9
        assert db.execute("SELECT medical_chat_context_epoch FROM medical_records WHERE record_id='record-a'").fetchone()[0] == 1


def test_acceptance_is_owner_record_scoped_and_idempotent(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _upload(repo, "owner-a")
    _upload(repo, "owner-b", record="record-b", document="document-b")

    assert repo.accept_document_deletion("owner-b", "record-a", "document-a") is None
    assert repo.accept_document_deletion("owner-a", "wrong-record", "document-a") is None
    first = repo.accept_document_deletion("owner-a", "record-a", "document-a")
    assert first is not None
    repo.record_deletion_attempt("owner-a", "record-a", "document-a", error_code="file_cleanup_pending",
                                 next_attempt_at="2999-01-01T00:00:00+00:00")
    duplicate = repo.accept_document_deletion("owner-a", "record-a", "document-a")
    assert duplicate is not None
    assert duplicate["deletion_requested_at"] == first["deletion_requested_at"]
    assert duplicate["deletion_attempt_count"] == 1
    assert duplicate["deletion_last_error_code"] == "file_cleanup_pending"
    with pytest.raises(sqlite3.IntegrityError):
        with repo.connect() as db:
            db.execute("UPDATE medical_documents SET deletion_requested_at='2999-01-01T00:00:00+00:00' WHERE owner_id='owner-a' AND document_id='document-a'")
    assert repo.current_medical_chat_context_epoch("owner-a", "record-a") == 1
    assert repo.current_medical_chat_context_epoch("owner-b", "record-b") == 0
    assert repo.deletion_target("owner-a", "record-a", "document-a")["storage_key"] == "owner-a/document-a.txt"
    assert repo.deletion_target("owner-b", "record-a", "document-a") is None


def test_concurrent_duplicate_acceptance_advances_epoch_once(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _upload(repo, "synthetic-owner")
    barrier = threading.Barrier(2)

    def accept():
        barrier.wait()
        return repo.accept_document_deletion("synthetic-owner", "record-a", "document-a")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: accept(), range(2)))
    assert all(results)
    assert results[0]["deletion_requested_at"] == results[1]["deletion_requested_at"]
    assert repo.current_medical_chat_context_epoch("synthetic-owner", "record-a") == 1


def test_acceptance_rolls_back_intent_and_epoch_together(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _upload(repo, "synthetic-owner")
    with repo.connect() as db:
        db.execute("""CREATE TRIGGER fail_deletion_accept BEFORE UPDATE OF deletion_state ON medical_documents
                     BEGIN SELECT RAISE(ABORT, 'synthetic fault'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        repo.accept_document_deletion("synthetic-owner", "record-a", "document-a")
    with repo.connect() as db:
        assert db.execute("SELECT deletion_state FROM medical_documents WHERE document_id='document-a'").fetchone()[0] is None
        assert db.execute("SELECT medical_chat_context_epoch FROM medical_records WHERE record_id='record-a'").fetchone()[0] == 0


def test_retry_metadata_is_validated_and_owner_scoped(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _upload(repo, "synthetic-owner")
    assert repo.record_deletion_attempt("synthetic-owner", "record-a", "document-a", error_code="file_cleanup_pending") is False
    repo.accept_document_deletion("synthetic-owner", "record-a", "document-a")
    with pytest.raises(ValueError):
        repo.record_deletion_attempt("synthetic-owner", "record-a", "document-a", error_code="raw /path or exception")
    assert repo.record_deletion_attempt("other-owner", "record-a", "document-a", error_code="file_cleanup_pending") is False
    assert repo.record_deletion_attempt("synthetic-owner", "record-a", "document-a", error_code="unsafe_storage_path") is True
    pending = repo.pending_document_deletion("synthetic-owner", "document-a")
    assert pending["deletion_attempt_count"] == 1
    assert pending["deletion_last_error_code"] == "unsafe_storage_path"
    assert repo.pending_deletions("other-owner") == []


def test_epoch_history_is_filtered_but_ordinary_history_remains_visible(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _upload(repo, "synthetic-owner")
    _upload(repo, "synthetic-owner", document="document-b")
    repo.append_chat_turn_for_epoch("synthetic-owner", "record-a", "conversation-a", "Before question", "Before answer", [], 0,
                                    ("document-a",))
    repo.accept_document_deletion("synthetic-owner", "record-a", "document-a")
    assert len(repo.chat_history("synthetic-owner", "record-a", "conversation-a")) == 2
    assert repo.chat_history_for_epoch("synthetic-owner", "record-a", "conversation-a", expected_epoch=1, limit=20) == []
    with pytest.raises(ValueError, match="context epoch"):
        repo.chat_history_for_epoch("synthetic-owner", "record-a", "conversation-a", expected_epoch=0, limit=20)
    repo.append_chat_turn_for_epoch("synthetic-owner", "record-a", "conversation-a", "After question", "After answer", [], 1,
                                    ("document-b",))
    assert [row["content"] for row in repo.chat_history_for_epoch(
        "synthetic-owner", "record-a", "conversation-a", expected_epoch=1, limit=20)] == ["After question", "After answer"]


def test_stale_epoch_persistence_is_rejected_without_partial_messages(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _upload(repo, "synthetic-owner")
    repo.accept_document_deletion("synthetic-owner", "record-a", "document-a")
    with pytest.raises(ValueError, match="context epoch"):
        repo.append_chat_turn_for_epoch("synthetic-owner", "record-a", "conversation-a", "Stale question", "Stale answer", [], 0,
                                        ("document-a",))
    assert repo.chat_conversations("synthetic-owner", "record-a") == []


def test_record_epochs_are_independent_for_same_owner(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _upload(repo, "synthetic-owner", record="record-a", document="document-a")
    _upload(repo, "synthetic-owner", record="record-b", document="document-b")
    repo.accept_document_deletion("synthetic-owner", "record-a", "document-a")
    assert repo.current_medical_chat_context_epoch("synthetic-owner", "record-a") == 1
    assert repo.current_medical_chat_context_epoch("synthetic-owner", "record-b") == 0


def test_finalization_requires_pending_and_cascades_atomically(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _upload(repo, "synthetic-owner")
    with pytest.raises(ValueError):
        repo.finalize_document_deletion("synthetic-owner", "record-a", "document-a")
    repo.accept_document_deletion("synthetic-owner", "record-a", "document-a")
    target = repo.finalize_document_deletion("synthetic-owner", "record-a", "document-a")
    assert target == ("synthetic-owner/document-a.txt", "record-a")
    assert repo.document("synthetic-owner", "document-a") is None
    assert repo.pending_document_deletion("synthetic-owner", "document-a") is None
    assert repo.current_medical_chat_context_epoch("synthetic-owner", "record-a") == 1


def test_finalization_failure_rolls_back_document_and_scheduler_cleanup(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _upload(repo, "synthetic-owner")
    repo.accept_document_deletion("synthetic-owner", "record-a", "document-a")
    repo.pending_deletion_candidates()
    with repo.connect() as db:
        db.execute("""CREATE TRIGGER fail_document_finalization BEFORE DELETE ON medical_documents
                     BEGIN SELECT RAISE(ABORT, 'synthetic fault'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        repo.finalize_document_deletion("synthetic-owner", "record-a", "document-a")
    with repo.connect() as db:
        assert db.execute("SELECT deletion_state FROM medical_documents WHERE document_id='document-a'").fetchone()[0] == "pending"
        assert db.execute("SELECT COUNT(*) FROM medical_deletion_owner_cursors WHERE owner_id='synthetic-owner'").fetchone()[0] == 1


def test_fair_bounded_schedule_wraps_across_more_than_100_owners(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    for index in range(105):
        owner = f"synthetic-owner-{index:03d}"
        document = f"synthetic-document-{index:03d}"
        _upload(repo, owner, record=f"record-{index:03d}", document=document)
        repo.accept_document_deletion(owner, f"record-{index:03d}", document)

    first = repo.pending_deletion_candidates(100)
    for item in first:
        repo.record_deletion_attempt(item["owner_id"], item["record_id"], item["document_id"],
                                     error_code="projection_cleanup_pending",
                                     next_attempt_at="2999-01-01T00:00:00+00:00")
    second = MedicalRepository(repo.database_path).pending_deletion_candidates(100)
    for item in second:
        repo.record_deletion_attempt(item["owner_id"], item["record_id"], item["document_id"],
                                     error_code="projection_cleanup_pending",
                                     next_attempt_at="2999-01-01T00:00:00+00:00")
    assert len(first) == 100 and len(second) == 5
    assert {item["owner_id"] for item in first + second} == {f"synthetic-owner-{index:03d}" for index in range(105)}
    assert not repo.pending_deletion_candidates(100)


def test_fair_schedule_rotates_documents_and_respects_retry_times(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    for index in range(205):
        document = f"synthetic-document-{index:03d}"
        _upload(repo, "synthetic-owner", record="record-a", document=document)
        repo.accept_document_deletion("synthetic-owner", "record-a", document)
    repo.record_deletion_attempt("synthetic-owner", "record-a", "synthetic-document-000",
                                 error_code="file_cleanup_pending", next_attempt_at="2999-01-01T00:00:00+00:00")
    first = repo.pending_deletion_candidates(100, now="2026-01-01T00:00:00+00:00")
    for item in first:
        repo.record_deletion_attempt(item["owner_id"], item["record_id"], item["document_id"],
                                     error_code="file_cleanup_pending",
                                     next_attempt_at="2999-01-01T00:00:00+00:00")
    second = repo.pending_deletion_candidates(100, now="2026-01-01T00:00:00+00:00")
    for item in second:
        repo.record_deletion_attempt(item["owner_id"], item["record_id"], item["document_id"],
                                     error_code="file_cleanup_pending",
                                     next_attempt_at="2999-01-01T00:00:00+00:00")
    third = repo.pending_deletion_candidates(100, now="2026-01-01T00:00:00+00:00")
    for item in third:
        repo.record_deletion_attempt(item["owner_id"], item["record_id"], item["document_id"],
                                     error_code="file_cleanup_pending",
                                     next_attempt_at="2999-01-01T00:00:00+00:00")
    ids = [item["document_id"] for item in first + second + third]
    assert len(first) == 100 and len(second) == 100 and len(third) == 4
    assert len(ids) == len(set(ids)) == 204
    assert "synthetic-document-000" not in ids
    assert repo.pending_deletion_candidates(100, now="2999-01-01T00:00:00+00:00")[0]["document_id"] == "synthetic-document-000"


def test_final_pending_delete_cleans_owner_cursor_but_preserves_other_owner(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    for owner in ("owner-a", "owner-b"):
        _upload(repo, owner, record=f"record-{owner}", document=f"document-{owner}")
        repo.accept_document_deletion(owner, f"record-{owner}", f"document-{owner}")
    repo.pending_deletion_candidates(2)
    repo.finalize_document_deletion("owner-a", "record-owner-a", "document-owner-a")
    with repo.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM medical_deletion_owner_cursors WHERE owner_id='owner-a'").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM medical_deletion_owner_cursors WHERE owner_id='owner-b'").fetchone()[0] == 1
        assert db.execute("SELECT last_owner_id FROM medical_deletion_scheduler WHERE scheduler_id=1").fetchone()[0] == "owner-b"
