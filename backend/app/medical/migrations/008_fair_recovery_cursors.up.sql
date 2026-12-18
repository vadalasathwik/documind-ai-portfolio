CREATE TABLE medical_recovery_scheduler (
    scheduler_id INTEGER PRIMARY KEY CHECK (scheduler_id = 1),
    last_owner_id TEXT
);

INSERT INTO medical_recovery_scheduler(scheduler_id, last_owner_id) VALUES (1, NULL);

CREATE TABLE medical_recovery_owner_cursors (
    owner_id TEXT PRIMARY KEY,
    last_document_id TEXT
);

CREATE INDEX medical_documents_ready_recovery_order
    ON medical_documents(processing_status, owner_id, document_id);

INSERT INTO schema_migrations(version, applied_at) VALUES (8, datetime('now'));
