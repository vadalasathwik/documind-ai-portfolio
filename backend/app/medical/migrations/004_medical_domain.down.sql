DROP TABLE medical_revisions;
DROP TABLE medical_evidence;
DROP TABLE medical_observations;
DROP TABLE medical_reports;
DROP TABLE medical_documents;
DROP TABLE medical_records;
DELETE FROM schema_migrations WHERE version = 4;
