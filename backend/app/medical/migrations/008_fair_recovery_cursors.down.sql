DROP INDEX IF EXISTS medical_documents_ready_recovery_order;
DROP TABLE IF EXISTS medical_recovery_owner_cursors;
DROP TABLE IF EXISTS medical_recovery_scheduler;
DELETE FROM schema_migrations WHERE version=8;
