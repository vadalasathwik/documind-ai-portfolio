CREATE TEMP TABLE medical_deletion_rollback_guard (
    safe INTEGER NOT NULL CHECK (safe = 1)
);

INSERT INTO medical_deletion_rollback_guard(safe)
SELECT CASE
    WHEN EXISTS (SELECT 1 FROM medical_documents WHERE deletion_state = 'pending')
      OR EXISTS (SELECT 1 FROM medical_records WHERE medical_chat_context_epoch > 0)
      OR EXISTS (SELECT 1 FROM medical_chat_messages WHERE context_epoch > 0)
    THEN 0 ELSE 1
END;

DROP TABLE medical_deletion_rollback_guard;

DROP INDEX medical_documents_pending_deletion_order;
DROP TRIGGER medical_document_deletion_requested_immutable;
DROP TABLE medical_deletion_owner_cursors;
DROP TABLE medical_deletion_scheduler;

ALTER TABLE medical_chat_messages DROP COLUMN context_epoch;
ALTER TABLE medical_records DROP COLUMN medical_chat_context_epoch;

ALTER TABLE medical_documents DROP COLUMN deletion_last_error_code;
ALTER TABLE medical_documents DROP COLUMN deletion_last_attempt_at;
ALTER TABLE medical_documents DROP COLUMN deletion_next_attempt_at;
ALTER TABLE medical_documents DROP COLUMN deletion_attempt_count;
ALTER TABLE medical_documents DROP COLUMN deletion_state;
ALTER TABLE medical_documents DROP COLUMN deletion_requested_at;

DELETE FROM schema_migrations WHERE version = 9;
