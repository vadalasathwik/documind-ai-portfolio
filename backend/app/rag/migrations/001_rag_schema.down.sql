DROP TABLE IF EXISTS document_chunks;
DROP TABLE IF EXISTS indexing_jobs;
DROP TABLE IF EXISTS rag_documents;
DROP TABLE IF EXISTS embedding_model_versions;
DROP TABLE IF EXISTS schema_migrations;
-- The vector extension is intentionally retained: other local databases may use it.
