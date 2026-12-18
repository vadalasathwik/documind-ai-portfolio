"""SQLite document metadata repository with foreign-key cleanup and bounded reads."""

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .schemas import DocumentMetadata, DocumentSection, DocumentChunk, DocumentSummary, JobStatus


def _now() -> str:
    return datetime.now(UTC).isoformat()


class DocumentRepository:
    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path

    def initialize(self) -> None:
        self.database_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.database_path.parent.chmod(0o700)
        with self._connect() as db:
            db.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT,
                    original_filename TEXT NOT NULL,
                    file_type TEXT NOT NULL,
                    file_size INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    storage_key TEXT NOT NULL UNIQUE,
                    uploaded_at TEXT NOT NULL,
                    processing_status TEXT NOT NULL,
                    extraction_status TEXT NOT NULL,
                    summary_status TEXT NOT NULL,
                    page_count INTEGER,
                    extracted_char_count INTEGER NOT NULL DEFAULT 0,
                    estimated_token_count INTEGER NOT NULL DEFAULT 0,
                    chunk_count INTEGER NOT NULL DEFAULT 0,
                    processing_duration_ms INTEGER,
                    extraction_warnings TEXT NOT NULL DEFAULT '[]',
                    file_metadata TEXT NOT NULL DEFAULT '{}',
                    last_error_code TEXT
                );
                CREATE TABLE IF NOT EXISTS document_sections (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT,
                    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                    ordinal INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    mode TEXT,
                    source_label TEXT NOT NULL,
                    text TEXT NOT NULL,
                    page_number INTEGER,
                    heading TEXT,
                    start_char INTEGER NOT NULL,
                    end_char INTEGER NOT NULL,
                    UNIQUE(document_id, ordinal)
                );
                CREATE INDEX IF NOT EXISTS sections_document_order ON document_sections(document_id, ordinal);
                CREATE TABLE IF NOT EXISTS document_chunks (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT,
                    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                    ordinal INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    estimated_tokens INTEGER NOT NULL,
                    page_number INTEGER,
                    heading TEXT,
                    start_char INTEGER NOT NULL,
                    end_char INTEGER NOT NULL,
                    UNIQUE(document_id, ordinal)
                );
                CREATE INDEX IF NOT EXISTS chunks_document_order ON document_chunks(document_id, ordinal);
                CREATE TABLE IF NOT EXISTS document_summaries (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT,
                    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                    mode TEXT NOT NULL,
                    content TEXT NOT NULL,
                    source_references TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS summaries_document_created ON document_summaries(document_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS document_jobs (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT,
                    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                    kind TEXT NOT NULL,
                    status TEXT NOT NULL,
                    progress INTEGER NOT NULL DEFAULT 0,
                    error_code TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    cancel_requested INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS jobs_queue ON document_jobs(status, created_at);
                """
            )
            job_columns = {row[1] for row in db.execute("PRAGMA table_info(document_jobs)")}
            if "mode" not in job_columns:
                db.execute("ALTER TABLE document_jobs ADD COLUMN mode TEXT")
            for table in ("documents", "document_sections", "document_chunks", "document_summaries", "document_jobs"):
                columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
                if "owner_id" not in columns:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN owner_id TEXT")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(1,?)", (_now(),))
            if not db.execute("SELECT 1 FROM schema_migrations WHERE version=2").fetchone():
                db.commit()
                db.execute("BEGIN IMMEDIATE")
                for table in ("document_sections", "document_chunks", "document_summaries", "document_jobs"):
                    db.execute(f"UPDATE {table} SET owner_id=(SELECT owner_id FROM documents WHERE documents.id={table}.document_id) WHERE owner_id IS NULL")
                for table in ("documents", "document_sections", "document_chunks", "document_summaries", "document_jobs"):
                    db.execute(f"CREATE INDEX IF NOT EXISTS {table}_owner_idx ON {table}(owner_id)")
                for table in ("document_sections", "document_chunks", "document_summaries", "document_jobs"):
                    trigger = f"{table}_owner_guard"
                    db.execute(f"""
                    CREATE TRIGGER IF NOT EXISTS {trigger}_insert BEFORE INSERT ON {table}
                    WHEN NEW.owner_id IS NOT (SELECT owner_id FROM documents WHERE id=NEW.document_id)
                    BEGIN SELECT RAISE(ABORT,'document owner mismatch'); END;
                    """)
                    db.execute(f"""
                    CREATE TRIGGER IF NOT EXISTS {trigger}_update BEFORE UPDATE OF owner_id,document_id ON {table}
                    WHEN NEW.owner_id IS NOT (SELECT owner_id FROM documents WHERE id=NEW.document_id)
                    BEGIN SELECT RAISE(ABORT,'document owner mismatch'); END;
                    """)
                db.execute("INSERT INTO schema_migrations(version,applied_at) VALUES(2,?)", (_now(),))
                db.commit()
            if not db.execute("SELECT 1 FROM schema_migrations WHERE version=3").fetchone():
                # Make duplicate detection account-local. Legacy rows remain ownerless.
                db.commit()
                db.execute("PRAGMA foreign_keys=OFF")
                db.execute("BEGIN IMMEDIATE")
                for table in ("document_sections", "document_chunks", "document_summaries", "document_jobs"):
                    db.execute(f"DROP TRIGGER IF EXISTS {table}_owner_guard_insert")
                    db.execute(f"DROP TRIGGER IF EXISTS {table}_owner_guard_update")
                db.execute("""CREATE TABLE documents_new (
                    id TEXT PRIMARY KEY, owner_id TEXT, original_filename TEXT NOT NULL, file_type TEXT NOT NULL,
                    file_size INTEGER NOT NULL, sha256 TEXT NOT NULL, storage_key TEXT NOT NULL UNIQUE,
                    uploaded_at TEXT NOT NULL, processing_status TEXT NOT NULL, extraction_status TEXT NOT NULL,
                    summary_status TEXT NOT NULL, page_count INTEGER, extracted_char_count INTEGER NOT NULL DEFAULT 0,
                    estimated_token_count INTEGER NOT NULL DEFAULT 0, chunk_count INTEGER NOT NULL DEFAULT 0,
                    processing_duration_ms INTEGER, extraction_warnings TEXT NOT NULL DEFAULT '[]',
                    file_metadata TEXT NOT NULL DEFAULT '{}', last_error_code TEXT)""")
                db.execute("""INSERT INTO documents_new SELECT id,owner_id,original_filename,file_type,file_size,sha256,storage_key,
                    uploaded_at,processing_status,extraction_status,summary_status,page_count,extracted_char_count,
                    estimated_token_count,chunk_count,processing_duration_ms,extraction_warnings,file_metadata,last_error_code FROM documents""")
                db.execute("DROP TABLE documents")
                db.execute("ALTER TABLE documents_new RENAME TO documents")
                db.execute("CREATE UNIQUE INDEX documents_owner_sha256 ON documents(owner_id,sha256)")
                db.execute("CREATE INDEX IF NOT EXISTS documents_owner_idx ON documents(owner_id)")
                for table in ("document_sections", "document_chunks", "document_summaries", "document_jobs"):
                    db.execute(f"""CREATE TRIGGER {table}_owner_guard_insert BEFORE INSERT ON {table}
                        WHEN NEW.owner_id IS NOT (SELECT owner_id FROM documents WHERE id=NEW.document_id)
                        BEGIN SELECT RAISE(ABORT,'document owner mismatch'); END""")
                    db.execute(f"""CREATE TRIGGER {table}_owner_guard_update BEFORE UPDATE OF owner_id,document_id ON {table}
                        WHEN NEW.owner_id IS NOT (SELECT owner_id FROM documents WHERE id=NEW.document_id)
                        BEGIN SELECT RAISE(ABORT,'document owner mismatch'); END""")
                db.execute("INSERT INTO schema_migrations(version,applied_at) VALUES(3,?)", (_now(),))
                db.commit()
                db.execute("PRAGMA foreign_keys=ON")
        try:
            self.database_path.chmod(0o600)
        except FileNotFoundError:
            pass

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database_path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=5000")
        return db

    @staticmethod
    def _document(row: sqlite3.Row | None) -> DocumentMetadata | None:
        if row is None:
            return None
        values = dict(row)
        values.pop("storage_key", None)
        values.pop("last_error_code", None)
        values["extraction_warnings"] = json.loads(values["extraction_warnings"] or "[]")
        values["file_metadata"] = json.loads(values["file_metadata"] or "{}")
        return DocumentMetadata.model_validate(values)

    def create_document(self, values: dict[str, Any]) -> DocumentMetadata:
        timestamp = _now()
        with self._connect() as db:
            db.execute(
                """INSERT INTO documents
                (id, owner_id, original_filename, file_type, file_size, sha256, storage_key, uploaded_at,
                 processing_status, extraction_status, summary_status, file_metadata)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'queued', 'queued', 'not_started', ?)""",
                (values["id"], values["owner_id"], values["original_filename"], values["file_type"], values["file_size"],
                 values["sha256"], values["storage_key"], timestamp, json.dumps(values.get("file_metadata", {}))),
            )
            db.execute(
                "INSERT INTO document_jobs (id, owner_id, document_id, kind, status, created_at, updated_at) VALUES (?, ?, ?, 'process', 'queued', ?, ?)",
                (values["job_id"], values["owner_id"], values["id"], timestamp, timestamp),
            )
            row = db.execute("SELECT * FROM documents WHERE id=? AND owner_id=?", (values["id"], values["owner_id"])).fetchone()
        result = self._document(row)
        assert result is not None
        return result

    def get_document(self, owner_id: str, document_id: str) -> DocumentMetadata | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM documents WHERE id=? AND owner_id=?", (document_id, owner_id)).fetchone()
        return self._document(row)

    def get_storage_key(self, owner_id: str, document_id: str) -> str | None:
        with self._connect() as db:
            row = db.execute("SELECT storage_key FROM documents WHERE id=? AND owner_id=?", (document_id, owner_id)).fetchone()
        return str(row[0]) if row else None

    def list_storage_keys(self, owner_id: str) -> set[str]:
        with self._connect() as db:
            return {str(row[0]) for row in db.execute("SELECT storage_key FROM documents WHERE owner_id=?", (owner_id,))}

    def list_documents(self, owner_id: str, query: str, status: str | None, offset: int, limit: int) -> tuple[list[DocumentMetadata], int]:
        clauses: list[str] = ["owner_id=?"]
        params: list[Any] = [owner_id]
        if query:
            clauses.append("original_filename LIKE ? ESCAPE '\\'")
            escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            params.append(f"%{escaped}%")
        if status:
            clauses.append("processing_status=?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as db:
            total = int(db.execute(f"SELECT COUNT(*) FROM documents {where}", params).fetchone()[0])
            rows = db.execute(
                f"SELECT * FROM documents {where} ORDER BY uploaded_at DESC LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        return [item for row in rows if (item := self._document(row)) is not None], total

    def get_sections(self, owner_id: str, document_id: str, offset: int, limit: int) -> tuple[list[DocumentSection], int]:
        with self._connect() as db:
            total = int(db.execute("SELECT COUNT(*) FROM document_sections WHERE document_id=? AND owner_id=?", (document_id, owner_id)).fetchone()[0])
            rows = db.execute("SELECT * FROM document_sections WHERE document_id=? AND owner_id=? ORDER BY ordinal LIMIT ? OFFSET ?", (document_id, owner_id, limit, offset)).fetchall()
        return [DocumentSection(id=row["id"], ordinal=row["ordinal"], kind=row["kind"], source_label=row["source_label"], text=row["text"], page_number=row["page_number"], heading=row["heading"]) for row in rows], total

    def get_chunks(self, owner_id: str, document_id: str, offset: int, limit: int) -> tuple[list[DocumentChunk], int]:
        with self._connect() as db:
            total = int(db.execute("SELECT COUNT(*) FROM document_chunks WHERE document_id=? AND owner_id=?", (document_id, owner_id)).fetchone()[0])
            rows = db.execute("SELECT * FROM document_chunks WHERE document_id=? AND owner_id=? ORDER BY ordinal LIMIT ? OFFSET ?", (document_id, owner_id, limit, offset)).fetchall()
        return [DocumentChunk(id=row["id"], ordinal=row["ordinal"], text=row["text"], estimated_tokens=row["estimated_tokens"], page_number=row["page_number"], heading=row["heading"], start_char=row["start_char"], end_char=row["end_char"]) for row in rows], total

    def store_extraction(self, owner_id: str, document_id: str, sections: list[dict[str, Any]], chunks: list[dict[str, Any]], *, page_count: int | None, char_count: int, token_count: int, duration_ms: int, warnings: list[str], file_metadata: dict[str, str]) -> None:
        with self._connect() as db:
            if not db.execute("SELECT 1 FROM documents WHERE id=? AND owner_id=?", (document_id, owner_id)).fetchone():
                raise KeyError("document_not_found")
            db.execute("DELETE FROM document_sections WHERE document_id=? AND owner_id=?", (document_id, owner_id))
            db.execute("DELETE FROM document_chunks WHERE document_id=? AND owner_id=?", (document_id, owner_id))
            db.executemany(
                "INSERT INTO document_sections (id, owner_id, document_id, ordinal, kind, source_label, text, page_number, heading, start_char, end_char) VALUES (:id, :owner_id, :document_id, :ordinal, :kind, :source_label, :text, :page_number, :heading, :start_char, :end_char)", [{**item, "owner_id": owner_id} for item in sections],
            )
            db.executemany(
                "INSERT INTO document_chunks (id, owner_id, document_id, ordinal, text, estimated_tokens, page_number, heading, start_char, end_char) VALUES (:id, :owner_id, :document_id, :ordinal, :text, :estimated_tokens, :page_number, :heading, :start_char, :end_char)", [{**item, "owner_id": owner_id} for item in chunks],
            )
            db.execute(
                """UPDATE documents SET processing_status='preparing', extraction_status='ready', page_count=?,
                extracted_char_count=?, estimated_token_count=?, chunk_count=?, processing_duration_ms=?,
                extraction_warnings=?, file_metadata=?, last_error_code=NULL WHERE id=? AND owner_id=?""",
                (page_count, char_count, token_count, len(chunks), duration_ms, json.dumps(warnings), json.dumps(file_metadata), document_id, owner_id),
            )

    def set_processing(self, owner_id: str, job_id: str, document_id: str) -> None:
        timestamp = _now()
        with self._connect() as db:
            row = db.execute("SELECT extraction_status FROM documents WHERE id=? AND owner_id=?", (document_id, owner_id)).fetchone()
            if not row:
                return
            extracted = row[0] == "ready"
            db.execute("UPDATE document_jobs SET status='processing', progress=5, updated_at=? WHERE id=? AND owner_id=?", (timestamp, job_id, owner_id))
            db.execute("UPDATE documents SET processing_status=?, extraction_status=? WHERE id=? AND owner_id=?", ("preparing" if extracted else "processing", "ready" if extracted else "processing", document_id, owner_id))

    def set_job_progress(self, owner_id: str, job_id: str, progress: int) -> None:
        with self._connect() as db:
            db.execute("UPDATE document_jobs SET progress=?, updated_at=? WHERE id=? AND owner_id=? AND status='processing'", (max(0, min(99, progress)), _now(), job_id, owner_id))

    def finish_job(self, owner_id: str, job_id: str, status: str, error_code: str | None = None) -> None:
        with self._connect() as db:
            db.execute("UPDATE document_jobs SET status=?, progress=?, error_code=?, updated_at=? WHERE id=? AND owner_id=?", (status, 100 if status == "ready" else 0, error_code, _now(), job_id, owner_id))

    def fail_processing(self, owner_id: str, job_id: str, document_id: str, error_code: str) -> None:
        with self._connect() as db:
            db.execute("UPDATE document_jobs SET status='failed', error_code=?, updated_at=? WHERE id=? AND owner_id=?", (error_code, _now(), job_id, owner_id))
            db.execute("UPDATE documents SET processing_status='failed', extraction_status=CASE WHEN extraction_status='ready' THEN 'ready' ELSE 'failed' END, last_error_code=? WHERE id=? AND owner_id=?", (error_code, document_id, owner_id))

    def cancel_processing(self, owner_id: str, job_id: str, document_id: str) -> None:
        with self._connect() as db:
            db.execute("UPDATE document_jobs SET status='cancelled', cancel_requested=1, updated_at=? WHERE id=? AND owner_id=?", (_now(), job_id, owner_id))
            db.execute("UPDATE documents SET processing_status='cancelled', extraction_status=CASE WHEN extraction_status='ready' THEN 'ready' ELSE 'cancelled' END WHERE id=? AND owner_id=?", (document_id, owner_id))

    def mark_index_ready(self, owner_id: str, document_id: str) -> None:
        with self._connect() as db:
            db.execute("UPDATE documents SET processing_status='ready', last_error_code=NULL WHERE id=? AND owner_id=? AND extraction_status='ready'", (document_id, owner_id))

    def mark_preparing(self, owner_id: str, document_id: str) -> None:
        with self._connect() as db:
            db.execute("UPDATE documents SET processing_status='preparing', last_error_code=NULL WHERE id=? AND owner_id=? AND extraction_status='ready' AND processing_status IN ('failed','cancelled')", (document_id, owner_id))

    def mark_index_failed(self, owner_id: str, document_id: str, error_code: str) -> None:
        with self._connect() as db:
            db.execute("UPDATE documents SET processing_status='failed', last_error_code=? WHERE id=? AND owner_id=? AND extraction_status='ready'", (error_code, document_id, owner_id))

    def mark_index_cancelled(self, owner_id: str, document_id: str) -> None:
        with self._connect() as db:
            db.execute("UPDATE documents SET processing_status='cancelled' WHERE id=? AND owner_id=? AND extraction_status='ready'", (document_id, owner_id))

    def request_cancel(self, owner_id: str, job_id: str) -> JobStatus | None:
        with self._connect() as db:
            db.execute("UPDATE document_jobs SET cancel_requested=1, updated_at=? WHERE id=? AND owner_id=? AND status IN ('queued','processing')", (_now(), job_id, owner_id))
            row = db.execute("SELECT * FROM document_jobs WHERE id=? AND owner_id=?", (job_id, owner_id)).fetchone()
        return self._job(row)

    def cancellation_requested(self, owner_id: str, job_id: str) -> bool:
        with self._connect() as db:
            row = db.execute("SELECT cancel_requested FROM document_jobs WHERE id=? AND owner_id=?", (job_id, owner_id)).fetchone()
        return bool(row and row[0])

    @staticmethod
    def _job(row: sqlite3.Row | None) -> JobStatus | None:
        if row is None:
            return None
        return JobStatus(id=row["id"], owner_id=row["owner_id"], document_id=row["document_id"], kind=row["kind"], mode=row["mode"], status=row["status"], progress=row["progress"], error_code=row["error_code"], created_at=row["created_at"], updated_at=row["updated_at"])

    def get_job(self, owner_id: str, job_id: str) -> JobStatus | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM document_jobs WHERE id=? AND owner_id=?", (job_id, owner_id)).fetchone()
        return self._job(row)

    def get_document_jobs(self, owner_id: str, document_id: str) -> list[JobStatus]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM document_jobs WHERE document_id=? AND owner_id=? ORDER BY created_at", (document_id, owner_id)).fetchall()
        return [job for row in rows if (job := self._job(row)) is not None]

    def queued_jobs(self, limit: int) -> list[JobStatus]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM document_jobs WHERE owner_id IS NOT NULL AND status='queued' ORDER BY created_at LIMIT ?", (limit,)).fetchall()
        return [job for row in rows if (job := self._job(row)) is not None]

    def preparing_documents(self, limit: int) -> list[tuple[str, str]]:
        with self._connect() as db:
            rows = db.execute(
                """SELECT d.owner_id,d.id FROM documents d WHERE d.owner_id IS NOT NULL AND d.processing_status='preparing'
                AND NOT EXISTS (SELECT 1 FROM document_jobs j WHERE j.document_id=d.id AND j.kind='process' AND j.status IN ('queued','processing'))
                ORDER BY d.uploaded_at LIMIT ?""", (limit,),
            ).fetchall()
        return [(str(row[0]), str(row[1])) for row in rows]

    def create_recovery_job(self, owner_id: str, document_id: str, job_id: str) -> None:
        timestamp = _now()
        with self._connect() as db:
            db.execute("INSERT INTO document_jobs (id, owner_id, document_id, kind, status, created_at, updated_at) VALUES (?, ?, ?, 'process', 'queued', ?, ?)", (job_id, owner_id, document_id, timestamp, timestamp))

    def create_retry_job(self, owner_id: str, document_id: str, job_id: str) -> None:
        timestamp = _now()
        with self._connect() as db:
            db.execute("INSERT INTO document_jobs (id, owner_id, document_id, kind, status, created_at, updated_at) VALUES (?, ?, ?, 'process', 'queued', ?, ?)", (job_id, owner_id, document_id, timestamp, timestamp))
            db.execute("UPDATE documents SET processing_status='queued', extraction_status='queued', last_error_code=NULL WHERE id=? AND owner_id=?", (document_id, owner_id))

    def fail_interrupted_jobs(self) -> None:
        timestamp = _now()
        with self._connect() as db:
            interrupted = db.execute("SELECT j.id, j.document_id, j.kind, j.owner_id, d.extraction_status FROM document_jobs j JOIN documents d ON d.id=j.document_id WHERE j.owner_id IS NOT NULL AND j.status='processing'").fetchall()
            for row in interrupted:
                db.execute("UPDATE document_jobs SET status='failed', error_code='interrupted_by_restart', updated_at=? WHERE id=? AND owner_id=?", (timestamp, row["id"], row["owner_id"]))
                if row["kind"] == "process":
                    if row["extraction_status"] == "ready":
                        db.execute("UPDATE documents SET processing_status='preparing', last_error_code='interrupted_by_restart' WHERE id=? AND owner_id=?", (row["document_id"], row["owner_id"]))
                    else:
                        db.execute("UPDATE documents SET processing_status='failed', extraction_status='failed', last_error_code='interrupted_by_restart' WHERE id=? AND owner_id=?", (row["document_id"], row["owner_id"]))
                else:
                    db.execute("UPDATE documents SET summary_status='failed', last_error_code='interrupted_by_restart' WHERE id=? AND owner_id=?", (row["document_id"], row["owner_id"]))

    def create_summary_job(self, owner_id: str, document_id: str, job_id: str, mode: str) -> None:
        timestamp = _now()
        with self._connect() as db:
            db.execute("INSERT INTO document_jobs (id, owner_id, document_id, kind, mode, status, created_at, updated_at) VALUES (?, ?, ?, 'summary', ?, 'queued', ?, ?)", (job_id, owner_id, document_id, mode, timestamp, timestamp))
            db.execute("UPDATE documents SET summary_status='queued' WHERE id=? AND owner_id=?", (document_id, owner_id))

    def set_summary_processing(self, owner_id: str, job_id: str, document_id: str) -> None:
        timestamp = _now()
        with self._connect() as db:
            db.execute("UPDATE document_jobs SET status='processing', progress=5, updated_at=? WHERE id=? AND owner_id=?", (timestamp, job_id, owner_id))
            db.execute("UPDATE documents SET summary_status='processing' WHERE id=? AND owner_id=?", (document_id, owner_id))

    def store_summary(self, owner_id: str, summary: dict[str, Any]) -> DocumentSummary:
        with self._connect() as db:
            if not db.execute("SELECT 1 FROM documents WHERE id=? AND owner_id=?", (summary["document_id"], owner_id)).fetchone():
                raise KeyError("document_not_found")
            db.execute("INSERT INTO document_summaries (id, owner_id, document_id, mode, content, source_references, created_at) VALUES (:id, :owner_id, :document_id, :mode, :content, :source_references, :created_at)", {**summary, "owner_id": owner_id, "source_references": json.dumps(summary["source_references"])})
            db.execute("UPDATE documents SET summary_status='ready' WHERE id=? AND owner_id=?", (summary["document_id"], owner_id))
        return DocumentSummary.model_validate({**summary, "ai_generated": True})

    def fail_summary(self, owner_id: str, job_id: str, document_id: str, error_code: str) -> None:
        with self._connect() as db:
            db.execute("UPDATE document_jobs SET status='failed', error_code=?, updated_at=? WHERE id=? AND owner_id=?", (error_code, _now(), job_id, owner_id))
            db.execute("UPDATE documents SET summary_status='failed', last_error_code=? WHERE id=? AND owner_id=?", (error_code, document_id, owner_id))

    def cancel_summary(self, owner_id: str, job_id: str, document_id: str) -> None:
        with self._connect() as db:
            db.execute("UPDATE document_jobs SET status='cancelled', updated_at=? WHERE id=? AND owner_id=?", (_now(), job_id, owner_id))
            db.execute("UPDATE documents SET summary_status='cancelled' WHERE id=? AND owner_id=?", (document_id, owner_id))

    def get_summaries(self, owner_id: str, document_id: str) -> list[DocumentSummary]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM document_summaries WHERE document_id=? AND owner_id=? ORDER BY created_at DESC LIMIT 25", (document_id, owner_id)).fetchall()
        return [DocumentSummary(id=row["id"], document_id=row["document_id"], mode=row["mode"], content=row["content"], source_references=json.loads(row["source_references"]), created_at=row["created_at"]) for row in rows]

    def delete_document(self, owner_id: str, document_id: str) -> str | None:
        with self._connect() as db:
            row = db.execute("SELECT storage_key FROM documents WHERE id=? AND owner_id=?", (document_id, owner_id)).fetchone()
            if row is None:
                return None
            key = str(row[0])
            db.execute("DELETE FROM documents WHERE id=? AND owner_id=?", (document_id, owner_id))
        return key
