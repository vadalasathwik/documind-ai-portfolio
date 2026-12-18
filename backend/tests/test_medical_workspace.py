from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from app.main import create_app
from app.documents.repository import DocumentRepository
from app.medical.repository import MedicalRepository
from app.medical.rag import MedicalIndexingService, medical_rag_id
from app.medical.service import MedicalProcessingService
from app.rag.errors import RagError
from runtime_test_helpers import make_test_settings


def _medical_repository(tmp_path):
    path = tmp_path / "synthetic-documents.sqlite3"
    DocumentRepository(path).initialize()
    repository = MedicalRepository(path)
    repository.initialize()
    return repository


@pytest.mark.asyncio
async def test_medical_indexing_uses_shared_indexer_result_contract():
    owner_id, record_id, document_id = "synthetic-owner", "synthetic-record", "synthetic-document"
    rag_id = medical_rag_id(owner_id, record_id, document_id)

    class Repository:
        indexed_state = None

        def document(self, owner, document):
            assert (owner, document) == (owner_id, document_id)
            return {"record_id": record_id, "processing_status": "ready", "sha256": "synthetic-checksum",
                    "storage_key": "synthetic-key", "file_type": "txt", "original_filename": "synthetic.txt",
                    "extracted_char_count": 0}

        def document_index(self, *_args):
            return self.indexed_state

        def medical_chunks_by_rag_id(self, *_args, **_kwargs):
            return []

        def medical_index_sections(self, *_args):
            return []

        def replace_document_chunks(self, owner, record, document, rag_document, checksum, chunks):
            assert (owner, record, document, rag_document, checksum) == (
                owner_id, record_id, document_id, rag_id, "synthetic-checksum")
            assert chunks and chunks[0]["chunk_text"] == "synthetic source text"

        def set_index_by_rag_id(self, owner, rag_document, status, progress, error=None):
            assert (owner, rag_document, status, progress, error) == (owner_id, rag_id, "queued", 0, None)

    class Indexer:
        async def index_now(self, owner, rag_document, *, force):
            assert (owner, rag_document, force) == (owner_id, rag_id, True)
            return {"document_id": rag_id, "job_id": "synthetic-job", "status": "queued"}

    class Storage:
        def path_for_key(self, key):
            assert key == "synthetic-key"
            return "synthetic-path"

    repository = Repository()
    service = MedicalIndexingService(repository, Storage(), Indexer(), max_pages=2, max_chars=1000)  # type: ignore[arg-type]
    service.extractor.extract = lambda *_args: SimpleNamespace(sections=[{
        "text": "synthetic source text", "page_number": 1, "heading": "Synthetic report",
    }])

    result = await service.prepare_and_enqueue(owner_id, record_id, document_id)

    assert result == {"document_id": document_id, "job_id": "synthetic-job", "status": "queued", "progress": 0}


@pytest.mark.asyncio
async def test_medical_indexing_reuses_complete_persisted_extraction_evidence():
    owner_id, record_id, document_id = "synthetic-owner", "synthetic-record", "synthetic-document"
    rag_id = medical_rag_id(owner_id, record_id, document_id)
    source_text = "Synthetic report: sodium 140 mmol/L"

    class Repository:
        def document(self, *_args):
            return {"record_id": record_id, "processing_status": "ready", "sha256": "synthetic-checksum",
                    "storage_key": "synthetic-key", "file_type": "pdf", "original_filename": "synthetic.pdf",
                    "extracted_char_count": len(source_text)}

        def document_index(self, *_args):
            return None

        def medical_chunks_by_rag_id(self, *_args, **_kwargs):
            return []

        def medical_index_sections(self, owner, record, document):
            assert (owner, record, document) == (owner_id, record_id, document_id)
            return [{"text": source_text, "page_number": 1, "heading": "Synthetic report"}]

        def replace_document_chunks(self, owner, record, document, rag_document, checksum, chunks):
            assert (owner, record, document, rag_document, checksum) == (owner_id, record_id, document_id, rag_id, "synthetic-checksum")
            assert chunks[0]["chunk_text"] == source_text

        def set_index_by_rag_id(self, owner, rag_document, status, progress, error=None):
            assert (owner, rag_document, status, progress, error) == (owner_id, rag_id, "queued", 0, None)

    class Indexer:
        async def index_now(self, *_args, **_kwargs):
            return {"document_id": rag_id, "job_id": "synthetic-job", "status": "queued"}

    class Storage:
        def path_for_key(self, _key):
            raise AssertionError("Complete persisted evidence should be reused without reopening the source file")

    service = MedicalIndexingService(Repository(), Storage(), Indexer(), max_pages=2, max_chars=1000)  # type: ignore[arg-type]
    service.extractor.extract = lambda *_args: (_ for _ in ()).throw(AssertionError("No extraction pass expected"))
    result = await service.prepare_and_enqueue(owner_id, record_id, document_id)
    assert result["status"] == "queued"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("projection", "expected_ready"),
    [
        ({"status": "ready", "source_checksum": "synthetic-checksum", "chunk_count": 2,
          "embedding_count": 2, "index_model_version_id": 7, "current_model_embedding_count": 2}, True),
        (None, False),
        ({"status": "ready", "source_checksum": "synthetic-checksum", "chunk_count": 2,
          "embedding_count": 2, "index_model_version_id": 6, "current_model_embedding_count": 0}, False),
        ({"status": "ready", "source_checksum": "synthetic-checksum", "chunk_count": 2,
          "embedding_count": 1, "index_model_version_id": 7, "current_model_embedding_count": 1}, False),
        ({"status": "ready", "source_checksum": "synthetic-checksum", "chunk_count": 1,
          "embedding_count": 1, "index_model_version_id": 7, "current_model_embedding_count": 1}, False),
        ({"status": "ready", "source_checksum": "stale-checksum", "chunk_count": 2,
          "embedding_count": 2, "index_model_version_id": 7, "current_model_embedding_count": 2}, False),
    ],
)
async def test_medical_persisted_readiness_requires_complete_current_owner_projection(projection, expected_ready):
    from app.rag.database import current_owner_id

    owner_id, record_id, document_id = "synthetic-owner", "synthetic-record", "synthetic-document"
    rag_id = medical_rag_id(owner_id, record_id, document_id)

    class Repository:
        async def states(self, document_ids, model_version_id):
            assert current_owner_id.get() == owner_id
            assert document_ids == [rag_id]
            assert model_version_id == 7
            return {rag_id: projection} if projection is not None else {}

    class Indexer:
        model_version_id = 7
        repository = Repository()

    service = MedicalIndexingService(None, None, Indexer(), max_pages=2, max_chars=1000)  # type: ignore[arg-type]
    local = [{"owner_id": owner_id, "record_id": record_id, "document_id": document_id,
              "sha256": "synthetic-checksum", "index_source_checksum": "synthetic-checksum",
              "index_status": "ready", "index_chunk_count": 2}]

    state = (await service.persisted_states(owner_id, local))[rag_id]

    assert state["ready"] is expected_ready


@pytest.mark.asyncio
@pytest.mark.parametrize("pending_status", ["queued", "indexing"])
async def test_missing_vector_row_preserves_local_pending_status_for_workspace_refresh(pending_status):
    owner_id, record_id, document_id = "synthetic-owner", "synthetic-record", "synthetic-document"
    rag_id = medical_rag_id(owner_id, record_id, document_id)

    class VectorRepository:
        async def states(self, document_ids, model_version_id):
            assert document_ids == [rag_id] and model_version_id == 7
            return {}

    class Indexer:
        model_version_id = 7
        repository = VectorRepository()

    service = MedicalIndexingService(None, None, Indexer(), max_pages=2, max_chars=1000)  # type: ignore[arg-type]
    local = [{"record_id": record_id, "document_id": document_id, "sha256": "a" * 64,
              "index_source_checksum": "a" * 64, "index_status": pending_status, "index_chunk_count": 1}]

    state = (await service.persisted_states(owner_id, local))[rag_id]

    assert state["status"] == pending_status
    assert state["ready"] is False


@pytest.mark.asyncio
async def test_retry_rebuilds_missing_postgres_projection_without_reextracting_or_replacing_local_chunks():
    owner_id, record_id, document_id = "synthetic-owner", "synthetic-record", "synthetic-document"
    rag_id = medical_rag_id(owner_id, record_id, document_id)
    source_chunk = {"chunk_id": "synthetic-chunk", "ordinal": 0, "chunk_text": "Synthetic evidence",
                    "page_number": 1, "section_heading": "Report", "source_label": "Report"}

    class Repository:
        def document(self, *_args):
            return {"record_id": record_id, "processing_status": "ready", "sha256": "synthetic-checksum",
                    "storage_key": "synthetic-key", "file_type": "txt", "original_filename": "synthetic.txt",
                    "extracted_char_count": 18}

        def document_index(self, *_args):
            return {"status": "ready", "source_checksum": "synthetic-checksum", "chunk_count": 1}

        def medical_chunks_by_rag_id(self, *_args, **_kwargs):
            return [source_chunk]

        def medical_index_sections(self, *_args):
            raise AssertionError("Existing extracted evidence must not be rebuilt during projection repair")

        def replace_document_chunks(self, *_args):
            raise AssertionError("A valid local chunk projection must not be replaced")

        def set_index_by_rag_id(self, owner, rag_document, status, progress, error=None):
            assert (owner, rag_document, status, progress, error) == (owner_id, rag_id, "queued", 0, None)

        def set_document_index(self, owner, record, document, rag_document, checksum, status, progress, error=None):
            assert (owner, record, document, rag_document, checksum, status, progress, error) == (
                owner_id, record_id, document_id, rag_id, "synthetic-checksum", "queued", 0, None)

    class VectorRepository:
        async def states(self, document_ids, model_version_id):
            assert document_ids == [rag_id] and model_version_id == 7
            return {}

    class Indexer:
        model_version_id = 7
        repository = VectorRepository()

        async def index_now(self, owner, document, *, force):
            assert (owner, document, force) == (owner_id, rag_id, True)
            return {"document_id": rag_id, "job_id": "synthetic-repair-job", "status": "queued"}

    class Storage:
        def path_for_key(self, _key):
            raise AssertionError("Persisted extracted chunks should be reused")

    service = MedicalIndexingService(Repository(), Storage(), Indexer(), max_pages=2, max_chars=1000)  # type: ignore[arg-type]
    first_result = await service.prepare_and_enqueue(owner_id, record_id, document_id)
    second_result = await service.prepare_and_enqueue(owner_id, record_id, document_id)

    assert first_result["status"] == second_result["status"] == "queued"
    assert first_result["job_id"] == second_result["job_id"] == "synthetic-repair-job"


@pytest.mark.asyncio
async def test_recovery_considers_sqlite_ready_rows_and_only_reindexes_inconsistent_projection():
    owner_id, record_id = "synthetic-owner", "synthetic-record"
    missing_document, valid_document = "synthetic-missing", "synthetic-valid"
    missing_rag_id = medical_rag_id(owner_id, record_id, missing_document)
    valid_rag_id = medical_rag_id(owner_id, record_id, valid_document)
    queued: list[str] = []

    class Repository:
        def recovery_candidates(self, limit):
            assert limit <= 100
            return [
                {"owner_id": owner_id, "record_id": record_id, "document_id": missing_document,
                 "sha256": "synthetic-checksum", "index_source_checksum": "synthetic-checksum",
                 "index_status": "ready", "index_chunk_count": 1},
                {"owner_id": owner_id, "record_id": record_id, "document_id": valid_document,
                 "sha256": "synthetic-checksum", "index_source_checksum": "synthetic-checksum",
                 "index_status": "ready", "index_chunk_count": 1},
            ]

        def document(self, owner, document):
            assert owner == owner_id
            return {"record_id": record_id, "processing_status": "ready", "sha256": "synthetic-checksum",
                    "storage_key": "synthetic-key", "file_type": "txt", "original_filename": "synthetic.txt",
                    "extracted_char_count": 18}

        def document_index(self, _owner, _record, document):
            return {"status": "ready", "source_checksum": "synthetic-checksum", "chunk_count": 1}

        def medical_chunks_by_rag_id(self, _owner, rag_document, **_kwargs):
            return [{"chunk_id": f"chunk-{rag_document}", "ordinal": 0, "chunk_text": "Synthetic evidence"}]

        def set_index_by_rag_id(self, _owner, rag_document, status, _progress, _error=None):
            if status == "queued":
                queued.append(rag_document)

        def set_document_index(self, _owner, _record, document, rag_document, _checksum, status, _progress, _error=None):
            assert document in {missing_document, valid_document}
            if status == "queued":
                assert rag_document == medical_rag_id(owner_id, record_id, document)

    class VectorRepository:
        async def states(self, documents, model_version_id):
            assert set(documents) == {missing_rag_id, valid_rag_id}
            assert model_version_id == 7
            states = {}
            for document in documents:
                state = await self.state(document)
                if state is not None:
                    states[document] = state
            return states

        async def state(self, document):
            if document == valid_rag_id:
                return {"status": "ready", "source_checksum": "synthetic-checksum", "chunk_count": 1,
                        "embedding_count": 1, "index_model_version_id": 7, "current_model_embedding_count": 1}
            return None

    class Indexer:
        ready = True
        model_version_id = 7
        repository = VectorRepository()

        async def index_now(self, owner, document, *, force):
            assert owner == owner_id and force is True
            return {"document_id": document, "job_id": "synthetic-recovery-job", "status": "queued"}

    service = MedicalIndexingService(Repository(), None, Indexer(), max_pages=2, max_chars=1000)  # type: ignore[arg-type]
    recovered = await service.recover_ready_documents()

    assert recovered == 1
    assert queued == [missing_rag_id]
    assert valid_rag_id not in queued


@pytest.mark.asyncio
async def test_projection_readiness_fails_closed_when_postgres_is_unavailable():
    owner_id, record_id, document_id = "synthetic-owner", "synthetic-record", "synthetic-document"
    rag_id = medical_rag_id(owner_id, record_id, document_id)

    class Repository:
        async def states(self, _document_ids, _model_version_id):
            raise ConnectionError("synthetic PostgreSQL unavailable")

    class Indexer:
        model_version_id = 7
        repository = Repository()

    service = MedicalIndexingService(None, None, Indexer(), max_pages=2, max_chars=1000)  # type: ignore[arg-type]
    local = [{"owner_id": owner_id, "record_id": record_id, "document_id": document_id,
              "sha256": "synthetic-checksum", "index_source_checksum": "synthetic-checksum",
              "index_status": "ready", "index_chunk_count": 1}]

    with pytest.raises(ConnectionError, match="synthetic PostgreSQL unavailable"):
        await service.persisted_states(owner_id, local)

    assert rag_id


@pytest.mark.asyncio
async def test_embedding_startup_unavailable_projection_has_complete_workspace_shape():
    owner_id, record_id, document_id = "synthetic-owner", "synthetic-record", "synthetic-document"
    rag_id = medical_rag_id(owner_id, record_id, document_id)

    class Indexer:
        model_version_id = None
        error_code = "embedding_provider_unavailable"

    service = MedicalIndexingService(None, None, Indexer(), max_pages=2, max_chars=1000)  # type: ignore[arg-type]
    states = await service.persisted_states(owner_id, [{"record_id": record_id, "document_id": document_id}])

    assert states[rag_id] == {
        "status": "unavailable", "ready": False, "progress": None,
        "chunk_count": 0, "embedding_count": 0, "error_code": "embedding_provider_unavailable",
    }


@pytest.mark.asyncio
async def test_foreign_owner_retry_is_denied_before_vector_lookup():
    class Repository:
        def document(self, owner, _document):
            assert owner == "other-synthetic-owner"
            return None

    class Indexer:
        model_version_id = 7
        repository = SimpleNamespace(states=lambda *_args: pytest.fail("Vector lookup must not run for a foreign owner"))

    service = MedicalIndexingService(Repository(), None, Indexer(), max_pages=2, max_chars=1000)  # type: ignore[arg-type]
    with pytest.raises(RagError) as error:
        await service.prepare_and_enqueue("other-synthetic-owner", "synthetic-record", "synthetic-document")
    assert getattr(error.value, "status_code", None) == 404


def test_recovery_scheduler_rotates_through_more_than_100_owners_after_restart(tmp_path):
    repository = _medical_repository(tmp_path)
    owners = [f"synthetic-owner-{index:03d}" for index in range(105)]
    for index, owner_id in enumerate(owners):
        document_id = f"synthetic-document-{index:03d}"
        repository.create_upload(owner_id=owner_id, record_id=f"record-{index:03d}", document={
            "document_id": document_id, "original_filename": "synthetic.txt", "file_type": "txt",
            "file_size": 1, "sha256": f"{index:064x}", "storage_key": f"synthetic/{index}.txt",
        })
        repository.set_document_status(owner_id, document_id, "ready")
    with repository.connect() as db:
        db.execute("UPDATE medical_documents SET uploaded_at='2026-01-01T00:00:00+00:00'")

    first = repository.recovery_candidates(1000)
    restarted = MedicalRepository(repository.database_path)
    second = restarted.recovery_candidates(1000)
    restarted_again = MedicalRepository(repository.database_path)
    third = restarted_again.recovery_candidates(1000)

    assert len(first) == len(second) == len(third) == 100
    assert [row["owner_id"] for row in first] == owners[:100]
    assert second[0]["owner_id"] == owners[100]
    assert {row["owner_id"] for row in first + second + third} == set(owners)
    assert all(row["index_status"] is None for row in first + second + third)


def test_recovery_scheduler_pages_over_100_documents_for_one_owner_and_survives_interruption(tmp_path):
    repository = _medical_repository(tmp_path)
    owner_id = "synthetic-many-documents-owner"
    document_ids = [f"synthetic-document-{index:03d}" for index in range(205)]
    for index, document_id in enumerate(document_ids):
        repository.create_upload(owner_id=owner_id, record_id="synthetic-record", document={
            "document_id": document_id, "original_filename": f"synthetic-{index}.txt", "file_type": "txt",
            "file_size": 1, "sha256": f"{index:064x}", "storage_key": f"synthetic/{index}.txt",
        })
        repository.set_document_status(owner_id, document_id, "ready")
    with repository.connect() as db:
        db.execute("UPDATE medical_documents SET uploaded_at='2026-01-01T00:00:00+00:00'")

    interrupted_before_validation = repository.recovery_candidates(1)
    after_restart = MedicalRepository(repository.database_path).recovery_candidates(100)
    after_second_restart = MedicalRepository(repository.database_path).recovery_candidates(100)

    assert len(interrupted_before_validation) == 1
    assert len(after_restart) == len(after_second_restart) == 100
    assert interrupted_before_validation[0]["document_id"] == document_ids[0]
    assert [row["document_id"] for row in after_restart] == document_ids[1:101]
    assert [row["document_id"] for row in after_second_restart] == document_ids[101:201]
    assert len({row["document_id"] for row in interrupted_before_validation + after_restart + after_second_restart}) == 201


def test_recovery_scheduler_tied_timestamps_are_stable_and_deleted_cursor_targets_wrap_safely(tmp_path):
    repository = _medical_repository(tmp_path)
    owner_id = "synthetic-tie-owner"
    document_ids = ["document-d", "document-a", "document-c", "document-b"]
    for index, document_id in enumerate(document_ids):
        repository.create_upload(owner_id=owner_id, record_id="synthetic-record", document={
            "document_id": document_id, "original_filename": "synthetic.txt", "file_type": "txt",
            "file_size": 1, "sha256": f"{index:064x}", "storage_key": f"synthetic/{index}.txt",
        })
        repository.set_document_status(owner_id, document_id, "ready")
    with repository.connect() as db:
        db.execute("UPDATE medical_documents SET uploaded_at='2026-01-01T00:00:00+00:00'")

    first = repository.recovery_candidates(1)
    deleted_id = first[0]["document_id"]
    assert repository.delete_document(owner_id, deleted_id) is not None
    remaining = MedicalRepository(repository.database_path).recovery_candidates(100)

    assert deleted_id == "document-a"
    assert [row["document_id"] for row in remaining] == ["document-b", "document-c", "document-d"]
    with repository.connect() as db:
        assert db.execute("SELECT last_document_id FROM medical_recovery_owner_cursors WHERE owner_id=?",
                          (owner_id,)).fetchone()[0] == "document-d"
    for remaining_id in ("document-b", "document-c", "document-d"):
        assert repository.delete_document(owner_id, remaining_id) is not None
    with repository.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM medical_recovery_owner_cursors WHERE owner_id=?",
                          (owner_id,)).fetchone()[0] == 0


def test_recovery_scheduler_skips_owner_removed_between_runs(tmp_path):
    repository = _medical_repository(tmp_path)
    for owner_id in ("synthetic-owner-a", "synthetic-owner-b"):
        document_id = f"{owner_id}-document"
        repository.create_upload(owner_id=owner_id, record_id=f"{owner_id}-record", document={
            "document_id": document_id, "original_filename": "synthetic.txt", "file_type": "txt",
            "file_size": 1, "sha256": "a" * 64, "storage_key": f"synthetic/{document_id}.txt",
        })
        repository.set_document_status(owner_id, document_id, "ready")

    first_run = repository.recovery_candidates(1)
    assert [(row["owner_id"], row["document_id"]) for row in first_run] == [
        ("synthetic-owner-a", "synthetic-owner-a-document")
    ]
    assert repository.delete_document("synthetic-owner-a", "synthetic-owner-a-document") is not None

    after_restart = MedicalRepository(repository.database_path).recovery_candidates(100)

    assert [(row["owner_id"], row["document_id"]) for row in after_restart] == [
        ("synthetic-owner-b", "synthetic-owner-b-document")
    ]
    with repository.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM medical_recovery_owner_cursors WHERE owner_id=?",
                          ("synthetic-owner-a",)).fetchone()[0] == 0


@pytest.mark.asyncio
async def test_recovery_failing_owner_cannot_monopolize_global_candidate_batch(tmp_path):
    from app.rag.database import current_owner_id

    app = create_app(make_test_settings(data_dir=tmp_path / "isolated-runtime", medical_ingestion_enabled=True))
    calls: list[tuple[str | None, int]] = []
    owner_a, owner_b = "synthetic-owner-a", "synthetic-owner-b"
    async with app.router.lifespan_context(app):
        repository = app.state.medical_repository
        for index in range(100):
            document_id = f"owner-a-{index:03d}"
            repository.create_upload(owner_id=owner_a, record_id="record-a", document={
                "document_id": document_id, "original_filename": f"synthetic-{index}.txt", "file_type": "txt",
                "file_size": 1, "sha256": f"{index:064x}", "storage_key": f"synthetic/a/{document_id}.txt",
            })
            repository.set_document_status(owner_a, document_id, "ready")
            if index == 0:
                repository.set_document_index(owner_a, "record-a", document_id,
                                              medical_rag_id(owner_a, "record-a", document_id),
                                              f"{index:064x}", "ready", 100)

        document_id = "owner-b-document"
        checksum = "b" * 64
        repository.create_upload(owner_id=owner_b, record_id="record-b", document={
            "document_id": document_id, "original_filename": "synthetic-b.txt", "file_type": "txt",
            "file_size": 1, "sha256": checksum, "storage_key": "synthetic/b/document.txt",
        })
        repository.set_document_status(owner_b, document_id, "ready")
        rag_id = medical_rag_id(owner_b, "record-b", document_id)
        repository.replace_document_chunks(owner_b, "record-b", document_id, rag_id, checksum, [{
            "chunk_id": "synthetic-b-chunk", "ordinal": 0, "content_hash": "c" * 64,
            "chunk_text": "Synthetic evidence", "page_number": 1,
            "section_heading": "Synthetic report", "source_label": "Synthetic report",
        }])
        repository.set_index_by_rag_id(owner_b, rag_id, "ready", 100)

        class VectorRepository:
            async def states(self, document_ids, model_version_id):
                owner = current_owner_id.get()
                calls.append((owner, len(document_ids)))
                assert model_version_id == 7
                if owner == owner_a:
                    raise ConnectionError("synthetic PostgreSQL outage for owner A")
                assert owner == owner_b and document_ids == [rag_id]
                return {rag_id: {"status": "ready", "source_checksum": checksum,
                    "chunk_count": 1, "embedding_count": 1, "index_model_version_id": 7,
                    "current_model_embedding_count": 1}}

        class Indexer:
            ready = True
            model_version_id = 7
            repository = VectorRepository()
            indexed: list[str] = []

            async def index_now(self, _owner, document, *, force):
                self.indexed.append(document)
                return {"document_id": document, "job_id": "synthetic-job", "status": "queued"}

        indexer = Indexer()
        service = MedicalIndexingService(repository, None, indexer, max_pages=2, max_chars=1000)
        first_recovered = await service.recover_ready_documents()
        first_run_calls = list(calls)
        restarted_service = MedicalIndexingService(repository, None, indexer, max_pages=2, max_chars=1000)
        second_recovered = await restarted_service.recover_ready_documents()

        assert first_run_calls == [(owner_a, 99), (owner_b, 1)]
        assert calls == [(owner_a, 99), (owner_b, 1), (owner_b, 1), (owner_a, 99)]
        assert first_recovered == second_recovered == 0
        assert not indexer.indexed
        assert repository.document_index(owner_b, "record-b", document_id)["status"] == "ready"
        failed_owner_projection = repository.document_index(owner_a, "record-a", "owner-a-000")
        assert failed_owner_projection["status"] == "ready"
        assert failed_owner_projection["source_checksum"] == "0" * 64
        with repository.connect() as db:
            assert db.execute("SELECT last_document_id FROM medical_recovery_owner_cursors WHERE owner_id=?",
                              (owner_a,)).fetchone()[0] == "owner-a-097"
            assert db.execute("SELECT last_document_id FROM medical_recovery_owner_cursors WHERE owner_id=?",
                              (owner_b,)).fetchone()[0] == document_id


@pytest.mark.asyncio
async def test_owner_scoped_record_creation_archive_upload_dedup_and_workspace_index(tmp_path):
    app = create_app(make_test_settings(data_dir=tmp_path / "isolated-runtime", medical_ingestion_enabled=True))
    async with app.router.lifespan_context(app):
        clients = [httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") for _ in range(2)]
        try:
            headers = []
            for index, client in enumerate(clients):
                base = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
                registered = await client.post("/api/auth/register", headers=base,
                    json={"username": f"synthetic-workspace-{index}", "password": "synthetic-password-123"})
                assert registered.status_code == 200
                headers.append({**base, "X-DocuMind-CSRF": registered.json()["csrf_token"]})

            created = await clients[0].post("/api/medical/records", headers=headers[0])
            assert created.status_code == 201
            record_id = created.json()["record"]["record_id"]
            content = b"Synthetic visit summary\nFollow-up information retained as source text only."
            upload = await clients[0].post("/api/medical/documents/archive-upload", headers=headers[0],
                data={"record_id": record_id, "category": "visit_note"},
                files={"file": ("synthetic-visit-summary.txt", content, "text/plain")})
            assert upload.status_code == 201
            document_id = upload.json()["document"]["document_id"]

            workspace = await clients[0].get("/api/medical/documents/workspace", headers=headers[0], params={"record_id": record_id})
            assert workspace.status_code == 200
            assert len(workspace.json()["documents"]) == 1
            item = workspace.json()["documents"][0]
            assert item["document_id"] == document_id and item["record_id"] == record_id
            assert item["classification"] == "visit_note" and item["processing_status"] == "ready"
            assert item["file_type"] == "txt" and item["file_size"] == len(content)
            assert item["saved"] is True and item["extracted"] is True
            assert item["classification_needed"] is False and item["needs_review"] is True
            assert item["indexed"] is False and item["available_to_ask_ai"] is False
            report_id = item["report_id"]
            report = await clients[0].get(f"/api/medical/reports/{report_id}", headers=headers[0])
            assert report.status_code == 200 and report.json()["observations"] == []
            assert report.json()["model_calls"] == 0
            assert "Follow-up information" in report.json()["evidence"][0]["original_extracted_text"]

            duplicate = await clients[0].post("/api/medical/documents/archive-upload", headers=headers[0],
                data={"record_id": record_id, "category": "visit_note"},
                files={"file": ("same-content.txt", content, "text/plain")})
            assert duplicate.status_code == 409
            hidden = await clients[1].get("/api/medical/documents/workspace", headers=headers[1])
            assert hidden.status_code == 200 and hidden.json()["documents"] == []
            denied = await clients[1].post("/api/medical/documents/archive-upload", headers=headers[1],
                data={"record_id": record_id, "category": "visit_note"},
                files={"file": ("other-owner.txt", b"Synthetic private summary", "text/plain")})
            assert denied.status_code == 404
        finally:
            for client in clients:
                await client.aclose()


@pytest.mark.asyncio
async def test_supported_labelled_laboratory_document_skips_runtime_calls(tmp_path):
    settings = make_test_settings(data_dir=tmp_path / "isolated-runtime", medical_ingestion_enabled=True)

    class RuntimeMustNotRun:
        async def stream(self, *_args, **_kwargs):
            raise AssertionError("Deterministic labelled source must not call Ollama")

    service = MedicalProcessingService(settings, MedicalRepository(tmp_path / "unused.sqlite3"), None,
        RuntimeMustNotRun(), None)  # type: ignore[arg-type]
    chunks = [{"source_ref": "page-1", "text": "Laboratory report\nReport date: 2026-05-12\nSodium: 150 mmol/L (Reference range: 135-145 mmol/L)",
               "page_number": 1, "section_heading": "Laboratory report", "table_heading": None}]
    _report, observations, telemetry = await service._execute(SimpleNamespace(), chunks, "synthetic-owner", "synthetic-document")
    assert len(observations) == 1
    assert observations[0]["values"]["numeric_value"] == "150"
    assert observations[0]["values"]["comparison_outcome"] == "above_supplied_range"
    assert telemetry["model_calls"] == 0 and telemetry["output_tokens"] is None


@pytest.mark.asyncio
async def test_patient_understanding_is_fresh_deterministic_and_record_scoped(tmp_path):
    class OllamaUnavailable:
        async def stream(self, *_args, **_kwargs):
            raise AssertionError("The deterministic Medical workflow must not require Ollama")

        async def close(self):
            return None

    app = create_app(make_test_settings(data_dir=tmp_path / "isolated-runtime", medical_ingestion_enabled=True), provider=OllamaUnavailable())  # type: ignore[arg-type]
    async with app.router.lifespan_context(app):
        clients = [httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") for _ in range(2)]
        try:
            headers = []
            for index, client in enumerate(clients):
                base = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": app.state.runtime_id}
                registered = await client.post("/api/auth/register", headers=base,
                    json={"username": f"synthetic-understanding-{index}", "password": "synthetic-password-123"})
                assert registered.status_code == 200
                headers.append({**base, "X-DocuMind-CSRF": registered.json()["csrf_token"]})

            created = await clients[0].post("/api/medical/records", headers=headers[0])
            record_id = created.json()["record"]["record_id"]
            content = b"Synthetic discharge summary\nFollow-up date is not provided."
            upload = await clients[0].post("/api/medical/documents/archive-upload", headers=headers[0],
                data={"record_id": record_id, "category": "discharge_summary"},
                files={"file": ("synthetic-summary.txt", content, "text/plain")})
            assert upload.status_code == 201

            summary = await clients[0].get(f"/api/medical/records/{record_id}/understanding", headers=headers[0])
            assert summary.status_code == 200
            payload = summary.json()["understanding"]
            assert payload["summary_method"] == "deterministic_persisted_records_no_model"
            assert payload["model_calls"] == 0
            assert payload["documents"][0]["classification"] == "discharge_summary"
            assert payload["source_references"][0]["filename"] == "synthetic-summary.txt"
            assert len(payload["source_references"]) == 1
            assert len({item["source_document_id"] for item in payload["source_references"]}) == 1
            assert payload["laboratory_findings"] == []
            assert payload["medicines_recorded_in_reviewed_prescriptions"] == []

            other_owner = await clients[1].get(f"/api/medical/records/{record_id}/understanding", headers=headers[1])
            assert other_owner.status_code == 404
            deleted = await clients[0].delete(f"/api/medical/documents/{upload.json()['document']['document_id']}", headers=headers[0])
            assert deleted.status_code == 202
            assert deleted.json() == {"status": "pending", "error_code": "projection_cleanup_pending"}
            pending = await clients[0].get("/api/medical/documents/workspace", headers=headers[0])
            pending_document = next(item for item in pending.json()["documents"]
                                    if item["document_id"] == upload.json()["document"]["document_id"])
            assert pending_document["deletion_state"] == "pending"
            assert pending_document["available_to_ask_ai"] is False
            refreshed = await clients[0].get(f"/api/medical/records/{record_id}/understanding", headers=headers[0])
            assert refreshed.status_code == 200
            assert refreshed.json()["understanding"]["documents"] == []
        finally:
            for client in clients:
                await client.aclose()
