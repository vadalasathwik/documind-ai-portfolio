from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path

import pytest

from app.documents.repository import DocumentRepository
from app.medical.rag import MedicalDocumentAdapter
from app.medical.repository import MedicalRepository


def _repo(tmp_path: Path) -> MedicalRepository:
    path = tmp_path / "documents.sqlite3"
    DocumentRepository(path).initialize()
    repository = MedicalRepository(path)
    repository.initialize()
    return repository


def _upload(repository: MedicalRepository, owner: str) -> tuple[str, str, str]:
    document_id, record_id = uuid.uuid4().hex, uuid.uuid4().hex
    repository.create_upload(owner_id=owner, record_id=record_id, document={
        "document_id": document_id, "original_filename": "synthetic-labs.txt", "file_type": "txt",
        "file_size": 80, "sha256": uuid.uuid4().hex + uuid.uuid4().hex,
        "storage_key": f"{uuid.uuid4()}/{document_id}.txt",
    })
    repository.set_document_status(owner, document_id, "processing")
    return document_id, record_id, uuid.uuid4().hex


def _extraction(document_id: str, report_id: str) -> tuple[dict, list[dict]]:
    observation_id = uuid.uuid4().hex
    report = {"report_id": report_id, "category_state": "present", "category": "laboratory",
              "report_date_state": "missing", "report_date": None, "original_report_date_text": None,
              "telemetry": {"deterministic_extraction_duration_ms": 1, "reconciliation_duration_ms": 2},
              "extraction_diagnostics": {"reconciliation_events": [{"analyte_name": "Sodium", "outcome": "model_unknown",
                  "model_candidate": {"result_state": "unknown"}}]},
              "title": "Synthetic results", "evidence": [{"evidence_id": uuid.uuid4().hex,
              "original_extracted_text": "Synthetic laboratory results. Sodium 140 mmol/L (135-145 mmol/L).",
              "extraction_method": "text_layer", "validation_state": "validated"}]}
    values = {"analyte_name": "Sodium", "result_kind": "numeric", "result_state": "present",
              "measurement_text": "140 mmol/L", "numeric_value": "140", "qualitative_term": None,
              "unit_state": "present", "unit_text": "mmol/L", "range_state": "present", "range_lower": "135",
              "range_upper": "145", "lower_inclusive": True, "upper_inclusive": True,
              "range_text": "135-145 mmol/L", "range_unit_state": "present", "range_unit_text": "mmol/L",
              "reported_flag_label": None, "reported_flag_meaning": None,
              "comparison_outcome": "requires_confirmation", "comparison_reason_codes": ["extracted_measurement_not_user_confirmed"],
              "evidence_validation_state": "validated"}
    observations = [{"observation_id": observation_id, "values": values, "evidence": [{
        "evidence_id": uuid.uuid4().hex, "original_extracted_text": "Sodium 140 mmol/L (135-145 mmol/L).",
        "original_measurement_text": "140 mmol/L", "original_unit_text": "mmol/L",
        "original_reference_range_text": "135-145 mmol/L", "extraction_method": "text_layer", "validation_state": "validated"}]}]
    return report, observations


def test_medical_migration_apply_rollback_and_reapply(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    document_id, record_id, _report_id = _upload(repo, "synthetic-migration-owner")
    repo.set_document_status("synthetic-migration-owner", document_id, "ready")
    rag_id = "d" * 32
    checksum = repo.document("synthetic-migration-owner", document_id)["sha256"]
    repo.replace_document_chunks("synthetic-migration-owner", record_id, document_id, rag_id, checksum, [{
        "chunk_id": "synthetic-migration-chunk", "ordinal": 0, "content_hash": "e" * 64,
        "chunk_text": "Synthetic retained evidence", "page_number": 1,
        "section_heading": "Synthetic report", "source_label": "Synthetic report",
    }])
    repo.set_index_by_rag_id("synthetic-migration-owner", rag_id, "ready", 100)
    repo.append_chat_turn("synthetic-migration-owner", record_id, "synthetic-migration-chat",
                          "Synthetic question", "Synthetic answer", [])
    assert repo.recovery_candidates(1)[0]["document_id"] == document_id
    with repo.connect() as db:
        assert db.execute("SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1").fetchone()[0] == 9
        assert {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'medical_%'")} == {
            "medical_records", "medical_documents", "medical_reports", "medical_observations", "medical_evidence", "medical_revisions",
            "medical_observation_context", "medical_prescriptions", "medical_prescribed_medications",
            "medical_prescription_evidence", "medical_prescription_revisions",
            "medical_prescription_header_fields", "medical_prescription_header_revisions",
            "medical_document_indexes", "medical_document_chunks", "medical_chat_conversations", "medical_chat_messages",
            "medical_recovery_scheduler", "medical_recovery_owner_cursors",
            "medical_deletion_scheduler", "medical_deletion_owner_cursors",
        }
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        down9 = (Path(__file__).parents[1] / "app/medical/migrations/009_durable_document_deletion.down.sql").read_text()
        db.executescript("BEGIN IMMEDIATE;\n" + down9 + "\nCOMMIT;")
        down8 = (Path(__file__).parents[1] / "app/medical/migrations/008_fair_recovery_cursors.down.sql").read_text()
        db.executescript("BEGIN IMMEDIATE;\n" + down8 + "\nCOMMIT;")
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 7
        assert db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='medical_recovery_scheduler'").fetchone() is None
        assert db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='medical_recovery_owner_cursors'").fetchone() is None
        assert db.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='medical_documents_ready_recovery_order'").fetchone() is None
        assert db.execute("SELECT COUNT(*) FROM medical_documents WHERE document_id=?", (document_id,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM medical_document_chunks WHERE document_id=?", (document_id,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM medical_chat_messages WHERE conversation_id=?",
                          ("synthetic-migration-chat",)).fetchone()[0] == 2

    # Reinitialize a populated version-007 schema; migrations 008 and 009 are additive.
    repo.initialize()
    with repo.connect() as db:
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 9
        assert db.execute("SELECT COUNT(*) FROM medical_documents WHERE document_id=?", (document_id,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM medical_document_chunks WHERE document_id=?", (document_id,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM medical_chat_messages WHERE conversation_id=?",
                          ("synthetic-migration-chat",)).fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM medical_recovery_scheduler").fetchone()[0] == 1
        down9 = (Path(__file__).parents[1] / "app/medical/migrations/009_durable_document_deletion.down.sql").read_text()
        db.executescript("BEGIN IMMEDIATE;\n" + down9 + "\nCOMMIT;")
        down8 = (Path(__file__).parents[1] / "app/medical/migrations/008_fair_recovery_cursors.down.sql").read_text()
        db.executescript("BEGIN IMMEDIATE;\n" + down8 + "\nCOMMIT;")
        down7 = (Path(__file__).parents[1] / "app/medical/migrations/007_medical_document_chat.down.sql").read_text()
        db.executescript("BEGIN IMMEDIATE;\n" + down7 + "\nCOMMIT;")
        down6 = (Path(__file__).parents[1] / "app/medical/migrations/006_prescription_header_review.down.sql").read_text()
        db.executescript("BEGIN IMMEDIATE;\n" + down6 + "\nCOMMIT;")
        down = (Path(__file__).parents[1] / "app/medical/migrations/005_medical_context_and_prescriptions.down.sql").read_text()
        db.executescript("BEGIN IMMEDIATE;\n" + down + "\nCOMMIT;")
    repo.initialize()
    with repo.connect() as db:
        assert db.execute("SELECT 1 FROM schema_migrations WHERE version=5").fetchone()
        assert db.execute("SELECT 1 FROM schema_migrations WHERE version=6").fetchone()
        assert db.execute("SELECT 1 FROM schema_migrations WHERE version=7").fetchone()
        assert db.execute("SELECT 1 FROM schema_migrations WHERE version=8").fetchone()
        assert db.execute("SELECT 1 FROM schema_migrations WHERE version=9").fetchone()
        assert db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='medical_observations'").fetchone()


def test_owner_scoped_transaction_confirmation_revision_and_cascade(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    owner_a, owner_b = "synthetic-owner-a", "synthetic-owner-b"
    document_id, record_id, report_id = _upload(repo, owner_a)
    record_summary = next(item for item in repo.records(owner_a) if item["record_id"] == record_id)
    assert record_summary["document_count"] == 1
    assert record_summary["report_count"] == 0
    assert record_summary["prescription_count"] == 0
    report, observations = _extraction(document_id, report_id)
    assert repo.persist_extraction(owner_a, document_id, report, observations)
    record_summary = next(item for item in repo.records(owner_a) if item["record_id"] == record_id)
    assert record_summary["document_count"] == 1
    assert record_summary["report_count"] == 1
    observation_id = observations[0]["observation_id"]
    assert repo.document(owner_b, document_id) is None
    assert repo.report(owner_b, report_id) is None
    assert repo.observation(owner_b, observation_id) is None
    assert repo.confirm_observation(owner_b, observation_id) is None
    assert repo.revisions(owner_b, observation_id) == []
    assert repo.observation(owner_a, observation_id)["confirmation_state"] == "unconfirmed"
    report_detail = repo.report(owner_a, report_id)
    assert report_detail["processing_telemetry"] == {"deterministic_extraction_duration_ms": 1, "reconciliation_duration_ms": 2}
    assert report_detail["extraction_diagnostics"]["reconciliation_events"][0]["outcome"] == "model_unknown"
    confirmed = repo.confirm_observation(owner_a, observation_id)
    assert confirmed and confirmed["confirmation_state"] == "confirmed"
    assert len(repo.revisions(owner_a, observation_id)) == 2
    with repo.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM documents WHERE id=?", (document_id,)).fetchone()[0] == 0
    deleted = repo.delete_document(owner_a, document_id)
    assert deleted is not None
    assert any(item["record_id"] == record_id and item["document_count"] == 0 for item in repo.records(owner_a))
    assert repo.report(owner_a, report_id) is None
    assert repo.observation(owner_a, observation_id) is None
    with repo.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM medical_evidence").fetchone()[0] == 0


def test_medical_chat_chunks_and_history_remain_owner_and_collection_scoped(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    owner_a, owner_b = "synthetic-medical-owner-a", "synthetic-medical-owner-b"
    document_id, record_id, report_id = _upload(repo, owner_a)
    report, observations = _extraction(document_id, report_id)
    assert repo.persist_extraction(owner_a, document_id, report, observations)
    rag_id = "a" * 32
    repo.replace_document_chunks(owner_a, record_id, document_id, rag_id, repo.document(owner_a, document_id)["sha256"], [{
        "chunk_id": "synthetic-chunk-a", "ordinal": 0, "content_hash": "b" * 64,
        "chunk_text": "Synthetic sodium is 140 mmol/L.", "page_number": 1,
        "section_heading": "Synthetic laboratory results", "source_label": "Page 1",
    }])

    adapter = MedicalDocumentAdapter(repo)
    assert adapter.get_document(owner_a, rag_id).chunk_count == 1
    chunks, total = adapter.get_chunks(owner_a, rag_id, 0, 10)
    assert total == 1 and chunks[0].text == "Synthetic sodium is 140 mmol/L."
    assert repo.medical_chunks_by_rag_id(owner_b, rag_id) == []
    assert adapter.get_document(owner_b, rag_id) is None

    conversation_id = "synthetic-medical-chat"
    citation = [{"citation_id": "S1", "document_id": document_id, "filename": "synthetic-labs.txt", "page_number": 1}]
    repo.append_chat_turn(owner_a, record_id, conversation_id, "What does sodium show?", "The report shows 140 mmol/L [S1].", citation)
    history = repo.chat_history(owner_a, record_id, conversation_id)
    assert history is not None and [item["role"] for item in history] == ["user", "assistant"]
    assert history[1]["citations"] == citation
    assert repo.chat_history(owner_b, record_id, conversation_id) is None
    assert repo.chat_conversations(owner_b, record_id) == []


def test_empty_record_conversation_count_preserves_history_discovery(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    owner = "synthetic-history-owner"
    record_id = repo.create_record(owner)["record_id"]
    assert next(item for item in repo.records(owner) if item["record_id"] == record_id)["conversation_count"] == 0
    repo.append_chat_turn(owner, record_id, "synthetic-empty-record-chat", "Synthetic question", "Synthetic response", [])
    record = next(item for item in repo.records(owner) if item["record_id"] == record_id)
    assert record["document_count"] == 0
    assert record["conversation_count"] == 1


def test_cross_owner_composite_relationship_is_rejected(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    owner_a, owner_b = "synthetic-owner-a", "synthetic-owner-b"
    document_id, _, report_id = _upload(repo, owner_a)
    report, observations = _extraction(document_id, report_id)
    assert repo.persist_extraction(owner_a, document_id, report, observations)
    with pytest.raises(sqlite3.IntegrityError):
        with repo.connect() as db:
            db.execute("INSERT INTO medical_reports(owner_id,report_id,record_id,source_document_id,category_state,category,report_date_state,report_date,extraction_confidence_state,confirmation_state,current_revision,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (owner_b, uuid.uuid4().hex, uuid.uuid4().hex, document_id, "missing", None, "missing", None, "unknown", "unconfirmed", 1, "now", "now"))
