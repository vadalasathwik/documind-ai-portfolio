"""Owner-scoped SQLite persistence for the isolated Medical domain."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from .context_contracts import ContextUpdate
from .prescription_contracts import (MedicationQuantity, PrescriptionCandidate, PrescriptionCorrection,
                                     PrescriptionField, PrescribedMedicationCandidate,
                                     PrescriptionHeaderCorrection, PrescriptionHeaderReview)
from .schemas import UserConfirmation


MIGRATION_VERSION = 9
SAFE_DELETION_ERROR_CODES = frozenset({
    "projection_cleanup_pending",
    "file_cleanup_pending",
    "active_execution_pending",
    "finalization_pending",
    "unsafe_storage_path",
    "shared_storage_reference",
})


class MedicalContextEpochConflict(ValueError):
    """The expected Medical conversation context predates the current record epoch."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _validated_timestamp(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError) as error:
        raise ValueError("Medical lifecycle timestamp is invalid") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("Medical lifecycle timestamps must include a timezone")
    return parsed.astimezone(UTC).isoformat()


class MedicalRepository:
    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database_path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=5000")
        return db

    def initialize(self) -> None:
        self.database_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self.connect() as db:
            enabled = int(db.execute("PRAGMA foreign_keys").fetchone()[0])
            if enabled != 1:
                raise RuntimeError("SQLite foreign-key enforcement is required for medical storage")
            if not db.execute("SELECT 1 FROM schema_migrations WHERE version=3").fetchone():
                raise RuntimeError("Medical schema requires the initialized document database migration ledger")
            migration_dir = Path(__file__).parent / "migrations"
            versioned_tables = {
                4: {"medical_records", "medical_documents", "medical_reports", "medical_observations", "medical_evidence", "medical_revisions"},
                5: {"medical_observation_context", "medical_prescriptions", "medical_prescribed_medications",
                    "medical_prescription_evidence", "medical_prescription_revisions"},
                6: {"medical_prescription_header_fields", "medical_prescription_header_revisions"},
                7: {"medical_document_indexes", "medical_document_chunks", "medical_chat_conversations", "medical_chat_messages"},
                8: {"medical_recovery_scheduler", "medical_recovery_owner_cursors"},
                9: {"medical_deletion_scheduler", "medical_deletion_owner_cursors"},
            }
            migration_names = {
                4: "medical_domain",
                5: "medical_context_and_prescriptions",
                6: "prescription_header_review",
                7: "medical_document_chat",
                8: "fair_recovery_cursors",
                9: "durable_document_deletion",
            }
            applied_max = db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
            if applied_max is not None and int(applied_max) > MIGRATION_VERSION:
                raise RuntimeError("Medical schema is newer than this application")
            for version in range(4, MIGRATION_VERSION + 1):
                if not db.execute("SELECT 1 FROM schema_migrations WHERE version=?", (version,)).fetchone():
                    migration = migration_dir / f"{version:03d}_{migration_names[version]}.up.sql"
                    script = migration.read_text(encoding="utf-8")
                    try:
                        db.executescript("BEGIN IMMEDIATE;\n" + script + "\nCOMMIT;")
                    except Exception:
                        try:
                            db.execute("ROLLBACK")
                        except sqlite3.Error:
                            pass
                        raise
                tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not versioned_tables[version].issubset(tables):
                    raise RuntimeError("Medical migration ledger does not match its schema")
            document_columns = {row[1] for row in db.execute("PRAGMA table_info(medical_documents)")}
            record_columns = {row[1] for row in db.execute("PRAGMA table_info(medical_records)")}
            message_columns = {row[1] for row in db.execute("PRAGMA table_info(medical_chat_messages)")}
            required_columns = {
                "medical_documents": {"deletion_state", "deletion_requested_at", "deletion_attempt_count",
                    "deletion_next_attempt_at", "deletion_last_attempt_at", "deletion_last_error_code"},
                "medical_records": {"medical_chat_context_epoch"},
                "medical_chat_messages": {"context_epoch"},
            }
            actual_columns = {"medical_documents": document_columns, "medical_records": record_columns,
                              "medical_chat_messages": message_columns}
            if any(not required_columns[table].issubset(actual_columns[table]) for table in required_columns):
                raise RuntimeError("Medical migration ledger does not match its schema")
        try:
            self.database_path.chmod(0o600)
        except FileNotFoundError:
            pass

    def create_upload(self, *, owner_id: str, record_id: str | None, document: dict[str, Any], require_existing_record: bool = False) -> dict[str, Any]:
        timestamp = _now()
        requested_record_id = record_id
        record_id = record_id or uuid.uuid4().hex
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT 1 FROM medical_records WHERE owner_id=? AND record_id=?", (owner_id, record_id)).fetchone()
            if existing is None:
                if requested_record_id is not None and require_existing_record:
                    raise ValueError("Medical record is not available to this owner")
                other_owner = db.execute("SELECT 1 FROM medical_records WHERE record_id=? LIMIT 1", (record_id,)).fetchone()
                if other_owner is not None:
                    raise ValueError("Medical record is not available to this owner")
                db.execute(
                    "INSERT INTO medical_records(owner_id,record_id,created_at,updated_at) VALUES(?,?,?,?)",
                    (owner_id, record_id, timestamp, timestamp),
                )
            db.execute(
                """INSERT INTO medical_documents
                (owner_id,document_id,record_id,original_filename,file_type,file_size,sha256,storage_key,uploaded_at,processing_status)
                VALUES(?,?,?,?,?,?,?,?,?,'queued')""",
                (owner_id, document["document_id"], record_id, document["original_filename"], document["file_type"],
                 document["file_size"], document["sha256"], document["storage_key"], timestamp),
            )
            row = db.execute(
                "SELECT * FROM medical_documents WHERE owner_id=? AND document_id=?",
                (owner_id, document["document_id"]),
            ).fetchone()
        return dict(row)

    def records(self, owner_id: str) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute(
                """SELECT m.record_id,m.created_at,COUNT(DISTINCT r.report_id) AS report_count,
                COUNT(DISTINCT d.document_id) AS document_count,
                COUNT(DISTINCT p.prescription_id) AS prescription_count,
                COUNT(DISTINCT cc.conversation_id) AS conversation_count,
                MAX(r.report_date) AS latest_report_date
                FROM medical_records m LEFT JOIN medical_reports r
                  ON r.owner_id=m.owner_id AND r.record_id=m.record_id AND EXISTS (
                    SELECT 1 FROM medical_documents rd WHERE rd.owner_id=r.owner_id
                    AND rd.document_id=r.source_document_id AND rd.deletion_state IS NULL)
                LEFT JOIN medical_documents d ON d.owner_id=m.owner_id AND d.record_id=m.record_id AND d.deletion_state IS NULL
                LEFT JOIN medical_prescriptions p ON p.owner_id=m.owner_id AND p.record_id=m.record_id AND EXISTS (
                    SELECT 1 FROM medical_documents pd WHERE pd.owner_id=p.owner_id
                    AND pd.document_id=p.source_document_id AND pd.deletion_state IS NULL)
                LEFT JOIN medical_chat_conversations cc ON cc.owner_id=m.owner_id AND cc.record_id=m.record_id
                WHERE m.owner_id=? GROUP BY m.owner_id,m.record_id,m.created_at
                ORDER BY m.created_at DESC,m.record_id ASC""", (owner_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def create_record(self, owner_id: str) -> dict[str, Any]:
        """Create an empty owner-scoped medical record without adding synthetic records implicitly."""
        record_id = uuid.uuid4().hex
        timestamp = _now()
        with self.connect() as db:
            db.execute(
                "INSERT INTO medical_records(owner_id,record_id,created_at,updated_at) VALUES(?,?,?,?)",
                (owner_id, record_id, timestamp, timestamp),
            )
        return {"record_id": record_id, "created_at": timestamp, "report_count": 0, "document_count": 0,
                "prescription_count": 0, "conversation_count": 0, "latest_report_date": None}

    def list_workspace_documents(self, owner_id: str, *, record_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        """List medical source documents and their persisted report/prescription classification."""
        clauses = ["d.owner_id=?"]
        params: list[Any] = [owner_id]
        if record_id:
            clauses.append("d.record_id=?")
            params.append(record_id)
        params.append(limit)
        with self.connect() as db:
            rows = db.execute(
                f"""SELECT d.document_id,d.record_id,d.original_filename,d.file_type,d.file_size,d.uploaded_at,
                    d.processing_status,d.extraction_error_code,d.page_count,d.deletion_state,
                    CASE WHEN d.deletion_state IS NULL THEN r.report_id END AS report_id,
                    CASE WHEN d.deletion_state IS NULL THEN r.category_state END AS category_state,
                    CASE WHEN d.deletion_state IS NULL THEN r.category END AS category,
                    CASE WHEN d.deletion_state IS NULL THEN r.title END AS report_title,
                    CASE WHEN d.deletion_state IS NULL THEN r.confirmation_state END AS report_confirmation_state,
                    CASE WHEN d.deletion_state IS NULL THEN (SELECT COUNT(*) FROM medical_observations o WHERE o.owner_id=d.owner_id AND o.report_id=r.report_id
                      AND o.confirmation_state='unconfirmed') ELSE 0 END AS observations_awaiting_review,
                    CASE WHEN d.deletion_state IS NULL THEN p.prescription_id END AS prescription_id,
                    CASE WHEN d.deletion_state IS NULL THEN p.confirmation_state END AS prescription_confirmation_state,
                    CASE WHEN d.deletion_state IS NULL THEN (SELECT COUNT(*) FROM medical_prescribed_medications m WHERE m.owner_id=d.owner_id AND m.prescription_id=p.prescription_id
                      AND m.confirmation_state='unconfirmed') ELSE 0 END AS medication_candidates_awaiting_review,
                    CASE WHEN d.deletion_state IS NOT NULL THEN 'deletion_pending'
                         WHEN p.prescription_id IS NOT NULL THEN 'prescription'
                         WHEN r.category_state='present' THEN r.category
                         ELSE 'needs_review' END AS classification,
                    d.sha256,d.storage_key,d.extracted_char_count,
                    CASE WHEN d.deletion_state IS NULL THEN i.status END AS index_status,
                    CASE WHEN d.deletion_state IS NULL THEN i.progress END AS index_progress,
                    CASE WHEN d.deletion_state IS NULL THEN i.chunk_count END AS index_chunk_count,
                    CASE WHEN d.deletion_state IS NULL THEN i.source_checksum END AS index_source_checksum,
                    CASE WHEN d.deletion_state IS NULL THEN i.last_error_code END AS index_error_code,
                    d.deletion_last_error_code,d.deletion_attempt_count
                    FROM medical_documents d
                    LEFT JOIN medical_reports r ON r.owner_id=d.owner_id AND r.source_document_id=d.document_id
                    LEFT JOIN medical_prescriptions p ON p.owner_id=d.owner_id AND p.source_document_id=d.document_id
                    LEFT JOIN medical_document_indexes i ON i.owner_id=d.owner_id AND i.document_id=d.document_id
                    WHERE {' AND '.join(clauses)}
                    ORDER BY d.uploaded_at DESC,d.document_id ASC LIMIT ?""",
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    def record_exists(self, owner_id: str, record_id: str) -> bool:
        with self.connect() as db:
            return db.execute(
                "SELECT 1 FROM medical_records WHERE owner_id=? AND record_id=?",
                (owner_id, record_id),
            ).fetchone() is not None

    def history_reports(self, owner_id: str, record_id: str, *, limit: int = 1001) -> list[dict[str, Any]]:
        """Return reports and date evidence for one authenticated owner's selected record."""
        with self.connect() as db:
            rows = db.execute(
                """SELECT r.report_id,r.record_id,r.source_document_id,r.category_state,r.category,
                r.report_date_state,r.report_date,r.original_report_date_text,r.title,r.confirmation_state,
                d.original_filename,
                (SELECT COUNT(*) FROM medical_observations o
                 WHERE o.owner_id=r.owner_id AND o.report_id=r.report_id) AS observation_count,
                (SELECT COUNT(*) FROM medical_observations o
                 WHERE o.owner_id=r.owner_id AND o.report_id=r.report_id
                   AND o.confirmation_state='confirmed') AS confirmed_observation_count
                FROM medical_reports r JOIN medical_documents d
                  ON d.owner_id=r.owner_id AND d.document_id=r.source_document_id AND d.deletion_state IS NULL
                WHERE r.owner_id=? AND r.record_id=?
                ORDER BY CASE WHEN r.report_date_state='present' THEN 0 ELSE 1 END,
                  r.report_date ASC,r.report_id ASC LIMIT ?""",
                (owner_id, record_id, limit),
            ).fetchall()
            reports = [dict(row) for row in rows]
            for report in reports:
                evidence = db.execute(
                    """SELECT source_document_id,page_number,section_heading,table_heading,
                    original_extracted_text,original_report_date_text,extraction_method,validation_state
                    FROM medical_evidence WHERE owner_id=? AND report_id=? AND observation_id IS NULL
                    ORDER BY evidence_id LIMIT 3""",
                    (owner_id, report["report_id"]),
                ).fetchall()
                report["date_evidence"] = [dict(item) for item in evidence]
        return reports

    def history_observations(
        self,
        owner_id: str,
        record_id: str,
        *,
        report_ids: tuple[str, ...] | None = None,
        limit: int = 10_001,
    ) -> list[dict[str, Any]]:
        """Read measurement candidates within one owner's one medical record."""
        clauses = ["o.owner_id=?", "r.record_id=?"]
        params: list[Any] = [owner_id, record_id]
        if report_ids is not None:
            if not report_ids:
                return []
            clauses.append(f"r.report_id IN ({','.join('?' for _ in report_ids)})")
            params.extend(report_ids)
        params.append(limit)
        with self.connect() as db:
            rows = db.execute(
                f"""SELECT o.observation_id,o.report_id,o.analyte_name,o.current_analyte_name,
                o.result_kind,o.result_state,o.current_result_state,o.original_measurement_text,
                o.original_numeric_value,o.original_qualitative_term,o.original_unit_state,o.original_unit_text,
                o.original_reference_range_text,
                o.current_measurement_text,o.current_numeric_value,o.current_qualitative_term,
                o.current_unit_state,o.current_unit_text,o.confirmation_state,o.correction_reason,
                o.correction_display_text,o.evidence_validation_state,
                (SELECT COUNT(*) FROM medical_evidence e
                 WHERE e.owner_id=o.owner_id AND e.report_id=o.report_id AND e.observation_id=o.observation_id) AS evidence_count,
                o.owner_id,r.record_id,r.source_document_id,r.report_date_state,r.report_date,r.original_report_date_text,
                r.category_state,r.category,r.title AS report_title,d.original_filename
                FROM medical_observations o JOIN medical_reports r
                  ON r.owner_id=o.owner_id AND r.report_id=o.report_id
                JOIN medical_documents d ON d.owner_id=r.owner_id AND d.document_id=r.source_document_id AND d.deletion_state IS NULL
                WHERE {' AND '.join(clauses)}
                ORDER BY r.report_id ASC,o.current_analyte_name COLLATE NOCASE ASC,o.observation_id ASC
                LIMIT ?""",
                params,
            ).fetchall()
            observations = [dict(row) for row in rows]
            for observation in observations:
                evidence = db.execute(
                    """SELECT source_document_id,page_number,section_heading,table_heading,
                    original_extracted_text,original_measurement_text,original_unit_text,
                    original_report_date_text,extraction_method,validation_state
                    FROM medical_evidence WHERE owner_id=? AND report_id=? AND observation_id=?
                    ORDER BY evidence_id LIMIT 3""",
                    (owner_id, observation["report_id"], observation["observation_id"]),
                ).fetchall()
                observation["evidence"] = [dict(item) for item in evidence]
                observation["measurement_context"] = self.observation_context(owner_id, observation["observation_id"]) or []
        return observations

    def laboratory_observations(self, owner_id: str, *, record_id: str, report_id: str | None = None,
                                confirmation_state: str | None = None, category: str | None = "laboratory",
                                search: str | None = None, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        clauses = ["o.owner_id=?", "r.record_id=?", "r.category_state='present'"]
        params: list[Any] = [owner_id, record_id]
        if category:
            clauses.append("r.category=?")
            params.append(category)
        if report_id:
            clauses.append("r.report_id=?")
            params.append(report_id)
        if confirmation_state:
            clauses.append("o.confirmation_state=?")
            params.append(confirmation_state)
        if search:
            escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            clauses.append("(o.current_analyte_name LIKE ? ESCAPE '\\' OR o.analyte_name LIKE ? ESCAPE '\\' OR o.current_measurement_text LIKE ? ESCAPE '\\' OR o.original_measurement_text LIKE ? ESCAPE '\\' OR r.title LIKE ? ESCAPE '\\' OR d.original_filename LIKE ? ESCAPE '\\')")
            params.extend([f"%{escaped}%"] * 6)
        params.extend([limit, offset])
        with self.connect() as db:
            rows = db.execute(
                f"""SELECT o.*,r.record_id,r.report_date,r.report_date_state,r.title AS report_title,
                r.category AS report_category,r.source_document_id,r.confirmation_state AS report_confirmation_state,
                d.original_filename
                FROM medical_observations o JOIN medical_reports r
                  ON r.owner_id=o.owner_id AND r.report_id=o.report_id
                JOIN medical_documents d ON d.owner_id=r.owner_id AND d.document_id=r.source_document_id AND d.deletion_state IS NULL
                WHERE {' AND '.join(clauses)}
                ORDER BY CASE WHEN r.report_date IS NULL THEN 1 ELSE 0 END,r.report_date DESC,r.report_id ASC,o.observation_id ASC
                LIMIT ? OFFSET ?""", params,
            ).fetchall()
            result: list[dict[str, Any]] = []
            for row in rows:
                item = dict(row)
                item["comparison_reason_codes"] = json.loads(item["comparison_reason_codes"] or "[]")
                item["evidence"] = [dict(evidence) for evidence in db.execute(
                    "SELECT * FROM medical_evidence WHERE owner_id=? AND report_id=? AND observation_id=? ORDER BY evidence_id",
                    (owner_id, item["report_id"], item["observation_id"]),
                )]
                result.append(item)
        return result

    def laboratory_observation(self, owner_id: str, observation_id: str) -> dict[str, Any] | None:
        # Use the same owner-scoped join as the collection endpoint.
        with self.connect() as db:
            row = db.execute(
                """SELECT o.*,r.record_id,r.report_date,r.report_date_state,r.title AS report_title,
                r.category AS report_category,r.source_document_id,r.confirmation_state AS report_confirmation_state,
                d.original_filename FROM medical_observations o
                JOIN medical_reports r ON r.owner_id=o.owner_id AND r.report_id=o.report_id
                JOIN medical_documents d ON d.owner_id=r.owner_id AND d.document_id=r.source_document_id AND d.deletion_state IS NULL
                WHERE o.owner_id=? AND o.observation_id=? AND r.category_state='present' AND r.category='laboratory'""",
                (owner_id, observation_id),
            ).fetchone()
            if row is None:
                return None
            item = dict(row)
            item["comparison_reason_codes"] = json.loads(item["comparison_reason_codes"] or "[]")
            item["evidence"] = [dict(evidence) for evidence in db.execute(
                "SELECT * FROM medical_evidence WHERE owner_id=? AND report_id=? AND observation_id=? ORDER BY evidence_id",
                (owner_id, item["report_id"], observation_id),
            )]
        return item

    def document(self, owner_id: str, document_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM medical_documents WHERE owner_id=? AND document_id=? AND deletion_state IS NULL", (owner_id, document_id)).fetchone()
        return dict(row) if row else None

    def storage_key(self, owner_id: str, document_id: str) -> str | None:
        with self.connect() as db:
            row = db.execute("SELECT storage_key FROM medical_documents WHERE owner_id=? AND document_id=? AND deletion_state IS NULL", (owner_id, document_id)).fetchone()
        return str(row[0]) if row else None

    def set_document_status(self, owner_id: str, document_id: str, status: str, error_code: str | None = None, *, page_count: int | None = None, extracted_chars: int | None = None) -> bool:
        fields = ["processing_status=?", "extraction_error_code=?"]
        values: list[Any] = [status, error_code]
        if page_count is not None:
            fields.append("page_count=?")
            values.append(page_count)
        if extracted_chars is not None:
            fields.append("extracted_char_count=?")
            values.append(extracted_chars)
        values.extend((owner_id, document_id))
        with self.connect() as db:
            cursor = db.execute(f"UPDATE medical_documents SET {', '.join(fields)} WHERE owner_id=? AND document_id=? AND deletion_state IS NULL", values)
            return cursor.rowcount == 1

    def fail_interrupted_uploads(self) -> None:
        with self.connect() as db:
            db.execute(
                "UPDATE medical_documents SET processing_status='failed', extraction_error_code='interrupted_processing' WHERE deletion_state IS NULL AND processing_status IN ('queued','processing')"
            )

    def persist_extraction(self, owner_id: str, document_id: str, report: dict[str, Any], observations: list[dict[str, Any]]) -> bool:
        timestamp = _now()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            document = db.execute(
                "SELECT record_id,processing_status FROM medical_documents WHERE owner_id=? AND document_id=? AND deletion_state IS NULL",
                (owner_id, document_id),
            ).fetchone()
            if document is None or document["processing_status"] != "processing":
                return False
            report_id = report["report_id"]
            record_id = document["record_id"]
            db.execute(
                """INSERT INTO medical_reports(owner_id,report_id,record_id,source_document_id,category_state,category,
                report_date_state,report_date,original_report_date_text,title,extraction_confidence_state,confirmation_state,
                current_revision,model_name,model_calls,actual_provider_input_tokens,output_tokens,inference_duration_ms,
                model_load_duration_ms,generation_tokens_per_second,text_extraction_duration_ms,total_processing_duration_ms,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,'unknown','unconfirmed',1,?,?,?,?,?,?,?,?,?,?,?)""",
                (owner_id, report_id, record_id, document_id, report["category_state"], report.get("category"),
                 report["report_date_state"], report.get("report_date"), report.get("original_report_date_text"),
                 report.get("title"), report.get("telemetry", {}).get("model_name"), report.get("telemetry", {}).get("model_calls", 0),
                 report.get("telemetry", {}).get("actual_provider_input_tokens"), report.get("telemetry", {}).get("output_tokens"),
                 report.get("telemetry", {}).get("inference_duration_ms", 0), report.get("telemetry", {}).get("model_load_duration_ms"),
                 report.get("telemetry", {}).get("generation_tokens_per_second"), report.get("telemetry", {}).get("text_extraction_duration_ms", 0),
                 report.get("telemetry", {}).get("total_processing_duration_ms", 0), timestamp, timestamp),
            )
            report_snapshot = {key: value for key, value in report.items() if key not in {"observations", "report_id", "telemetry", "evidence"}}
            report_snapshot["processing_telemetry"] = {
                key: report.get("telemetry", {}).get(key)
                for key in ("deterministic_extraction_duration_ms", "reconciliation_duration_ms")
                if isinstance(report.get("telemetry", {}).get(key), int)
            }
            self._revision(db, owner_id, report_id, None, "extraction", None, None, report_snapshot, timestamp)
            for evidence in report.get("evidence", []):
                db.execute(
                    """INSERT INTO medical_evidence(owner_id,evidence_id,source_document_id,report_id,observation_id,page_number,
                    section_heading,table_heading,original_extracted_text,original_report_date_text,extraction_method,validation_state,created_at)
                    VALUES(?,?,?,?,NULL,?,?,?,?,?,?,?,?)""",
                    (owner_id, evidence["evidence_id"], document_id, report_id, evidence.get("page_number"),
                     evidence.get("section_heading"), evidence.get("table_heading"), evidence["original_extracted_text"],
                     evidence.get("original_report_date_text"), evidence["extraction_method"], evidence["validation_state"], timestamp),
                )
            for item in observations:
                observation_id = str(item["observation_id"])
                values = item["values"]
                db.execute(
                    """INSERT INTO medical_observations(
                    owner_id,observation_id,report_id,analyte_name,current_analyte_name,result_kind,result_state,current_result_state,original_measurement_text,original_numeric_value,
                    original_qualitative_term,original_unit_state,original_unit_text,current_measurement_text,current_numeric_value,
                    current_qualitative_term,current_unit_state,current_unit_text,reference_state,reference_lower,reference_upper,
                    lower_inclusive,upper_inclusive,original_reference_range_text,reference_unit_state,reference_unit_text,
                    reported_flag_label,reported_flag_meaning,comparison_outcome,comparison_reason_codes,evidence_validation_state,
                    extraction_confidence_state,confirmation_state,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'unknown','unconfirmed',?,?)""",
                    (owner_id, observation_id, report_id, values["analyte_name"], values["analyte_name"], values["result_kind"], values["result_state"], values["result_state"],
                     values["measurement_text"], values.get("numeric_value"), values.get("qualitative_term"), values["unit_state"],
                     values.get("unit_text"), values["measurement_text"], values.get("numeric_value"), values.get("qualitative_term"),
                     values["unit_state"], values.get("unit_text"), values["range_state"], values.get("range_lower"), values.get("range_upper"),
                     int(values["lower_inclusive"]), int(values["upper_inclusive"]), values.get("range_text"), values["range_unit_state"],
                     values.get("range_unit_text"), values.get("reported_flag_label"), values.get("reported_flag_meaning"),
                     values["comparison_outcome"], json.dumps(values["comparison_reason_codes"]), values["evidence_validation_state"],
                     timestamp, timestamp),
                )
                for evidence in item["evidence"]:
                    db.execute(
                        """INSERT INTO medical_evidence(owner_id,evidence_id,source_document_id,report_id,observation_id,page_number,
                        section_heading,table_heading,original_extracted_text,original_measurement_text,original_unit_text,
                        original_reference_range_text,original_report_date_text,extraction_method,validation_state,created_at)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (owner_id, evidence["evidence_id"], document_id, report_id, observation_id, evidence.get("page_number"),
                         evidence.get("section_heading"), evidence.get("table_heading"), evidence["original_extracted_text"],
                         evidence.get("original_measurement_text"), evidence.get("original_unit_text"), evidence.get("original_reference_range_text"),
                         evidence.get("original_report_date_text"), evidence["extraction_method"], evidence["validation_state"], timestamp),
                    )
                self._revision(db, owner_id, report_id, observation_id, "extraction", None, None, values, timestamp)
            db.execute(
                "UPDATE medical_documents SET processing_status='ready', extraction_error_code=NULL WHERE owner_id=? AND document_id=?",
                (owner_id, document_id),
            )
            return True

    @staticmethod
    def _revision(db: sqlite3.Connection, owner_id: str, report_id: str, observation_id: str | None, actor: str, reason: str | None, previous: Any, new: Any, timestamp: str) -> None:
        revision_id = uuid.uuid4().hex
        current = db.execute(
            "SELECT COALESCE(MAX(revision_number),0)+1 FROM medical_revisions WHERE owner_id=? AND report_id=? AND observation_id IS ?",
            (owner_id, report_id, observation_id),
        ).fetchone()[0]
        db.execute(
            """INSERT INTO medical_revisions(owner_id,revision_id,report_id,observation_id,revision_number,actor,created_at,reason,previous_snapshot,new_snapshot)
            VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (owner_id, revision_id, report_id, observation_id, current, actor, timestamp, reason,
             json.dumps(previous, separators=(",", ":"), default=str) if previous is not None else None,
             json.dumps(new, separators=(",", ":"), default=str)),
        )

    def list_reports(self, owner_id: str, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute(
                """SELECT r.*,d.document_id,d.original_filename,d.file_type,d.file_size,d.processing_status,d.extraction_error_code,
                d.uploaded_at,d.page_count FROM medical_reports r JOIN medical_documents d
                ON d.owner_id=r.owner_id AND d.document_id=r.source_document_id AND d.deletion_state IS NULL
                WHERE r.owner_id=? ORDER BY d.uploaded_at DESC LIMIT ?""",
                (owner_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_documents(self, owner_id: str, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute("""SELECT d.* FROM medical_documents d WHERE d.owner_id=? AND d.deletion_state IS NULL
                AND NOT EXISTS (SELECT 1 FROM medical_prescriptions p
                    WHERE p.owner_id=d.owner_id AND p.source_document_id=d.document_id)
                ORDER BY d.uploaded_at DESC LIMIT ?""", (owner_id, limit)).fetchall()
        return [dict(row) for row in rows]

    def report(self, owner_id: str, report_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute(
                """SELECT r.*,d.document_id,d.original_filename,d.file_type,d.file_size,d.processing_status,d.extraction_error_code,d.page_count
                FROM medical_reports r JOIN medical_documents d ON d.owner_id=r.owner_id AND d.document_id=r.source_document_id AND d.deletion_state IS NULL
                WHERE r.owner_id=? AND r.report_id=?""",
                (owner_id, report_id),
            ).fetchone()
            if row is None:
                return None
            report = dict(row)
            telemetry_revision = db.execute(
                "SELECT new_snapshot FROM medical_revisions WHERE owner_id=? AND report_id=? AND observation_id IS NULL ORDER BY revision_number DESC LIMIT 1",
                (owner_id, report_id),
            ).fetchone()
            if telemetry_revision is not None:
                try:
                    snapshot = json.loads(telemetry_revision["new_snapshot"] or "{}")
                    report["processing_telemetry"] = snapshot.get("processing_telemetry", {})
                    report["extraction_diagnostics"] = snapshot.get("extraction_diagnostics", {"reconciliation_events": []})
                except (TypeError, json.JSONDecodeError):
                    report["processing_telemetry"] = {}
            observations = db.execute(
                "SELECT * FROM medical_observations WHERE owner_id=? AND report_id=? ORDER BY rowid",
                (owner_id, report_id),
            ).fetchall()
            result = []
            for observation in observations:
                item = dict(observation)
                item["comparison_reason_codes"] = json.loads(item["comparison_reason_codes"] or "[]")
                item["evidence"] = [dict(evidence) for evidence in db.execute(
                    "SELECT * FROM medical_evidence WHERE owner_id=? AND report_id=? AND observation_id=? ORDER BY rowid",
                    (owner_id, report_id, item["observation_id"]),
                )]
                item["measurement_context"] = self.observation_context(owner_id, item["observation_id"]) or []
                result.append(item)
            report["observations"] = result
            report["evidence"] = [dict(evidence) for evidence in db.execute(
                "SELECT * FROM medical_evidence WHERE owner_id=? AND report_id=? AND observation_id IS NULL ORDER BY rowid",
                (owner_id, report_id),
            )]
        return report

    def observation(self, owner_id: str, observation_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute("""SELECT o.* FROM medical_observations o JOIN medical_reports r
                ON r.owner_id=o.owner_id AND r.report_id=o.report_id JOIN medical_documents d
                ON d.owner_id=r.owner_id AND d.document_id=r.source_document_id
                WHERE o.owner_id=? AND o.observation_id=? AND d.deletion_state IS NULL""",
                (owner_id, observation_id)).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["comparison_reason_codes"] = json.loads(item["comparison_reason_codes"] or "[]")
        return item

    @staticmethod
    def _context_source_is_supported(key: str, state: str, value: str | None, source_text: str) -> bool:
        normalized_quote = " ".join(source_text.casefold().split())
        if key == "fasting_state":
            quote = normalized_quote.replace("-", " ").replace("_", " ")
            expected = "non fasting" if value == "non_fasting" else "fasting"
            return expected in quote and not (value == "fasting" and "non fasting" in quote)
        if key == "collected_at" and value:
            try:
                datetime_value = datetime.fromisoformat(value)
            except ValueError:
                return False
            if datetime_value.utcoffset() is None:
                return False
            return value.casefold() in normalized_quote
        if state == "not_applicable":
            return "not applicable" in normalized_quote or "n/a" in normalized_quote
        if value is None:
            return True
        return " ".join(value.casefold().split()) in normalized_quote

    def observation_context(self, owner_id: str, observation_id: str) -> list[dict[str, Any]] | None:
        """Read context only through an owner-scoped observation in its source record."""
        with self.connect() as db:
            observation = db.execute(
                """SELECT o.report_id FROM medical_observations o
                JOIN medical_reports r ON r.owner_id=o.owner_id AND r.report_id=o.report_id
                JOIN medical_documents d ON d.owner_id=r.owner_id AND d.document_id=r.source_document_id
                WHERE o.owner_id=? AND o.observation_id=? AND d.deletion_state IS NULL""",
                (owner_id, observation_id),
            ).fetchone()
            if observation is None:
                return None
            rows = db.execute(
                "SELECT * FROM medical_observation_context WHERE owner_id=? AND observation_id=? ORDER BY context_key",
                (owner_id, observation_id),
            ).fetchall()
            result: list[dict[str, Any]] = []
            for row in rows:
                def load_evidence(evidence_id: str | None) -> dict[str, Any] | None:
                    if not evidence_id:
                        return None
                    evidence = db.execute(
                        """SELECT e.evidence_id,e.source_document_id,e.page_number,e.section_heading,e.table_heading,
                        e.original_extracted_text,e.validation_state,d.original_filename
                        FROM medical_evidence e JOIN medical_documents d
                          ON d.owner_id=e.owner_id AND d.document_id=e.source_document_id
                        WHERE e.owner_id=? AND e.evidence_id=? AND e.observation_id=?""",
                        (owner_id, evidence_id, observation_id),
                    ).fetchone()
                    return dict(evidence) if evidence is not None else None
                item = dict(row)
                item["original_evidence"] = load_evidence(row["original_evidence_id"])
                item["current_evidence"] = load_evidence(row["current_evidence_id"])
                result.append(item)
        return result

    def save_observation_context(
        self, owner_id: str, record_id: str, observation_id: str, update: ContextUpdate,
    ) -> dict[str, Any] | None:
        timestamp = _now()
        value = update.value
        if update.context_key == "fasting_state" and update.state == "present" and value not in {"fasting", "non_fasting"}:
            raise ValueError("Unsupported fasting-state value")
        if update.context_key == "collected_at" and update.state == "present":
            try:
                collected = datetime.fromisoformat(value or "")
            except ValueError as exc:
                raise ValueError("Collection datetime must use an ISO datetime with an explicit timezone") from exc
            if collected.utcoffset() is None:
                raise ValueError("Collection datetime must use an ISO datetime with an explicit timezone")
        if update.context_key == "documented_conditions" and update.state == "present":
            value = json.dumps([part.strip() for part in (value or "").split(";") if part.strip()])
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            observation = db.execute(
                """SELECT o.report_id,r.source_document_id FROM medical_observations o
                JOIN medical_reports r ON r.owner_id=o.owner_id AND r.report_id=o.report_id
                JOIN medical_documents d ON d.owner_id=r.owner_id AND d.document_id=r.source_document_id
                WHERE o.owner_id=? AND r.record_id=? AND o.observation_id=? AND d.deletion_state IS NULL""",
                (owner_id, record_id, observation_id),
            ).fetchone()
            if observation is None:
                return None
            evidence_id = update.evidence_id if update.origin == "source_document" else None
            if evidence_id:
                evidence = db.execute(
                    """SELECT original_extracted_text,validation_state,source_document_id FROM medical_evidence
                    WHERE owner_id=? AND evidence_id=? AND observation_id=? AND report_id=?""",
                    (owner_id, evidence_id, observation_id, observation["report_id"]),
                ).fetchone()
                if (evidence is None or evidence["validation_state"] != "validated"
                        or evidence["source_document_id"] != observation["source_document_id"]
                        or update.source_text not in evidence["original_extracted_text"]
                        or not self._context_source_is_supported(update.context_key, update.state, update.value, update.source_text or "")):
                    raise ValueError("Context value is not supported by validated evidence for this observation")
            previous_row = db.execute(
                "SELECT * FROM medical_observation_context WHERE owner_id=? AND observation_id=? AND context_key=?",
                (owner_id, observation_id, update.context_key),
            ).fetchone()
            if previous_row is not None and not update.reason:
                raise ValueError("A context correction requires a reason")
            previous = dict(previous_row) if previous_row is not None else None
            original_state = previous["original_state"] if previous else (update.state if evidence_id else "unknown")
            original_value = previous["original_value"] if previous else (value if evidence_id else None)
            original_text = previous["original_text"] if previous else (update.source_text if evidence_id else None)
            original_evidence = previous["original_evidence_id"] if previous else evidence_id
            revision = int(previous["current_revision"]) + 1 if previous else 1
            current = {
                "owner_id": owner_id, "observation_id": observation_id, "context_key": update.context_key,
                "original_state": original_state, "original_value": original_value,
                "original_text": original_text, "original_evidence_id": original_evidence,
                "current_state": update.state, "current_value": value,
                "current_text": update.source_text if evidence_id else update.value,
                "current_origin": update.origin, "current_evidence_id": evidence_id,
                "confirmation_state": "unconfirmed", "confirmed_by_owner_id": None, "confirmed_at": None,
                "current_revision": revision, "created_at": previous["created_at"] if previous else timestamp,
                "updated_at": timestamp,
            }
            db.execute(
                """INSERT INTO medical_observation_context(
                owner_id,observation_id,context_key,original_state,original_value,original_text,original_evidence_id,
                current_state,current_value,current_text,current_origin,current_evidence_id,confirmation_state,
                confirmed_by_owner_id,confirmed_at,current_revision,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(owner_id,observation_id,context_key) DO UPDATE SET
                current_state=excluded.current_state,current_value=excluded.current_value,current_text=excluded.current_text,
                current_origin=excluded.current_origin,current_evidence_id=excluded.current_evidence_id,
                confirmation_state='unconfirmed',confirmed_by_owner_id=NULL,confirmed_at=NULL,
                current_revision=excluded.current_revision,updated_at=excluded.updated_at""",
                tuple(current[key] for key in (
                    "owner_id", "observation_id", "context_key", "original_state", "original_value", "original_text",
                    "original_evidence_id", "current_state", "current_value", "current_text", "current_origin",
                    "current_evidence_id", "confirmation_state", "confirmed_by_owner_id", "confirmed_at",
                    "current_revision", "created_at", "updated_at",
                )),
            )
            updated = dict(db.execute(
                "SELECT * FROM medical_observation_context WHERE owner_id=? AND observation_id=? AND context_key=?",
                (owner_id, observation_id, update.context_key),
            ).fetchone())
            self._revision(db, owner_id, observation["report_id"], observation_id, "user_confirmation",
                           update.reason or "recorded measurement context", previous, updated, timestamp)
        return updated

    def confirm_observation_context(self, owner_id: str, observation_id: str, context_key: str) -> dict[str, Any] | None:
        timestamp = _now()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT c.*,o.report_id FROM medical_observation_context c
                JOIN medical_observations o ON o.owner_id=c.owner_id AND o.observation_id=c.observation_id
                JOIN medical_reports r ON r.owner_id=o.owner_id AND r.report_id=o.report_id
                JOIN medical_documents d ON d.owner_id=r.owner_id AND d.document_id=r.source_document_id
                WHERE c.owner_id=? AND c.observation_id=? AND c.context_key=? AND d.deletion_state IS NULL""",
                (owner_id, observation_id, context_key),
            ).fetchone()
            if row is None:
                return None
            evidence = None
            if row["current_evidence_id"]:
                evidence = db.execute(
                    """SELECT validation_state FROM medical_evidence
                    WHERE owner_id=? AND evidence_id=? AND observation_id=?""",
                    (owner_id, row["current_evidence_id"], observation_id),
                ).fetchone()
            if row["current_state"] not in {"present", "not_applicable"}:
                raise ValueError("Unknown or ambiguous context cannot be confirmed")
            if row["current_origin"] == "source_document" and (evidence is None or evidence["validation_state"] != "validated"):
                raise ValueError("Source context requires validated same-observation evidence")
            previous = dict(row)
            state = "confirmed" if row["current_origin"] == "source_document" and row["current_value"] == row["original_value"] else "corrected"
            db.execute(
                """UPDATE medical_observation_context SET confirmation_state=?,confirmed_by_owner_id=?,confirmed_at=?,
                current_revision=current_revision+1,updated_at=? WHERE owner_id=? AND observation_id=? AND context_key=?""",
                (state, owner_id, timestamp, timestamp, owner_id, observation_id, context_key),
            )
            updated = dict(db.execute(
                "SELECT * FROM medical_observation_context WHERE owner_id=? AND observation_id=? AND context_key=?",
                (owner_id, observation_id, context_key),
            ).fetchone())
            self._revision(db, owner_id, row["report_id"], observation_id, "user_confirmation",
                           "confirmed measurement context", previous, updated, timestamp)
        return updated

    def save_prescription(self, owner_id: str, record_id: str, candidate: PrescriptionCandidate | dict[str, Any],
                          *, diagnostics: dict[str, Any] | None = None) -> dict[str, Any] | None:
        candidate = PrescriptionCandidate.model_validate(candidate)
        if candidate.owner_id != owner_id or candidate.record_id != record_id:
            raise ValueError("Prescription owner and record must match the authenticated scope")
        timestamp = _now()
        header = {
            "prescription_id": candidate.prescription_id, "owner_id": owner_id, "record_id": record_id,
            "source_document_id": candidate.source_document_id,
            "prescriber_state": candidate.prescriber.state,
            "prescriber_original_text": candidate.prescriber.original_text if candidate.prescriber.state == "present" else None,
            "written_date_state": candidate.written_date.state,
            "written_date": candidate.written_date.value.isoformat() if candidate.written_date.value else None,
            "written_date_original_text": candidate.written_date.original_text,
            "original_instruction_text": candidate.original_instruction_text,
            "confirmation_state": candidate.confirmation.state,
            "confirmed_by_owner_id": candidate.confirmation.confirmed_by_owner_id,
            "confirmed_at": candidate.confirmation.confirmed_at.isoformat() if candidate.confirmation.confirmed_at else None,
            "current_revision": 1, "created_at": timestamp, "updated_at": timestamp,
        }
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            source = db.execute(
                "SELECT processing_status FROM medical_documents WHERE owner_id=? AND record_id=? AND document_id=? AND deletion_state IS NULL",
                (owner_id, record_id, candidate.source_document_id),
            ).fetchone()
            if source is None:
                raise ValueError("Prescription source document is not part of this owner's selected record")
            existing = db.execute("SELECT record_id,source_document_id FROM medical_prescriptions WHERE owner_id=? AND prescription_id=?",
                                  (owner_id, candidate.prescription_id)).fetchone()
            if existing is not None:
                if (existing["record_id"] != record_id or existing["source_document_id"] != candidate.source_document_id
                        or source["processing_status"] not in {"queued", "processing"}):
                    raise ValueError("A completed prescription cannot be replaced by a new extraction")
                db.execute("""UPDATE medical_prescriptions SET prescriber_state=?,prescriber_original_text=?,
                    written_date_state=?,written_date=?,written_date_original_text=?,original_instruction_text=?,
                    confirmation_state='unconfirmed',confirmed_by_owner_id=NULL,confirmed_at=NULL,
                    current_revision=current_revision+1,updated_at=? WHERE owner_id=? AND prescription_id=?""",
                    (header["prescriber_state"], header["prescriber_original_text"], header["written_date_state"],
                     header["written_date"], header["written_date_original_text"], header["original_instruction_text"],
                     timestamp, owner_id, candidate.prescription_id))
                db.execute("DELETE FROM medical_prescription_header_fields WHERE owner_id=? AND prescription_id=?",
                           (owner_id,candidate.prescription_id))
                db.execute("DELETE FROM medical_prescription_evidence WHERE owner_id=? AND prescription_id=?",
                           (owner_id, candidate.prescription_id))
                db.execute("DELETE FROM medical_prescribed_medications WHERE owner_id=? AND prescription_id=?",
                           (owner_id, candidate.prescription_id))
            else:
                db.execute(
                    """INSERT INTO medical_prescriptions(owner_id,prescription_id,record_id,source_document_id,
                    prescriber_state,prescriber_original_text,written_date_state,written_date,written_date_original_text,
                    original_instruction_text,confirmation_state,confirmed_by_owner_id,confirmed_at,current_revision,created_at,updated_at)
                    VALUES(:owner_id,:prescription_id,:record_id,:source_document_id,:prescriber_state,:prescriber_original_text,
                    :written_date_state,:written_date,:written_date_original_text,:original_instruction_text,
                    :confirmation_state,:confirmed_by_owner_id,:confirmed_at,:current_revision,:created_at,:updated_at)""", header,
                )
            for ordinal, medicine in enumerate(candidate.medicines):
                original_json = medicine.model_dump_json(exclude={"corrections"})
                db.execute(
                    """INSERT INTO medical_prescribed_medications(owner_id,medication_candidate_id,prescription_id,
                    candidate_ordinal,candidate_schema_version,original_candidate_json,current_candidate_json,
                    confirmation_state,confirmed_by_owner_id,confirmed_at,current_revision,created_at,updated_at)
                    VALUES(?,?,?,?,1,?,?,?,?,?,1,?,?)""",
                    (owner_id, medicine.medication_candidate_id, candidate.prescription_id, ordinal, original_json,
                     original_json, medicine.confirmation.state, medicine.confirmation.confirmed_by_owner_id,
                     medicine.confirmation.confirmed_at.isoformat() if medicine.confirmation.confirmed_at else None,
                     timestamp, timestamp),
                )
            evidence_rows: list[tuple[Any, ...]] = []

            def add_evidence(items: tuple[Any, ...], field_key: str, medication_id: str | None) -> None:
                for item in items:
                    evidence_rows.append((owner_id, uuid.uuid4().hex, candidate.prescription_id, record_id,
                        candidate.source_document_id, medication_id, field_key, item.page_number,
                        item.section_heading, item.exact_source_text, item.extraction_method,
                        item.validation_state, timestamp))

            add_evidence(candidate.evidence, "prescription", None)
            add_evidence(candidate.prescriber.evidence, "prescriber", None)
            add_evidence(candidate.written_date.evidence, "written_date", None)
            for medicine in candidate.medicines:
                for field_key in ("original_medicine_name", "strength", "prescribed_dose", "dosage_form", "route",
                                  "frequency", "duration", "explicit_start_date", "explicit_end_date", "doctor_instructions"):
                    add_evidence(getattr(medicine, field_key).evidence, field_key, medicine.medication_candidate_id)
                add_evidence(medicine.evidence, "medication", medicine.medication_candidate_id)
            db.executemany(
                """INSERT INTO medical_prescription_evidence(owner_id,prescription_evidence_id,prescription_id,
                record_id,source_document_id,medication_candidate_id,field_key,page_number,section_heading,
                exact_source_text,extraction_method,validation_state,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                evidence_rows,
            )
            self._save_prescription_header_fields(db, owner_id, candidate, timestamp)
            self._prescription_revision(db, owner_id, candidate.prescription_id, None, "extraction", None, None,
                                        {**header, "extraction_diagnostics": diagnostics or {}}, timestamp)
            for medicine in candidate.medicines:
                snapshot = medicine.model_dump(mode="json", exclude={"corrections"})
                self._prescription_revision(db, owner_id, candidate.prescription_id, medicine.medication_candidate_id,
                    "extraction", None, None, snapshot, timestamp)
        return self.get_prescription(owner_id, record_id, candidate.prescription_id) or {}

    @staticmethod
    def _header_evidence(db: sqlite3.Connection, owner_id: str, prescription_id: str,
                         field_key: str) -> sqlite3.Row | None:
        return db.execute(
            """SELECT * FROM medical_prescription_evidence
            WHERE owner_id=? AND prescription_id=? AND field_key=? AND validation_state='validated'
            ORDER BY page_number IS NULL,page_number,created_at,prescription_evidence_id LIMIT 1""",
            (owner_id, prescription_id, field_key),
        ).fetchone()

    @classmethod
    def _save_prescription_header_fields(cls, db: sqlite3.Connection, owner_id: str,
                                         candidate: PrescriptionCandidate, timestamp: str) -> None:
        values = {
            "prescriber": (candidate.prescriber.state,
                           candidate.prescriber.value if candidate.prescriber.state == "present" else None),
            "written_date": (candidate.written_date.state,
                             candidate.written_date.value.isoformat() if candidate.written_date.value else None),
        }
        for field_key, (state, value) in values.items():
            evidence = cls._header_evidence(db, owner_id, candidate.prescription_id, field_key)
            if state == "present" and evidence is None:
                raise ValueError(f"A source-supported {field_key} value requires validated field evidence")
            source_text = str(evidence["exact_source_text"]) if evidence is not None else None
            evidence_id = str(evidence["prescription_evidence_id"]) if evidence is not None else None
            if state == "present" and value is not None:
                supported = (value.casefold() in (source_text or "").casefold()
                             if field_key == "prescriber" else value in (source_text or ""))
                if not supported:
                    raise ValueError(f"A source-supported {field_key} value must occur in its exact source evidence")
            db.execute(
                """INSERT INTO medical_prescription_header_fields
                (owner_id,prescription_id,field_key,original_state,original_value,original_source_text,
                 original_evidence_id,current_state,current_value,current_source_text,current_evidence_id,
                 value_origin,confirmation_state,confirmed_by_owner_id,confirmed_at,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?, 'source_document','unconfirmed',NULL,NULL,?,?)""",
                (owner_id,candidate.prescription_id,field_key,state,value,source_text,evidence_id,
                 state,value,source_text,evidence_id,timestamp,timestamp),
            )
            snapshot = {"field_key": field_key, "state": state, "value": value,
                        "value_origin": "source_document", "evidence_id": evidence_id,
                        "source_text": source_text, "confirmation_state": "unconfirmed"}
            db.execute(
                """INSERT INTO medical_prescription_header_revisions
                (owner_id,revision_id,prescription_id,field_key,revision_number,actor,reason,
                 previous_snapshot_json,new_snapshot_json,source_evidence_id,created_at)
                VALUES(?,?,?,?,1,'extraction',NULL,NULL,?,?,?)""",
                (owner_id,uuid.uuid4().hex,candidate.prescription_id,field_key,
                 json.dumps(snapshot,separators=(",",":")),evidence_id,timestamp),
            )

    @staticmethod
    def _header_snapshot(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        return {key: row[key] for key in (
            "field_key", "original_state", "original_value", "original_source_text", "original_evidence_id",
            "current_state", "current_value", "current_source_text", "current_evidence_id", "value_origin",
            "confirmation_state", "confirmed_by_owner_id", "confirmed_at",
        )}

    def _append_header_revision(self, db: sqlite3.Connection, owner_id: str, prescription_id: str,
                                field_key: str, actor: str, reason: str | None,
                                previous: dict[str, Any] | None, current: dict[str, Any],
                                evidence_id: str | None, timestamp: str) -> None:
        revision_number = int(db.execute(
            """SELECT COALESCE(MAX(revision_number),0)+1 FROM medical_prescription_header_revisions
            WHERE owner_id=? AND prescription_id=? AND field_key=?""",
            (owner_id,prescription_id,field_key),
        ).fetchone()[0])
        db.execute(
            """INSERT INTO medical_prescription_header_revisions
            (owner_id,revision_id,prescription_id,field_key,revision_number,actor,reason,
             previous_snapshot_json,new_snapshot_json,source_evidence_id,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (owner_id,uuid.uuid4().hex,prescription_id,field_key,revision_number,actor,reason,
             json.dumps(previous,separators=(",",":")) if previous is not None else None,
             json.dumps(current,separators=(",",":")),evidence_id,timestamp),
        )

    def correct_prescription_header(self, owner_id: str, record_id: str, prescription_id: str,
                                    field_key: str, correction: PrescriptionHeaderCorrection) -> dict[str, Any] | None:
        if field_key not in {"prescriber", "written_date"}:
            raise ValueError("This prescription header field cannot be corrected")
        value = correction.value.strip()
        if field_key == "written_date":
            try:
                value = date.fromisoformat(value).isoformat()
            except ValueError as error:
                raise ValueError("Written prescription date must be a valid YYYY-MM-DD date") from error
        timestamp = _now()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT h.* FROM medical_prescription_header_fields h
                JOIN medical_prescriptions p ON p.owner_id=h.owner_id AND p.prescription_id=h.prescription_id
                JOIN medical_documents d ON d.owner_id=p.owner_id AND d.document_id=p.source_document_id
                WHERE h.owner_id=? AND p.record_id=? AND h.prescription_id=? AND h.field_key=? AND d.deletion_state IS NULL""",
                (owner_id,record_id,prescription_id,field_key),
            ).fetchone()
            if row is None:
                return None
            evidence_id = correction.source_evidence_id
            source_text = None
            value_origin = "user_entered"
            if evidence_id is not None:
                evidence = db.execute(
                    """SELECT e.* FROM medical_prescription_evidence e
                    JOIN medical_prescriptions p ON p.owner_id=e.owner_id AND p.prescription_id=e.prescription_id
                    WHERE e.owner_id=? AND p.record_id=? AND e.prescription_id=?
                      AND e.prescription_evidence_id=? AND e.field_key=?
                      AND e.validation_state='validated' AND e.source_document_id=p.source_document_id""",
                    (owner_id,record_id,prescription_id,evidence_id,field_key),
                ).fetchone()
                if evidence is None:
                    raise ValueError("Supporting evidence is not validated for this prescription header field")
                source_text = str(evidence["exact_source_text"])
                if field_key == "prescriber" and value.casefold() not in source_text.casefold():
                    raise ValueError("Source-supported prescriber correction must appear in the selected source evidence")
                if field_key == "written_date" and value not in source_text:
                    raise ValueError("Source-supported date correction must appear in the selected source evidence")
                value_origin = "source_document"
            previous = self._header_snapshot(row)
            db.execute(
                """UPDATE medical_prescription_header_fields
                SET current_state='present',current_value=?,current_source_text=?,current_evidence_id=?,
                    value_origin=?,confirmation_state='unconfirmed',confirmed_by_owner_id=NULL,
                    confirmed_at=NULL,updated_at=?
                WHERE owner_id=? AND prescription_id=? AND field_key=?""",
                (value,source_text,evidence_id,value_origin,timestamp,owner_id,prescription_id,field_key),
            )
            updated_row = db.execute(
                "SELECT * FROM medical_prescription_header_fields WHERE owner_id=? AND prescription_id=? AND field_key=?",
                (owner_id,prescription_id,field_key),
            ).fetchone()
            assert updated_row is not None
            current = self._header_snapshot(updated_row)
            self._append_header_revision(db,owner_id,prescription_id,field_key,"user_confirmation",
                                         correction.reason,previous,current,evidence_id,timestamp)
        return self.get_prescription(owner_id,record_id,prescription_id)

    def confirm_prescription_header(self, owner_id: str, record_id: str, prescription_id: str,
                                    field_key: str) -> dict[str, Any] | None:
        if field_key not in {"prescriber", "written_date"}:
            raise ValueError("This prescription header field cannot be confirmed")
        timestamp = _now()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT h.* FROM medical_prescription_header_fields h
                JOIN medical_prescriptions p ON p.owner_id=h.owner_id AND p.prescription_id=h.prescription_id
                JOIN medical_documents d ON d.owner_id=p.owner_id AND d.document_id=p.source_document_id
                WHERE h.owner_id=? AND p.record_id=? AND h.prescription_id=? AND h.field_key=? AND d.deletion_state IS NULL""",
                (owner_id,record_id,prescription_id,field_key),
            ).fetchone()
            if row is None:
                return None
            if row["current_state"] == "present":
                evidence = db.execute(
                    """SELECT validation_state FROM medical_prescription_evidence
                    WHERE owner_id=? AND prescription_id=? AND prescription_evidence_id=? AND field_key=?""",
                    (owner_id,prescription_id,row["current_evidence_id"],field_key),
                ).fetchone() if row["current_evidence_id"] else None
                if row["value_origin"] == "source_document" and (evidence is None or evidence["validation_state"] != "validated"):
                    raise ValueError("Source-supported present header values require validated field evidence")
            previous = self._header_snapshot(row)
            unchanged = (row["current_state"] == row["original_state"]
                         and row["current_value"] == row["original_value"]
                         and row["value_origin"] == "source_document")
            confirmation_state = "confirmed" if unchanged else "corrected"
            db.execute(
                """UPDATE medical_prescription_header_fields
                SET confirmation_state=?,confirmed_by_owner_id=?,confirmed_at=?,updated_at=?
                WHERE owner_id=? AND prescription_id=? AND field_key=?""",
                (confirmation_state,owner_id,timestamp,timestamp,owner_id,prescription_id,field_key),
            )
            updated_row = db.execute(
                "SELECT * FROM medical_prescription_header_fields WHERE owner_id=? AND prescription_id=? AND field_key=?",
                (owner_id,prescription_id,field_key),
            ).fetchone()
            assert updated_row is not None
            current = self._header_snapshot(updated_row)
            self._append_header_revision(db,owner_id,prescription_id,field_key,"user_confirmation",
                "owner reviewed header value; this is not clinical verification",previous,current,
                row["current_evidence_id"],timestamp)
        return self.get_prescription(owner_id,record_id,prescription_id)

    @staticmethod
    def _prescription_revision(
        db: sqlite3.Connection, owner_id: str, prescription_id: str, medication_id: str | None,
        actor: str, reason: str | None, previous: Any, new: Any, timestamp: str,
    ) -> None:
        revision = db.execute(
            """SELECT COALESCE(MAX(revision_number),0)+1 FROM medical_prescription_revisions
            WHERE owner_id=? AND prescription_id=? AND medication_candidate_id IS ?""",
            (owner_id, prescription_id, medication_id),
        ).fetchone()[0]
        db.execute(
            """INSERT INTO medical_prescription_revisions(owner_id,revision_id,prescription_id,medication_candidate_id,
            revision_number,actor,reason,previous_snapshot_json,new_snapshot_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (owner_id, uuid.uuid4().hex, prescription_id, medication_id, revision, actor, reason,
             json.dumps(previous, separators=(",", ":"), default=str) if previous is not None else None,
             json.dumps(new, separators=(",", ":"), default=str), timestamp),
        )

    def get_prescription(self, owner_id: str, record_id: str, prescription_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute(
                """SELECT p.*,d.document_id,d.original_filename,d.file_type,d.file_size,d.uploaded_at,
                d.processing_status,d.extraction_error_code,d.page_count FROM medical_prescriptions p
                JOIN medical_documents d ON d.owner_id=p.owner_id AND d.document_id=p.source_document_id AND d.deletion_state IS NULL
                WHERE p.owner_id=? AND p.record_id=? AND p.prescription_id=?""",
                (owner_id, record_id, prescription_id),
            ).fetchone()
            if row is None:
                return None
            result = dict(row)
            result["medications"] = []
            for medicine_row in db.execute(
                """SELECT * FROM medical_prescribed_medications
                WHERE owner_id=? AND prescription_id=? ORDER BY candidate_ordinal""",
                (owner_id, prescription_id),
            ).fetchall():
                medicine = dict(medicine_row)
                medicine["original_candidate"] = json.loads(medicine.pop("original_candidate_json"))
                medicine["current_candidate"] = json.loads(medicine.pop("current_candidate_json"))
                medicine["original_candidate"].setdefault("corrections", [])
                medicine["current_candidate"].setdefault("corrections", [])
                medicine["evidence"] = [dict(item) for item in db.execute(
                    """SELECT * FROM medical_prescription_evidence WHERE owner_id=? AND prescription_id=?
                    AND medication_candidate_id=? ORDER BY page_number,field_key""",
                    (owner_id, prescription_id, medicine_row["medication_candidate_id"]),
                )]
                medicine["revisions"] = [dict(item) for item in db.execute(
                    """SELECT revision_number,actor,reason,previous_snapshot_json,new_snapshot_json,created_at
                    FROM medical_prescription_revisions WHERE owner_id=? AND prescription_id=?
                    AND medication_candidate_id=? ORDER BY revision_number""",
                    (owner_id, prescription_id, medicine_row["medication_candidate_id"]),
                )]
                result["medications"].append(medicine)
            result["evidence"] = [dict(item) for item in db.execute(
                """SELECT * FROM medical_prescription_evidence WHERE owner_id=? AND prescription_id=?
                AND medication_candidate_id IS NULL ORDER BY page_number,field_key""",
                (owner_id, prescription_id),
            )]
            result["header_fields"] = {}
            for header_row in db.execute(
                """SELECT * FROM medical_prescription_header_fields
                WHERE owner_id=? AND prescription_id=? ORDER BY field_key""",
                (owner_id,prescription_id),
            ).fetchall():
                header_payload = dict(header_row)
                header_fields = set(PrescriptionHeaderReview.model_fields)
                header = PrescriptionHeaderReview.model_validate(
                    {key: value for key, value in header_payload.items() if key in header_fields}
                ).model_dump(mode="json")
                header["evidence"] = [{key: item[key] for key in (
                    "prescription_evidence_id", "field_key", "page_number", "section_heading",
                    "exact_source_text", "extraction_method", "validation_state", "created_at",
                )} for item in db.execute(
                    """SELECT * FROM medical_prescription_evidence
                    WHERE owner_id=? AND prescription_id=? AND field_key=?
                    ORDER BY page_number IS NULL,page_number,created_at,prescription_evidence_id""",
                    (owner_id,prescription_id,header["field_key"]),
                )]
                header["revisions"] = [dict(item) for item in db.execute(
                    """SELECT revision_number,actor,reason,previous_snapshot_json,new_snapshot_json,
                       source_evidence_id,created_at FROM medical_prescription_header_revisions
                    WHERE owner_id=? AND prescription_id=? AND field_key=? ORDER BY revision_number""",
                    (owner_id,prescription_id,header["field_key"]),
                )]
                result["header_fields"][header["field_key"]] = header
            prescriber_header = result["header_fields"].get("prescriber", {})
            date_header = result["header_fields"].get("written_date", {})
            result["current_prescriber"] = prescriber_header.get("current_value")
            result["current_written_date"] = date_header.get("current_value")
            result["revisions"] = [dict(item) for item in db.execute(
                """SELECT revision_number,actor,reason,previous_snapshot_json,new_snapshot_json,created_at
                FROM medical_prescription_revisions WHERE owner_id=? AND prescription_id=?
                AND medication_candidate_id IS NULL ORDER BY revision_number""",
                (owner_id, prescription_id),
            )]
            if result["revisions"]:
                try:
                    snapshots = [json.loads(item["new_snapshot_json"] or "{}") for item in result["revisions"]]
                    extracted_snapshot = next((item for item in reversed(snapshots) if "extraction_diagnostics" in item), {})
                    result["extraction_diagnostics"] = extracted_snapshot.get("extraction_diagnostics", {})
                    result["header_corrections"] = []
                except (json.JSONDecodeError, TypeError):
                    result["extraction_diagnostics"] = {}
                    result["header_corrections"] = []
        return result

    def list_prescriptions(self, owner_id: str, record_id: str, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        if not 1 <= limit <= 100 or not 0 <= offset <= 100_000:
            raise ValueError("Prescription page bounds are invalid")
        with self.connect() as db:
            rows = db.execute(
                "SELECT prescription_id FROM medical_prescriptions WHERE owner_id=? AND record_id=? ORDER BY written_date DESC,prescription_id LIMIT ? OFFSET ?",
                (owner_id, record_id, limit, offset),
            ).fetchall()
        return [item for row in rows if (item := self.get_prescription(owner_id, record_id, row["prescription_id"])) is not None]

    def count_prescriptions(self, owner_id: str, record_id: str) -> int:
        with self.connect() as db:
            row = db.execute("SELECT COUNT(*) FROM medical_prescriptions WHERE owner_id=? AND record_id=?",
                             (owner_id, record_id)).fetchone()
        return int(row[0])

    def recover_interrupted_prescriptions(self) -> int:
        """Fail closed on queued/running prescription work left by a prior process."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                """SELECT d.owner_id,d.document_id FROM medical_documents d
                WHERE d.deletion_state IS NULL AND d.processing_status IN ('queued','processing') AND EXISTS (
                    SELECT 1 FROM medical_prescriptions p
                    WHERE p.owner_id=d.owner_id AND p.source_document_id=d.document_id
                )"""
            ).fetchall()
            db.executemany(
                """UPDATE medical_documents SET processing_status='failed',extraction_error_code='processing_interrupted'
                WHERE owner_id=? AND document_id=? AND deletion_state IS NULL AND processing_status IN ('queued','processing')""",
                [(row["owner_id"], row["document_id"]) for row in rows],
            )
            return len(rows)

    def prescription_for_document(self, owner_id: str, document_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute("SELECT record_id,prescription_id FROM medical_prescriptions WHERE owner_id=? AND source_document_id=?",
                             (owner_id, document_id)).fetchone()
        if row is None:
            return None
        return self.get_prescription(owner_id, str(row["record_id"]), str(row["prescription_id"]))

    def prescription_source_for_deletion(self, owner_id: str, record_id: str,
                                         prescription_id: str) -> str | None:
        """Resolve only the owner/record-scoped source identity for a pending-delete retry."""
        with self.connect() as db:
            row = db.execute("""SELECT d.document_id FROM medical_prescriptions p
                JOIN medical_documents d ON d.owner_id=p.owner_id AND d.document_id=p.source_document_id
                WHERE p.owner_id=? AND p.record_id=? AND p.prescription_id=?""",
                (owner_id, record_id, prescription_id)).fetchone()
        return str(row[0]) if row else None

    def confirm_prescribed_medication(self, owner_id: str, record_id: str, prescription_id: str,
                                      medication_id: str, reviewed_fields: set[str]) -> dict[str, Any] | None:
        timestamp_dt = datetime.now(UTC)
        timestamp = timestamp_dt.isoformat()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT m.* FROM medical_prescribed_medications m
                JOIN medical_prescriptions p ON p.owner_id=m.owner_id AND p.prescription_id=m.prescription_id
                JOIN medical_documents d ON d.owner_id=p.owner_id AND d.document_id=p.source_document_id
                WHERE m.owner_id=? AND p.record_id=? AND p.prescription_id=? AND m.medication_candidate_id=? AND d.deletion_state IS NULL""",
                (owner_id, record_id, prescription_id, medication_id)).fetchone()
            if row is None:
                return None
            candidate = PrescribedMedicationCandidate.model_validate_json(row["current_candidate_json"])
            names = {"original_medicine_name", "strength", "prescribed_dose", "dosage_form", "route", "frequency",
                     "duration", "explicit_start_date", "explicit_end_date", "doctor_instructions"}
            if reviewed_fields != names:
                raise ValueError("Review each displayed medicine field before confirming this candidate")
            previous = candidate.model_dump(mode="json", exclude={"corrections"})
            updated_candidate = PrescribedMedicationCandidate.model_validate({
                **candidate.model_dump(mode="python"),
                "confirmation": UserConfirmation(state="confirmed", confirmed_by_owner_id=owner_id, confirmed_at=timestamp_dt),
            })
            updated = updated_candidate.model_dump(mode="json")
            db.execute("""UPDATE medical_prescribed_medications SET current_candidate_json=?,confirmation_state='confirmed',
                confirmed_by_owner_id=?,confirmed_at=?,current_revision=current_revision+1,updated_at=?
                WHERE owner_id=? AND medication_candidate_id=?""",
                (updated_candidate.model_dump_json(), owner_id, timestamp, timestamp, owner_id, medication_id))
            self._prescription_revision(db, owner_id, prescription_id, medication_id, "user_confirmation",
                "owner reviewed all displayed fields; this is not clinical verification", previous, updated, timestamp)
        return self.get_prescription(owner_id, record_id, prescription_id)

    def correct_prescribed_medication(self, owner_id: str, record_id: str, prescription_id: str,
                                      medication_id: str, field_name: str, value: str, reason: str) -> dict[str, Any] | None:
        allowed = {"original_medicine_name", "strength", "prescribed_dose", "dosage_form", "route", "frequency",
                   "duration", "explicit_start_date", "explicit_end_date", "doctor_instructions"}
        if field_name not in allowed:
            raise ValueError("This prescription field cannot be corrected")
        timestamp_dt = datetime.now(UTC)
        timestamp = timestamp_dt.isoformat()
        clean_value = value.strip()
        if not clean_value:
            raise ValueError("A correction value is required")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT m.* FROM medical_prescribed_medications m
                JOIN medical_prescriptions p ON p.owner_id=m.owner_id AND p.prescription_id=m.prescription_id
                JOIN medical_documents d ON d.owner_id=p.owner_id AND d.document_id=p.source_document_id
                WHERE m.owner_id=? AND p.record_id=? AND p.prescription_id=? AND m.medication_candidate_id=? AND d.deletion_state IS NULL""",
                (owner_id, record_id, prescription_id, medication_id)).fetchone()
            if row is None:
                return None
            candidate = PrescribedMedicationCandidate.model_validate_json(row["current_candidate_json"])
            previous = candidate.model_dump(mode="json", exclude={"corrections"})
            original = getattr(candidate, field_name)
            parsed: Any = clean_value
            if field_name in {"strength", "prescribed_dose", "duration"}:
                import re
                match = re.fullmatch(r"\s*([+]?(?:\d+(?:\.\d*)?|\.\d+))\s+([A-Za-zµμ%][A-Za-z0-9µμ%./^*-]*(?:\s+[A-Za-z][A-Za-z0-9/-]*)?)\s*", clean_value)
                if not match:
                    raise ValueError("Enter an explicit amount and unit, for example 1 tablet")
                parsed = MedicationQuantity(amount=match.group(1), unit_text=match.group(2))
            elif field_name in {"explicit_start_date", "explicit_end_date"}:
                from datetime import date
                try:
                    parsed = date.fromisoformat(clean_value)
                except ValueError as exc:
                    raise ValueError("Use an explicit ISO date (YYYY-MM-DD)") from exc
            if field_name in {"strength", "prescribed_dose", "duration"}:
                new_text = f"{parsed.amount} {parsed.unit_text}"
            else:
                new_text = parsed.isoformat() if hasattr(parsed, "isoformat") else str(parsed)
            previous_value = str(original.value) if original.value is not None else None
            correction = PrescriptionCorrection(field_name=field_name, previous_value=previous_value,
                corrected_value=new_text, reason=reason.strip(), actor_owner_id=owner_id, corrected_at=timestamp_dt)
            changed_field = PrescriptionField(state="present", value=parsed, original_text=new_text,
                evidence=original.evidence, value_origin="user_entered")
            updated_payload = candidate.model_dump(mode="python")
            updated_payload[field_name] = changed_field
            updated_payload["corrections"] = (*candidate.corrections, correction)
            updated_payload["confirmation"] = UserConfirmation(state="corrected", confirmed_by_owner_id=owner_id,
                confirmed_at=timestamp_dt, correction_reason=reason.strip(), corrected_display_text=new_text[:240])
            updated_candidate = PrescribedMedicationCandidate.model_validate(updated_payload)
            updated = updated_candidate.model_dump(mode="json", exclude={"corrections"})
            db.execute("""UPDATE medical_prescribed_medications SET current_candidate_json=?,confirmation_state='corrected',
                confirmed_by_owner_id=?,confirmed_at=?,current_revision=current_revision+1,updated_at=?
                WHERE owner_id=? AND medication_candidate_id=?""",
                (updated_candidate.model_dump_json(), owner_id, timestamp, timestamp, owner_id, medication_id))
            self._prescription_revision(db, owner_id, prescription_id, medication_id, "user_confirmation", reason.strip(),
                previous, updated, timestamp)
        return self.get_prescription(owner_id, record_id, prescription_id)

    def confirm_observation(self, owner_id: str, observation_id: str) -> dict[str, Any] | None:
        timestamp = _now()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT o.* FROM medical_observations o JOIN medical_reports r
                ON r.owner_id=o.owner_id AND r.report_id=o.report_id JOIN medical_documents d
                ON d.owner_id=r.owner_id AND d.document_id=r.source_document_id
                WHERE o.owner_id=? AND o.observation_id=? AND d.deletion_state IS NULL""", (owner_id, observation_id)).fetchone()
            if row is None:
                return None
            previous = dict(row)
            if row["confirmation_state"] == "unconfirmed":
                db.execute(
                    "UPDATE medical_observations SET confirmation_state='confirmed',confirmed_by_owner_id=?,confirmed_at=?,updated_at=? WHERE owner_id=? AND observation_id=?",
                    (owner_id, timestamp, timestamp, owner_id, observation_id),
                )
                updated = dict(db.execute("SELECT * FROM medical_observations WHERE owner_id=? AND observation_id=?", (owner_id, observation_id)).fetchone())
                self._revision(db, owner_id, row["report_id"], observation_id, "user_confirmation", "confirmed extracted observation", previous, updated, timestamp)
                row = db.execute("SELECT * FROM medical_observations WHERE owner_id=? AND observation_id=?", (owner_id, observation_id)).fetchone()
        return dict(row)

    def correct_observation(self, owner_id: str, observation_id: str, values: dict[str, Any]) -> dict[str, Any] | None:
        timestamp = _now()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT o.* FROM medical_observations o JOIN medical_reports r
                ON r.owner_id=o.owner_id AND r.report_id=o.report_id JOIN medical_documents d
                ON d.owner_id=r.owner_id AND d.document_id=r.source_document_id
                WHERE o.owner_id=? AND o.observation_id=? AND d.deletion_state IS NULL""", (owner_id, observation_id)).fetchone()
            if row is None:
                return None
            previous = dict(row)
            db.execute(
                """UPDATE medical_observations SET current_analyte_name=?,current_result_state=?,current_measurement_text=?,current_numeric_value=?,
                current_qualitative_term=?,current_unit_state=?,current_unit_text=?,comparison_outcome=?,comparison_reason_codes=?,
                confirmation_state='corrected',confirmed_by_owner_id=?,confirmed_at=?,correction_reason=?,correction_display_text=?,updated_at=?
                WHERE owner_id=? AND observation_id=?""",
                (values["analyte_name"], values["result_state"], values["measurement_text"], values.get("numeric_value"),
                 values.get("qualitative_term"), values["unit_state"], values.get("unit_text"), values["comparison_outcome"],
                 json.dumps(values["comparison_reason_codes"]), owner_id, timestamp, values["correction_reason"],
                 values["measurement_text"], timestamp, owner_id, observation_id),
            )
            updated = dict(db.execute("SELECT * FROM medical_observations WHERE owner_id=? AND observation_id=?", (owner_id, observation_id)).fetchone())
            self._revision(db, owner_id, row["report_id"], observation_id, "user_confirmation", values["correction_reason"], previous, updated, timestamp)
            return updated

    def revisions(self, owner_id: str, observation_id: str) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT revision_number,actor,created_at,reason,previous_snapshot,new_snapshot FROM medical_revisions WHERE owner_id=? AND observation_id=? ORDER BY revision_number",
                (owner_id, observation_id),
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_document(self, owner_id: str, document_id: str) -> tuple[str, str] | None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT storage_key,record_id FROM medical_documents WHERE owner_id=? AND document_id=?", (owner_id, document_id)).fetchone()
            if row is None:
                return None
            storage_key, record_id = str(row["storage_key"]), str(row["record_id"])
            # A document deletion must not implicitly delete its collection. The
            # storage key is UNIQUE in the schema; retain a defensive reference
            # check before returning it to the caller for physical file removal.
            referenced = db.execute(
                "SELECT 1 FROM medical_documents WHERE storage_key=? AND NOT (owner_id=? AND document_id=?) LIMIT 1",
                (storage_key, owner_id, document_id),
            ).fetchone()
            if referenced is not None:
                raise ValueError("Medical source file is still referenced")
            db.execute("DELETE FROM medical_documents WHERE owner_id=? AND document_id=?", (owner_id, document_id))
            db.execute(
                """DELETE FROM medical_recovery_owner_cursors
                WHERE owner_id=? AND NOT EXISTS (
                    SELECT 1 FROM medical_documents WHERE owner_id=?
                )""",
                (owner_id, owner_id),
            )
        return storage_key, record_id

    def active_document(self, owner_id: str, document_id: str) -> dict[str, Any] | None:
        """Return an active source; pending deletion rows are reserved for cleanup accessors."""
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM medical_documents WHERE owner_id=? AND document_id=? AND deletion_state IS NULL",
                (owner_id, document_id),
            ).fetchone()
        return dict(row) if row else None

    def deletion_target(self, owner_id: str, record_id: str, document_id: str) -> dict[str, Any] | None:
        """Return cleanup metadata only for the authorized owner's pending source."""
        with self.connect() as db:
            row = db.execute(
                """SELECT owner_id,record_id,document_id,storage_key,deletion_requested_at,
                    deletion_attempt_count,deletion_next_attempt_at,deletion_last_attempt_at,deletion_last_error_code
                    FROM medical_documents WHERE owner_id=? AND record_id=? AND document_id=? AND deletion_state='pending'""",
                (owner_id, record_id, document_id),
            ).fetchone()
        return dict(row) if row else None

    def has_other_storage_references(self, storage_key: str, owner_id: str, document_id: str) -> bool:
        """Check for any other Medical metadata row that references this physical file key."""
        with self.connect() as db:
            row = db.execute(
                """SELECT 1 FROM medical_documents WHERE storage_key=?
                    AND NOT (owner_id=? AND document_id=?) LIMIT 1""",
                (storage_key, owner_id, document_id),
            ).fetchone()
        return row is not None

    def pending_document_deletion(self, owner_id: str, document_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute(
                """SELECT owner_id,record_id,document_id,deletion_state,deletion_requested_at,
                    deletion_attempt_count,deletion_next_attempt_at,deletion_last_attempt_at,deletion_last_error_code
                    FROM medical_documents WHERE owner_id=? AND document_id=? AND deletion_state='pending'""",
                (owner_id, document_id),
            ).fetchone()
        return dict(row) if row else None

    def pending_deletions(self, owner_id: str, limit: int = 100) -> list[dict[str, Any]]:
        bounded_limit = min(max(limit, 1), 100)
        with self.connect() as db:
            rows = db.execute(
                """SELECT owner_id,record_id,document_id,deletion_requested_at,deletion_attempt_count,
                    deletion_next_attempt_at,deletion_last_attempt_at,deletion_last_error_code
                    FROM medical_documents WHERE owner_id=? AND deletion_state='pending'
                    ORDER BY deletion_requested_at,document_id LIMIT ?""",
                (owner_id, bounded_limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def accept_document_deletion(self, owner_id: str, record_id: str, document_id: str) -> dict[str, Any] | None:
        """Persist one owner-scoped deletion boundary; this performs no external cleanup."""
        timestamp = _now()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT * FROM medical_documents WHERE owner_id=? AND record_id=? AND document_id=?""",
                (owner_id, record_id, document_id),
            ).fetchone()
            if row is None:
                return None
            if row["deletion_state"] == "pending":
                return dict(row)
            updated = db.execute(
                """UPDATE medical_documents SET deletion_state='pending',deletion_requested_at=?,
                    deletion_attempt_count=0,deletion_next_attempt_at=NULL,deletion_last_attempt_at=NULL,
                    deletion_last_error_code=NULL
                    WHERE owner_id=? AND record_id=? AND document_id=? AND deletion_state IS NULL""",
                (timestamp, owner_id, record_id, document_id),
            )
            if updated.rowcount != 1:
                raise RuntimeError("Medical deletion acceptance state changed unexpectedly")
            epoch = db.execute(
                """UPDATE medical_records SET medical_chat_context_epoch=medical_chat_context_epoch+1,
                    updated_at=? WHERE owner_id=? AND record_id=?""",
                (timestamp, owner_id, record_id),
            )
            if epoch.rowcount != 1:
                raise RuntimeError("Medical record is unavailable for deletion acceptance")
            accepted = db.execute(
                "SELECT * FROM medical_documents WHERE owner_id=? AND record_id=? AND document_id=?",
                (owner_id, record_id, document_id),
            ).fetchone()
        return dict(accepted)

    def record_deletion_attempt(
        self, owner_id: str, record_id: str, document_id: str, *, error_code: str | None,
        next_attempt_at: str | None = None, attempted_at: str | None = None,
    ) -> bool:
        if error_code is not None and error_code not in SAFE_DELETION_ERROR_CODES:
            raise ValueError("Deletion cleanup error code is not allowed")
        normalized_attempt = _validated_timestamp(attempted_at) if attempted_at is not None else _now()
        normalized_next = _validated_timestamp(next_attempt_at) if next_attempt_at is not None else None
        with self.connect() as db:
            cursor = db.execute(
                """UPDATE medical_documents SET deletion_attempt_count=deletion_attempt_count+1,
                    deletion_last_attempt_at=?,deletion_next_attempt_at=?,deletion_last_error_code=?
                    WHERE owner_id=? AND record_id=? AND document_id=? AND deletion_state='pending'""",
                (normalized_attempt, normalized_next, error_code, owner_id, record_id, document_id),
            )
        return cursor.rowcount == 1

    def current_medical_chat_context_epoch(self, owner_id: str, record_id: str) -> int | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT medical_chat_context_epoch FROM medical_records WHERE owner_id=? AND record_id=?",
                (owner_id, record_id),
            ).fetchone()
        return int(row[0]) if row is not None else None

    def chat_history_for_epoch(self, owner_id: str, record_id: str, conversation_id: str, *,
                               expected_epoch: int, limit: int) -> list[dict[str, Any]] | None:
        if not 1 <= limit <= 100:
            raise ValueError("Medical chat history limit is invalid")
        with self.connect() as db:
            epoch = db.execute(
                "SELECT medical_chat_context_epoch FROM medical_records WHERE owner_id=? AND record_id=?",
                (owner_id, record_id),
            ).fetchone()
            if epoch is None:
                return None
            if int(epoch[0]) != expected_epoch:
                raise MedicalContextEpochConflict("Medical chat context epoch is stale")
            exists = db.execute(
                "SELECT 1 FROM medical_chat_conversations WHERE owner_id=? AND record_id=? AND conversation_id=?",
                (owner_id, record_id, conversation_id),
            ).fetchone()
            if not exists:
                return None
            rows = db.execute(
                """SELECT message_id,role,content,citations_json,created_at FROM (
                    SELECT rowid,message_id,role,content,citations_json,created_at FROM medical_chat_messages
                    WHERE owner_id=? AND record_id=? AND conversation_id=? AND context_epoch=?
                    ORDER BY rowid DESC LIMIT ?
                ) ORDER BY rowid""",
                (owner_id, record_id, conversation_id, expected_epoch, limit),
            ).fetchall()
        return [{**dict(row), "citations": json.loads(row["citations_json"])} for row in rows]

    def append_chat_turn_for_epoch(self, owner_id: str, record_id: str, conversation_id: str,
                                   question: str, answer: str, citations: list[dict[str, Any]],
                                   expected_epoch: int, authorized_source_ids: tuple[str, ...]) -> None:
        """Persist a future deletion-aware turn only if its epoch and source scope remain active."""
        if not authorized_source_ids or len(set(authorized_source_ids)) != len(authorized_source_ids):
            raise ValueError("Medical source scope is invalid")
        timestamp = _now()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            record = db.execute(
                "SELECT medical_chat_context_epoch FROM medical_records WHERE owner_id=? AND record_id=?",
                (owner_id, record_id),
            ).fetchone()
            if record is None:
                raise ValueError("Medical record is unavailable")
            if int(record[0]) != expected_epoch:
                raise MedicalContextEpochConflict("Medical chat context epoch is stale")
            placeholders = ",".join("?" for _ in authorized_source_ids)
            active_count = db.execute(
                f"""SELECT COUNT(*) FROM medical_documents WHERE owner_id=? AND record_id=?
                    AND document_id IN ({placeholders}) AND deletion_state IS NULL""",
                (owner_id, record_id, *authorized_source_ids),
            ).fetchone()[0]
            if int(active_count) != len(set(authorized_source_ids)):
                raise MedicalContextEpochConflict("Medical source scope is no longer active")
            pending = db.execute(
                f"""SELECT 1 FROM medical_documents WHERE owner_id=? AND record_id=?
                    AND document_id IN ({placeholders}) AND deletion_state='pending' LIMIT 1""",
                (owner_id, record_id, *authorized_source_ids),
            ).fetchone()
            if pending:
                raise MedicalContextEpochConflict("Medical source deletion is pending")
            existing = db.execute(
                "SELECT 1 FROM medical_chat_conversations WHERE owner_id=? AND record_id=? AND conversation_id=?",
                (owner_id, record_id, conversation_id),
            ).fetchone()
            if existing is None:
                db.execute(
                    "INSERT INTO medical_chat_conversations(owner_id,record_id,conversation_id,title,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                    (owner_id, record_id, conversation_id, question[:80], timestamp, timestamp),
                )
            else:
                db.execute(
                    "UPDATE medical_chat_conversations SET updated_at=? WHERE owner_id=? AND record_id=? AND conversation_id=?",
                    (timestamp, owner_id, record_id, conversation_id),
                )
            for role, content, refs in (("user", question, []), ("assistant", answer, citations)):
                db.execute(
                    """INSERT INTO medical_chat_messages(owner_id,record_id,conversation_id,message_id,role,
                        content,citations_json,created_at,context_epoch) VALUES(?,?,?,?,?,?,?,?,?)""",
                    (owner_id, record_id, conversation_id, uuid.uuid4().hex, role, content,
                     json.dumps(refs), timestamp, expected_epoch),
                )

    def finalize_document_deletion(self, owner_id: str, record_id: str, document_id: str) -> tuple[str, str]:
        """Atomically remove an already-pending source and SQLite cascades after external cleanup."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT storage_key FROM medical_documents WHERE owner_id=? AND record_id=?
                    AND document_id=? AND deletion_state='pending'""",
                (owner_id, record_id, document_id),
            ).fetchone()
            if row is None:
                raise ValueError("Pending Medical deletion was not found")
            storage_key = str(row["storage_key"])
            referenced = db.execute(
                "SELECT 1 FROM medical_documents WHERE storage_key=? AND NOT (owner_id=? AND document_id=?) LIMIT 1",
                (storage_key, owner_id, document_id),
            ).fetchone()
            if referenced is not None:
                raise ValueError("Medical source file is still referenced")
            deleted = db.execute(
                "DELETE FROM medical_documents WHERE owner_id=? AND record_id=? AND document_id=? AND deletion_state='pending'",
                (owner_id, record_id, document_id),
            )
            if deleted.rowcount != 1:
                raise RuntimeError("Pending Medical deletion changed unexpectedly")
            db.execute(
                """DELETE FROM medical_deletion_owner_cursors WHERE owner_id=? AND NOT EXISTS (
                    SELECT 1 FROM medical_documents WHERE owner_id=? AND deletion_state='pending'
                )""",
                (owner_id, owner_id),
            )
        return storage_key, record_id

    def pending_deletion_candidates(self, limit: int = 100, *, now: str | None = None) -> list[dict[str, Any]]:
        """Commit a deterministic, bounded owner/document-fair batch before external cleanup."""
        bounded_limit = min(max(limit, 1), 100)
        current = _validated_timestamp(now) if now is not None else _now()
        candidates: list[dict[str, Any]] = []
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            scheduler = db.execute(
                "SELECT last_owner_id FROM medical_deletion_scheduler WHERE scheduler_id=1"
            ).fetchone()
            if scheduler is None:
                raise RuntimeError("Medical deletion scheduler migration is incomplete")
            last_owner_id = scheduler[0]
            selected_by_owner: dict[str, set[str]] = {}
            exhausted_owners: set[str] = set()

            def next_owner(after_owner: str | None) -> str | None:
                clauses = ["deletion_state='pending'", "(deletion_next_attempt_at IS NULL OR deletion_next_attempt_at<=?)"]
                parameters: list[Any] = [current]
                if after_owner is not None:
                    clauses.append("owner_id > ?")
                    parameters.append(after_owner)
                if exhausted_owners:
                    excluded = sorted(exhausted_owners)
                    clauses.append(f"owner_id NOT IN ({','.join('?' for _ in excluded)})")
                    parameters.extend(excluded)
                row = db.execute(
                    f"SELECT owner_id FROM medical_documents WHERE {' AND '.join(clauses)} ORDER BY owner_id LIMIT 1",
                    parameters,
                ).fetchone()
                return str(row[0]) if row else None

            def next_document(owner_id: str, after_document: str | None) -> sqlite3.Row | None:
                selected = sorted(selected_by_owner.get(owner_id, set()))

                def query(after: str | None) -> sqlite3.Row | None:
                    clauses = ["owner_id=?", "deletion_state='pending'",
                               "(deletion_next_attempt_at IS NULL OR deletion_next_attempt_at<=?)"]
                    parameters: list[Any] = [owner_id, current]
                    if after is not None:
                        clauses.append("document_id > ?")
                        parameters.append(after)
                    if selected:
                        clauses.append(f"document_id NOT IN ({','.join('?' for _ in selected)})")
                        parameters.extend(selected)
                    return db.execute(
                        """SELECT owner_id,record_id,document_id,deletion_requested_at,deletion_attempt_count,
                            deletion_next_attempt_at,deletion_last_attempt_at,deletion_last_error_code
                            FROM medical_documents WHERE """ + " AND ".join(clauses) + " ORDER BY document_id LIMIT 1",
                        parameters,
                    ).fetchone()

                row = query(after_document)
                return query(None) if row is None and after_document is not None else row

            while len(candidates) < bounded_limit:
                owner_id = next_owner(last_owner_id) or next_owner(None)
                if owner_id is None:
                    break
                cursor = db.execute(
                    "SELECT last_document_id FROM medical_deletion_owner_cursors WHERE owner_id=?", (owner_id,)
                ).fetchone()
                last_document_id = str(cursor[0]) if cursor and cursor[0] is not None else None
                row = next_document(owner_id, last_document_id)
                if row is None:
                    exhausted_owners.add(owner_id)
                    last_owner_id = owner_id
                    continue
                candidate = dict(row)
                candidates.append(candidate)
                document_id = str(candidate["document_id"])
                selected_by_owner.setdefault(owner_id, set()).add(document_id)
                last_owner_id = owner_id
                db.execute(
                    """INSERT INTO medical_deletion_owner_cursors(owner_id,last_document_id) VALUES(?,?)
                        ON CONFLICT(owner_id) DO UPDATE SET last_document_id=excluded.last_document_id""",
                    (owner_id, document_id),
                )
                db.execute(
                    "UPDATE medical_deletion_scheduler SET last_owner_id=? WHERE scheduler_id=1", (owner_id,)
                )
            db.execute(
                """DELETE FROM medical_deletion_owner_cursors WHERE NOT EXISTS (
                    SELECT 1 FROM medical_documents WHERE owner_id=medical_deletion_owner_cursors.owner_id
                    AND deletion_state='pending'
                )"""
            )
        return candidates

    def set_document_index(self, owner_id: str, record_id: str, document_id: str, rag_document_id: str,
                           checksum: str, status: str, progress: int = 0, error_code: str | None = None) -> bool:
        if status not in {"queued", "indexing", "ready", "failed", "stale"}:
            raise ValueError("Invalid medical document index state")
        with self.connect() as db:
            cursor = db.execute(
                """INSERT INTO medical_document_indexes(owner_id,record_id,document_id,rag_document_id,source_checksum,status,progress,chunk_count,last_error_code,updated_at)
                SELECT ?,?,?,?,?,?,?,0,?,? WHERE EXISTS (
                    SELECT 1 FROM medical_documents WHERE owner_id=? AND record_id=? AND document_id=? AND processing_status='ready' AND deletion_state IS NULL)
                ON CONFLICT(owner_id,document_id) DO UPDATE SET rag_document_id=excluded.rag_document_id,
                    source_checksum=excluded.source_checksum,status=excluded.status,progress=excluded.progress,
                    last_error_code=excluded.last_error_code,updated_at=excluded.updated_at""",
                (owner_id, record_id, document_id, rag_document_id, checksum, status, progress, error_code, _now(),
                 owner_id, record_id, document_id),
            )
            return cursor.rowcount == 1

    def replace_document_chunks(self, owner_id: str, record_id: str, document_id: str, rag_document_id: str,
                                checksum: str, chunks: list[dict[str, Any]]) -> None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            valid = db.execute(
                "SELECT 1 FROM medical_documents WHERE owner_id=? AND record_id=? AND document_id=? AND processing_status='ready' AND deletion_state IS NULL",
                (owner_id, record_id, document_id),
            ).fetchone()
            if not valid:
                raise ValueError("Medical source is not ready for indexing")
            db.execute("DELETE FROM medical_document_chunks WHERE owner_id=? AND document_id=?", (owner_id, document_id))
            db.execute(
                """INSERT INTO medical_document_indexes(owner_id,record_id,document_id,rag_document_id,source_checksum,status,progress,chunk_count,last_error_code,updated_at)
                VALUES(?,?,?,?,?,'indexing',35,?,NULL,?) ON CONFLICT(owner_id,document_id) DO UPDATE SET
                rag_document_id=excluded.rag_document_id,source_checksum=excluded.source_checksum,status='indexing',progress=35,
                chunk_count=excluded.chunk_count,last_error_code=NULL,updated_at=excluded.updated_at""",
                (owner_id, record_id, document_id, rag_document_id, checksum, len(chunks), _now()),
            )
            db.executemany(
                """INSERT INTO medical_document_chunks(owner_id,record_id,document_id,rag_document_id,chunk_id,ordinal,content_hash,chunk_text,page_number,section_heading,source_label,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                [(owner_id, record_id, document_id, rag_document_id, item["chunk_id"], item["ordinal"], item["content_hash"],
                  item["chunk_text"], item.get("page_number"), item.get("section_heading"), item["source_label"], _now()) for item in chunks],
            )

    def document_index(self, owner_id: str, record_id: str, document_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute("""SELECT i.* FROM medical_document_indexes i JOIN medical_documents d
                             ON d.owner_id=i.owner_id AND d.document_id=i.document_id AND d.deletion_state IS NULL
                             WHERE i.owner_id=? AND i.record_id=? AND i.document_id=?""",
                             (owner_id, record_id, document_id)).fetchone()
        return dict(row) if row else None

    def medical_index_sections(self, owner_id: str, record_id: str, document_id: str) -> list[dict[str, Any]]:
        """Reuse persisted report-level extraction evidence when it covers the source text."""
        with self.connect() as db:
            rows = db.execute(
                """SELECT e.page_number,e.section_heading,e.table_heading,e.original_extracted_text
                FROM medical_evidence e JOIN medical_reports r
                  ON r.owner_id=e.owner_id AND r.report_id=e.report_id
                JOIN medical_documents d ON d.owner_id=r.owner_id AND d.document_id=r.source_document_id
                WHERE e.owner_id=? AND r.record_id=? AND e.source_document_id=? AND e.observation_id IS NULL
                  AND d.deletion_state IS NULL
                ORDER BY e.page_number IS NULL,e.page_number,e.created_at,e.evidence_id""",
                (owner_id, record_id, document_id),
            ).fetchall()
        sections: list[dict[str, Any]] = []
        seen: set[tuple[Any, ...]] = set()
        for row in rows:
            key = (row["page_number"], row["section_heading"], row["table_heading"], row["original_extracted_text"])
            if key in seen:
                continue
            seen.add(key)
            sections.append({"page_number": row["page_number"], "heading": row["section_heading"],
                             "source_label": row["table_heading"], "text": row["original_extracted_text"]})
        return sections

    def ready_documents_for_record(self, owner_id: str, record_id: str) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute("""SELECT d.document_id,d.record_id,d.original_filename,d.file_type,d.file_size,d.uploaded_at,d.processing_status,
                d.sha256,d.storage_key,i.rag_document_id,i.status AS index_status,i.progress AS index_progress,
                i.source_checksum AS index_source_checksum,i.chunk_count AS index_chunk_count,
                i.last_error_code FROM medical_documents d LEFT JOIN medical_document_indexes i
                ON i.owner_id=d.owner_id AND i.document_id=d.document_id
                WHERE d.owner_id=? AND d.record_id=? AND d.deletion_state IS NULL ORDER BY d.uploaded_at,d.document_id""", (owner_id, record_id)).fetchall()
        return [dict(row) for row in rows]

    def recovery_candidates(self, limit: int = 100) -> list[dict[str, Any]]:
        """Reserve a bounded, round-robin owner/document batch in durable SQLite cursors.

        Scheduling cursors are committed before any PostgreSQL work. They represent
        recovery attempts only; projection status remains unchanged until the normal
        validation or indexing paths update it.
        """
        bounded_limit = min(max(limit, 1), 100)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            scheduler = db.execute(
                "SELECT last_owner_id FROM medical_recovery_scheduler WHERE scheduler_id=1"
            ).fetchone()
            if scheduler is None:
                raise RuntimeError("Medical recovery scheduler migration is incomplete")
            last_owner_id = scheduler[0]
            candidates: list[dict[str, Any]] = []
            selected_by_owner: dict[str, set[str]] = {}
            exhausted_owners: set[str] = set()

            def next_owner(after_owner: str | None) -> str | None:
                clauses = ["processing_status='ready'", "deletion_state IS NULL"]
                parameters: list[Any] = []
                if after_owner is not None:
                    clauses.append("owner_id > ?")
                    parameters.append(after_owner)
                if exhausted_owners:
                    excluded = sorted(exhausted_owners)
                    clauses.append(f"owner_id NOT IN ({','.join('?' for _ in excluded)})")
                    parameters.extend(excluded)
                row = db.execute(
                    f"SELECT owner_id FROM medical_documents WHERE {' AND '.join(clauses)} "
                    "ORDER BY owner_id,document_id LIMIT 1",
                    parameters,
                ).fetchone()
                return str(row[0]) if row else None

            def next_document(owner_id: str, after_document: str | None) -> sqlite3.Row | None:
                already_selected = sorted(selected_by_owner.get(owner_id, set()))
                def query(after: str | None) -> sqlite3.Row | None:
                    clauses = ["d.owner_id=?", "d.processing_status='ready'", "d.deletion_state IS NULL"]
                    parameters: list[Any] = [owner_id]
                    if after is not None:
                        clauses.append("d.document_id > ?")
                        parameters.append(after)
                    if already_selected:
                        clauses.append(f"d.document_id NOT IN ({','.join('?' for _ in already_selected)})")
                        parameters.extend(already_selected)
                    statement = """SELECT d.owner_id,d.record_id,d.document_id,d.sha256,d.uploaded_at,
                        i.source_checksum AS index_source_checksum,i.status AS index_status,
                        i.chunk_count AS index_chunk_count
                        FROM medical_documents d LEFT JOIN medical_document_indexes i
                          ON i.owner_id=d.owner_id AND i.document_id=d.document_id
                        WHERE """ + " AND ".join(clauses) + " ORDER BY d.document_id LIMIT 1"
                    return db.execute(statement, parameters).fetchone()

                row = query(after_document)
                return query(None) if row is None and after_document is not None else row

            while len(candidates) < bounded_limit:
                owner_id = next_owner(last_owner_id)
                if owner_id is None:
                    owner_id = next_owner(None)
                if owner_id is None:
                    break
                cursor = db.execute(
                    "SELECT last_document_id FROM medical_recovery_owner_cursors WHERE owner_id=?",
                    (owner_id,),
                ).fetchone()
                last_document_id = str(cursor[0]) if cursor and cursor[0] is not None else None
                row = next_document(owner_id, last_document_id)
                if row is None:
                    exhausted_owners.add(owner_id)
                    last_owner_id = owner_id
                    continue

                candidate = dict(row)
                candidates.append(candidate)
                selected_by_owner.setdefault(owner_id, set()).add(str(candidate["document_id"]))
                last_owner_id = owner_id
                db.execute(
                    """INSERT INTO medical_recovery_owner_cursors(owner_id,last_document_id) VALUES(?,?)
                    ON CONFLICT(owner_id) DO UPDATE SET last_document_id=excluded.last_document_id""",
                    (owner_id, candidate["document_id"]),
                )
                db.execute(
                    "UPDATE medical_recovery_scheduler SET last_owner_id=? WHERE scheduler_id=1",
                    (owner_id,),
                )
        return candidates

    def medical_chunks_by_rag_id(self, owner_id: str, rag_document_id: str, limit: int = 1000) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute("""SELECT c.chunk_id,c.document_id,c.ordinal,c.chunk_text,c.page_number,c.section_heading,c.source_label
                FROM medical_document_chunks c JOIN medical_documents d
                  ON d.owner_id=c.owner_id AND d.document_id=c.document_id AND d.deletion_state IS NULL
                WHERE c.owner_id=? AND c.rag_document_id=? ORDER BY c.ordinal LIMIT ?""",
                (owner_id, rag_document_id, limit)).fetchall()
        return [dict(row) for row in rows]

    def rag_id_for_document(self, owner_id: str, record_id: str, document_id: str) -> str | None:
        with self.connect() as db:
            row = db.execute("""SELECT i.rag_document_id FROM medical_document_indexes i JOIN medical_documents d
                             ON d.owner_id=i.owner_id AND d.document_id=i.document_id AND d.deletion_state IS NULL
                             WHERE i.owner_id=? AND i.record_id=? AND i.document_id=? AND i.status='ready'""",
                             (owner_id, record_id, document_id)).fetchone()
        return str(row[0]) if row else None

    def medical_source_for_rag_id(self, owner_id: str, rag_document_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute("""SELECT d.record_id,d.document_id,d.original_filename,d.file_type,d.sha256,d.storage_key
                FROM medical_document_indexes i JOIN medical_documents d
                ON d.owner_id=i.owner_id AND d.document_id=i.document_id
                WHERE i.owner_id=? AND i.rag_document_id=? AND d.deletion_state IS NULL""", (owner_id, rag_document_id)).fetchone()
        return dict(row) if row else None

    def set_index_by_rag_id(self, owner_id: str, rag_document_id: str, status: str, progress: int,
                            error_code: str | None = None) -> bool:
        with self.connect() as db:
            cursor = db.execute("""UPDATE medical_document_indexes SET status=?,progress=?,last_error_code=?,updated_at=?
                WHERE owner_id=? AND rag_document_id=?""", (status, progress, error_code, _now(), owner_id, rag_document_id))
        return cursor.rowcount == 1

    def append_chat_turn(self, owner_id: str, record_id: str, conversation_id: str, question: str,
                         answer: str, citations: list[dict[str, Any]]) -> None:
        timestamp = _now()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT 1 FROM medical_chat_conversations WHERE owner_id=? AND record_id=? AND conversation_id=?",
                                  (owner_id, record_id, conversation_id)).fetchone()
            if existing is None:
                db.execute("INSERT INTO medical_chat_conversations(owner_id,record_id,conversation_id,title,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                           (owner_id, record_id, conversation_id, question[:80], timestamp, timestamp))
            else:
                db.execute("UPDATE medical_chat_conversations SET updated_at=? WHERE owner_id=? AND record_id=? AND conversation_id=?",
                           (timestamp, owner_id, record_id, conversation_id))
            for role, content, refs in (("user", question, []), ("assistant", answer, citations)):
                db.execute("INSERT INTO medical_chat_messages(owner_id,record_id,conversation_id,message_id,role,content,citations_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
                           (owner_id, record_id, conversation_id, uuid.uuid4().hex, role, content, json.dumps(refs), timestamp))

    def chat_conversations(self, owner_id: str, record_id: str) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute("SELECT conversation_id,title,created_at,updated_at FROM medical_chat_conversations WHERE owner_id=? AND record_id=? ORDER BY updated_at DESC",
                              (owner_id, record_id)).fetchall()
        return [dict(row) for row in rows]

    def chat_history(self, owner_id: str, record_id: str, conversation_id: str) -> list[dict[str, Any]] | None:
        with self.connect() as db:
            exists = db.execute("SELECT 1 FROM medical_chat_conversations WHERE owner_id=? AND record_id=? AND conversation_id=?",
                                (owner_id, record_id, conversation_id)).fetchone()
            if not exists:
                return None
            rows = db.execute("SELECT message_id,role,content,citations_json,created_at FROM medical_chat_messages WHERE owner_id=? AND record_id=? AND conversation_id=? ORDER BY rowid",
                              (owner_id, record_id, conversation_id)).fetchall()
        return [{**dict(row), "citations": json.loads(row["citations_json"])} for row in rows]
