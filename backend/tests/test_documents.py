from pathlib import Path
from io import BytesIO
import zipfile

import pytest
from fastapi import UploadFile

from app.documents.chunking import chunk_sections, estimate_tokens
from app.documents.errors import DocumentError
from app.documents.extraction import DocumentExtractionService
from app.documents.repository import DocumentRepository
from app.documents.service import DocumentProcessingJobService, DocumentService
from app.documents.storage import FileStorageService
from runtime_test_helpers import TEST_OWNER_ID, make_test_settings


def test_txt_extraction_keeps_paragraph_boundaries_and_source_offsets(tmp_path: Path) -> None:
    path = tmp_path / "notes.txt"
    path.write_text("Alpha paragraph.\n\nBeta paragraph.", encoding="utf-8")
    result = DocumentExtractionService(20, 1000).extract(path, "txt")
    assert [section["text"] for section in result.sections] == ["Alpha paragraph.", "Beta paragraph."]
    assert result.sections[1]["start_char"] == 18


def test_chunking_is_bounded_and_preserves_heading(tmp_path: Path) -> None:
    sections = [{"text": "word " * 800, "start_char": 0, "end_char": 4000, "heading": "Chapter 1", "page_number": 1}]
    chunks = chunk_sections("12345678123456781234567812345678", sections, 64, 8)
    assert len(chunks) > 1
    assert all(item["estimated_tokens"] <= 64 for item in chunks)
    assert all(item["heading"] == "Chapter 1" for item in chunks)
    assert len({item["id"] for item in chunks}) == len(chunks)
    assert estimate_tokens(chunks[0]["text"]) > 0


@pytest.mark.asyncio
async def test_upload_validation_rejects_mismatched_signature(tmp_path: Path) -> None:
    settings = make_test_settings(data_dir=tmp_path)
    storage = FileStorageService(settings, 1024, 10)
    storage.initialize()
    upload = UploadFile(filename="fake.pdf", file=BytesIO(b"not a pdf"))
    with pytest.raises(DocumentError, match="content does not match"):
        await storage.store_upload(upload, TEST_OWNER_ID)
    assert list(storage.temp_root.iterdir()) == []


@pytest.mark.parametrize(("filename", "content", "max_size", "expected_code"), [
    ("fixture.exe", b"synthetic", 1024, "unsupported_file_type"),
    ("empty.txt", b"", 1024, "empty_file"),
    ("large.txt", b"x" * 1025, 1024, "file_too_large"),
    ("invalid-utf8.txt", b"\xff\xfe", 1024, "invalid_text_encoding"),
    ("broken.pdf", b"%PDF-1.7\nnot a complete PDF", 1024, "malformed_document"),
])
async def test_upload_rejects_common_invalid_files(tmp_path: Path, filename: str, content: bytes, max_size: int, expected_code: str) -> None:
    storage = FileStorageService(make_test_settings(data_dir=tmp_path), max_size, 10)
    storage.initialize()
    with pytest.raises(DocumentError) as error:
        await storage.store_upload(UploadFile(filename=filename, file=BytesIO(content)), TEST_OWNER_ID)
    assert error.value.code == expected_code
    assert list(storage.temp_root.iterdir()) == []
    assert list(storage.root.iterdir()) == []


@pytest.mark.asyncio
async def test_docx_upload_rejects_archive_path_traversal(tmp_path: Path) -> None:
    storage = FileStorageService(make_test_settings(data_dir=tmp_path), 16_384, 10)
    storage.initialize()
    archive_bytes = BytesIO()
    with zipfile.ZipFile(archive_bytes, "w") as archive:
        archive.writestr("[Content_Types].xml", "synthetic")
        archive.writestr("word/document.xml", "<document />")
        archive.writestr("../outside.txt", "must never be extracted")
    with pytest.raises(DocumentError) as error:
        await storage.store_upload(UploadFile(filename="unsafe.docx", file=BytesIO(archive_bytes.getvalue())), TEST_OWNER_ID)
    assert error.value.code == "unsafe_archive"
    assert list(storage.temp_root.iterdir()) == []


@pytest.mark.asyncio
async def test_duplicate_upload_is_rejected_without_leaking_temp_files(tmp_path: Path) -> None:
    repository = DocumentRepository(tmp_path / "documents.sqlite3")
    repository.initialize()
    settings = make_test_settings(data_dir=tmp_path)
    storage = FileStorageService(settings, 1024, 10)
    storage.initialize()
    service = DocumentService(make_test_settings(data_dir=tmp_path, max_document_size_bytes=1024), repository, storage)
    first = await service.upload(UploadFile(filename="first.txt", file=BytesIO(b"synthetic duplicate test")), TEST_OWNER_ID)
    with pytest.raises(DocumentError) as error:
        await service.upload(UploadFile(filename="second.txt", file=BytesIO(b"synthetic duplicate test")), TEST_OWNER_ID)
    assert error.value.code == "duplicate_document"
    assert repository.get_document(TEST_OWNER_ID, first["document"].id) is not None
    assert len(list(storage.root.iterdir())) == 1
    assert list(storage.temp_root.iterdir()) == []


@pytest.mark.asyncio
async def test_document_storage_and_duplicate_detection_are_owner_scoped(tmp_path: Path) -> None:
    repository = DocumentRepository(tmp_path / "documents.sqlite3")
    repository.initialize()
    settings = make_test_settings(data_dir=tmp_path)
    storage = FileStorageService(settings, 1024, 10)
    storage.initialize()
    service = DocumentService(settings, repository, storage)
    owner_a = "00000000-0000-4000-8000-000000000101"
    owner_b = "00000000-0000-4000-8000-000000000102"
    first = await service.upload(UploadFile(filename="same.txt", file=BytesIO(b"identical synthetic file")), owner_a)
    second = await service.upload(UploadFile(filename="same.txt", file=BytesIO(b"identical synthetic file")), owner_b)
    assert first["document"].id != second["document"].id
    assert repository.get_document(owner_b, first["document"].id) is None
    assert repository.get_document(owner_a, second["document"].id) is None
    assert repository.list_documents(owner_a, "", None, 0, 10)[1] == 1
    assert repository.list_documents(owner_b, "", None, 0, 10)[1] == 1
    assert repository.get_storage_key(owner_a, first["document"].id).startswith(owner_a + "/")
    assert repository.get_storage_key(owner_b, second["document"].id).startswith(owner_b + "/")


@pytest.mark.asyncio
async def test_processing_upload_automatically_extracts_chunks_and_starts_indexing(tmp_path: Path) -> None:
    settings = make_test_settings(data_dir=tmp_path, max_document_size_bytes=1024)
    repository = DocumentRepository(tmp_path / "documents.sqlite3")
    repository.initialize()
    storage = FileStorageService(settings, 1024, 10)
    storage.initialize()

    class FakeIndexer:
        calls = 0

        async def index_now(self, owner_id: str, document_id: str) -> dict[str, object]:
            self.calls += 1
            return {"document_id": document_id, "status": "ready", "job_id": None}

    indexer = FakeIndexer()
    processing = DocumentProcessingJobService(settings, repository, storage, object(), indexer)  # type: ignore[arg-type]
    uploaded = await processing.documents.upload(UploadFile(filename="automatic-fixture.txt", file=BytesIO(b"Synthetic fact: indexing follows extraction automatically.")), TEST_OWNER_ID)
    await processing._process(TEST_OWNER_ID, uploaded["job_id"], uploaded["document"].id)

    record = repository.get_document(TEST_OWNER_ID, uploaded["document"].id)
    chunks, total = repository.get_chunks(TEST_OWNER_ID, uploaded["document"].id, 0, 10)
    assert record.processing_status == "ready"
    assert record.extraction_status == "ready"
    assert total > 0 and chunks
    assert indexer.calls == 1


def test_repository_persists_document_status_and_cascades_delete(tmp_path: Path) -> None:
    repo = DocumentRepository(tmp_path / "docs.sqlite3")
    repo.initialize()
    record = repo.create_document({"id": "a" * 32, "owner_id": TEST_OWNER_ID, "job_id": "b" * 32, "original_filename": "report.txt", "file_type": "txt", "file_size": 4, "sha256": "d" * 64, "storage_key": f"{TEST_OWNER_ID}/{'a' * 32}.txt"})
    assert record.processing_status == "queued"
    assert repo.get_job(TEST_OWNER_ID, "b" * 32).status == "queued"
    repo.store_extraction(TEST_OWNER_ID, record.id, [{"id": "c" * 32, "document_id": record.id, "ordinal": 0, "kind": "text", "source_label": "Section 1", "text": "Synthetic extracted text", "page_number": None, "heading": None, "start_char": 0, "end_char": 24}], [{"id": "d" * 36, "document_id": record.id, "ordinal": 0, "text": "Synthetic extracted text", "estimated_tokens": 24, "page_number": None, "heading": None, "start_char": 0, "end_char": 24}], page_count=None, char_count=24, token_count=24, duration_ms=1, warnings=[], file_metadata={})
    assert repo.get_document(TEST_OWNER_ID, record.id).processing_status == "preparing"
    assert repo.get_document(TEST_OWNER_ID, record.id).extraction_status == "ready"
    assert repo.delete_document(TEST_OWNER_ID, "a" * 32) == f"{TEST_OWNER_ID}/{'a' * 32}.txt"
    assert repo.get_job(TEST_OWNER_ID, "b" * 32) is None


def test_existing_unassigned_document_rows_are_preserved_without_auto_assignment(tmp_path: Path) -> None:
    import sqlite3
    path = tmp_path / "legacy-documents.sqlite3"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE documents (
              id TEXT PRIMARY KEY, original_filename TEXT NOT NULL, file_type TEXT NOT NULL,
              file_size INTEGER NOT NULL, sha256 TEXT NOT NULL UNIQUE, storage_key TEXT NOT NULL UNIQUE,
              uploaded_at TEXT NOT NULL, processing_status TEXT NOT NULL, extraction_status TEXT NOT NULL,
              summary_status TEXT NOT NULL, page_count INTEGER, extracted_char_count INTEGER NOT NULL DEFAULT 0,
              estimated_token_count INTEGER NOT NULL DEFAULT 0, chunk_count INTEGER NOT NULL DEFAULT 0,
              processing_duration_ms INTEGER, extraction_warnings TEXT NOT NULL DEFAULT '[]',
              file_metadata TEXT NOT NULL DEFAULT '{}', last_error_code TEXT);
            CREATE TABLE document_sections (id TEXT PRIMARY KEY, document_id TEXT, ordinal INTEGER, kind TEXT, mode TEXT,
              source_label TEXT, text TEXT, page_number INTEGER, heading TEXT, start_char INTEGER, end_char INTEGER);
        """)
        db.execute("INSERT INTO documents(id,original_filename,file_type,file_size,sha256,storage_key,uploaded_at,processing_status,extraction_status,summary_status) VALUES(?,?,?,?,?,?,?,?,?,?)",
                   ("e" * 32, "legacy-synthetic.txt", "txt", 8, "f" * 64, f"{'e' * 32}.txt", "2026-01-01", "ready", "ready", "not_started"))
        db.execute("INSERT INTO document_sections VALUES(?,?,?,?,?,?,?,?,?,?,?)", ("g" * 32, "e" * 32, 0, "text", None, "Section 1", "synthetic legacy content", None, None, 0, 23))
    repo = DocumentRepository(path)
    repo.initialize()
    with repo._connect() as db:
        owner = db.execute("SELECT owner_id FROM documents WHERE id=?", ("e" * 32,)).fetchone()[0]
        section_owner = db.execute("SELECT owner_id FROM document_sections WHERE id=?", ("g" * 32,)).fetchone()[0]
    assert owner is None and section_owner is None
    assert repo.get_document(TEST_OWNER_ID, "e" * 32) is None
