from __future__ import annotations

import uuid
from pathlib import Path

from app.documents.repository import DocumentRepository
from app.medical.repository import MedicalRepository
from app.medical.rag import MedicalDocumentAdapter


def _repository(tmp_path: Path) -> MedicalRepository:
    database = tmp_path / "synthetic.sqlite3"
    DocumentRepository(database).initialize()
    repository = MedicalRepository(database)
    repository.initialize()
    return repository


def _upload(repository: MedicalRepository, owner: str, document_id: str, record_id: str) -> None:
    repository.create_upload(owner_id=owner, record_id=record_id, document={
        "document_id": document_id, "original_filename": "synthetic-results.txt", "file_type": "txt",
        "file_size": 90, "sha256": uuid.uuid4().hex + uuid.uuid4().hex,
        "storage_key": f"{owner}/{uuid.uuid4().hex}.txt",
    })
    repository.set_document_status(owner, document_id, "processing")


def _report(document_id: str, report_id: str) -> tuple[dict, list[dict]]:
    report = {
        "report_id": report_id, "category_state": "present", "category": "laboratory",
        "report_date_state": "missing", "report_date": None, "original_report_date_text": None,
        "title": "Synthetic results", "evidence": [{
            "evidence_id": uuid.uuid4().hex, "original_extracted_text": "Synthetic sodium 140 unit-x",
            "extraction_method": "text_layer", "validation_state": "validated",
        }],
    }
    values = {
        "analyte_name": "Sodium", "result_kind": "numeric", "result_state": "present",
        "measurement_text": "140 unit-x", "numeric_value": "140", "qualitative_term": None,
        "unit_state": "present", "unit_text": "unit-x", "range_state": "unknown", "range_lower": None,
        "range_upper": None, "lower_inclusive": True, "upper_inclusive": True, "range_text": None,
        "range_unit_state": "unknown", "range_unit_text": None, "reported_flag_label": None,
        "reported_flag_meaning": None, "comparison_outcome": "not_assessable",
        "comparison_reason_codes": [], "evidence_validation_state": "validated",
    }
    observations = [{"observation_id": uuid.uuid4().hex, "values": values, "evidence": [{
        "evidence_id": uuid.uuid4().hex, "original_extracted_text": "Sodium 140 unit-x",
        "original_measurement_text": "140 unit-x", "original_unit_text": "unit-x",
        "extraction_method": "text_layer", "validation_state": "validated",
    }]}]
    return report, observations


def test_pending_document_is_status_visible_but_excluded_from_content_consumers(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    owner, record_id, document_id, report_id = "synthetic-owner", "synthetic-record", "synthetic-document", "synthetic-report"
    _upload(repo, owner, document_id, record_id)
    report, observations = _report(document_id, report_id)
    assert repo.persist_extraction(owner, document_id, report, observations)
    rag_id = "a" * 32
    checksum = (repo.active_document(owner, document_id) or {})["sha256"]
    repo.replace_document_chunks(owner, record_id, document_id, rag_id, checksum, [{
        "chunk_id": "synthetic-chunk", "ordinal": 0, "content_hash": "b" * 64,
        "chunk_text": "Synthetic sodium 140 unit-x", "page_number": 1,
        "section_heading": "Synthetic results", "source_label": "Synthetic results",
    }])
    repo.set_document_index(owner, record_id, document_id, rag_id, checksum, "ready", 100)
    repo.accept_document_deletion(owner, record_id, document_id)

    workspace = repo.list_workspace_documents(owner, record_id=record_id)
    assert len(workspace) == 1 and workspace[0]["deletion_state"] == "pending"
    assert workspace[0]["report_id"] is None
    assert repo.document(owner, document_id) is None
    assert repo.storage_key(owner, document_id) is None
    assert repo.list_documents(owner) == []
    assert repo.list_reports(owner) == []
    assert repo.history_reports(owner, record_id) == []
    assert repo.history_observations(owner, record_id) == []
    assert repo.laboratory_observations(owner, record_id=record_id) == []
    assert repo.report(owner, report_id) is None
    assert repo.observation(owner, observations[0]["observation_id"]) is None
    assert repo.medical_index_sections(owner, record_id, document_id) == []
    assert repo.document_index(owner, record_id, document_id) is None
    assert repo.rag_id_for_document(owner, record_id, document_id) is None
    assert repo.ready_documents_for_record(owner, record_id) == []
    assert repo.recovery_candidates(100) == []
    assert repo.medical_source_for_rag_id(owner, rag_id) is None
    assert MedicalDocumentAdapter(repo).get_document(owner, rag_id) is None
    assert MedicalDocumentAdapter(repo).get_chunks(owner, rag_id, 0, 10)[0] == []


def test_pending_extraction_cannot_be_persisted_or_marked_ready(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    owner, record_id, document_id = "synthetic-owner", "synthetic-record", "synthetic-processing"
    _upload(repo, owner, document_id, record_id)
    repo.accept_document_deletion(owner, record_id, document_id)
    report, observations = _report(document_id, "late-report")
    assert repo.persist_extraction(owner, document_id, report, observations) is False
    assert repo.set_document_status(owner, document_id, "ready") is False
    assert repo.report(owner, "late-report") is None


def test_pending_document_cannot_receive_new_index_metadata_or_chunks(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    owner, record_id, document_id, rag_id = "synthetic-owner", "synthetic-record", "synthetic-index", "c" * 32
    _upload(repo, owner, document_id, record_id)
    repo.set_document_status(owner, document_id, "ready")
    repo.accept_document_deletion(owner, record_id, document_id)
    assert repo.set_document_index(owner, record_id, document_id, rag_id, "d" * 64, "queued") is False
    try:
        repo.replace_document_chunks(owner, record_id, document_id, rag_id, "d" * 64, [{
            "chunk_id": "late-chunk", "ordinal": 0, "content_hash": "e" * 64,
            "chunk_text": "must not be indexed", "source_label": "synthetic",
        }])
    except ValueError:
        pass
    else:
        raise AssertionError("Pending source accepted new Medical chunks")
    assert repo.medical_chunks_by_rag_id(owner, rag_id) == []


def test_pending_sources_beyond_recovery_batch_never_enter_ready_or_projection_recovery(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    for number in range(105):
        document_id = f"pending-{number:03d}"
        owner = "synthetic-owner-a"
        record_id = "synthetic-record-a"
        _upload(repo, owner, document_id, record_id)
        repo.set_document_status(owner, document_id, "ready")
        repo.accept_document_deletion(owner, record_id, document_id)
    _upload(repo, "synthetic-owner-b", "active-document", "synthetic-record-b")
    repo.set_document_status("synthetic-owner-b", "active-document", "ready")

    ready = repo.ready_documents_for_record("synthetic-owner-a", "synthetic-record-a")
    assert ready == []
    candidates = repo.recovery_candidates(100)
    assert [(row["owner_id"], row["document_id"]) for row in candidates] == [
        ("synthetic-owner-b", "active-document")
    ]
    visible = repo.list_workspace_documents("synthetic-owner-a", record_id="synthetic-record-a")
    assert len(visible) == 105
    assert all(row["deletion_state"] == "pending" and row["report_id"] is None
               and row["index_status"] is None for row in visible)


def test_deletion_epoch_excludes_old_history_and_rejects_stale_answer(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    owner, record_id, document_id = "synthetic-owner", "synthetic-record", "synthetic-chat-source"
    _upload(repo, owner, document_id, record_id)
    repo.set_document_status(owner, document_id, "ready")
    repo.append_chat_turn(owner, record_id, "synthetic-chat", "old question", "old answer", [])
    old_epoch = repo.current_medical_chat_context_epoch(owner, record_id)
    assert old_epoch == 0
    assert repo.accept_document_deletion(owner, record_id, document_id) is not None
    current_epoch = repo.current_medical_chat_context_epoch(owner, record_id)
    assert current_epoch == 1
    assert repo.chat_history_for_epoch(owner, record_id, "synthetic-chat",
        expected_epoch=current_epoch, limit=20) == []
    try:
        repo.append_chat_turn_for_epoch(owner, record_id, "synthetic-chat", "stale question", "stale answer",
            [], old_epoch, (document_id,))
    except ValueError:
        pass
    else:
        raise AssertionError("A stale Medical answer was persisted after deletion acceptance")
    assert repo.chat_history(owner, record_id, "synthetic-chat")[1]["content"] == "old answer"
