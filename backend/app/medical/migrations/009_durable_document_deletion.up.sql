ALTER TABLE medical_documents
    ADD COLUMN deletion_requested_at TEXT;

ALTER TABLE medical_documents
    ADD COLUMN deletion_state TEXT
    CHECK (
        (deletion_state IS NULL AND deletion_requested_at IS NULL) OR
        (deletion_state = 'pending' AND deletion_requested_at IS NOT NULL)
    );

ALTER TABLE medical_documents
    ADD COLUMN deletion_attempt_count INTEGER NOT NULL DEFAULT 0
    CHECK (deletion_attempt_count >= 0);

ALTER TABLE medical_documents
    ADD COLUMN deletion_next_attempt_at TEXT;

ALTER TABLE medical_documents
    ADD COLUMN deletion_last_attempt_at TEXT;

ALTER TABLE medical_documents
    ADD COLUMN deletion_last_error_code TEXT
    CHECK (
        deletion_last_error_code IS NULL OR deletion_last_error_code IN (
            'projection_cleanup_pending',
            'file_cleanup_pending',
            'active_execution_pending',
            'finalization_pending',
            'unsafe_storage_path',
            'shared_storage_reference'
        )
    );

ALTER TABLE medical_records
    ADD COLUMN medical_chat_context_epoch INTEGER NOT NULL DEFAULT 0
    CHECK (medical_chat_context_epoch >= 0);

ALTER TABLE medical_chat_messages
    ADD COLUMN context_epoch INTEGER NOT NULL DEFAULT 0
    CHECK (context_epoch >= 0);

CREATE INDEX medical_documents_pending_deletion_order
    ON medical_documents(deletion_state, deletion_next_attempt_at, owner_id, document_id);

CREATE TRIGGER medical_document_deletion_requested_immutable
BEFORE UPDATE OF deletion_requested_at ON medical_documents
WHEN OLD.deletion_requested_at IS NOT NULL AND NEW.deletion_requested_at IS NOT OLD.deletion_requested_at
BEGIN
    SELECT RAISE(ABORT, 'medical deletion request timestamp is immutable');
END;

CREATE TABLE medical_deletion_scheduler (
    scheduler_id INTEGER PRIMARY KEY CHECK (scheduler_id = 1),
    last_owner_id TEXT
);

INSERT INTO medical_deletion_scheduler(scheduler_id, last_owner_id) VALUES (1, NULL);

CREATE TABLE medical_deletion_owner_cursors (
    owner_id TEXT PRIMARY KEY,
    last_document_id TEXT
);

INSERT INTO schema_migrations(version, applied_at) VALUES (9, datetime('now'));
