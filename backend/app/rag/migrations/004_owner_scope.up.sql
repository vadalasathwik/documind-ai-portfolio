-- Existing rows remain unassigned and inaccessible until a reviewed migration
-- explicitly maps them to an authenticated owner.
ALTER TABLE rag_documents ADD COLUMN IF NOT EXISTS owner_id TEXT;
ALTER TABLE indexing_jobs ADD COLUMN IF NOT EXISTS owner_id TEXT;
ALTER TABLE document_chunks ADD COLUMN IF NOT EXISTS owner_id TEXT;

UPDATE indexing_jobs j SET owner_id=d.owner_id FROM rag_documents d
WHERE j.document_id=d.document_id AND j.owner_id IS NULL AND d.owner_id IS NOT NULL;
UPDATE document_chunks c SET owner_id=d.owner_id FROM rag_documents d
WHERE c.document_id=d.document_id AND c.owner_id IS NULL AND d.owner_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS rag_documents_owner_idx ON rag_documents(owner_id, indexing_status);
CREATE INDEX IF NOT EXISTS indexing_jobs_owner_queue_idx ON indexing_jobs(owner_id, status, created_at);
CREATE INDEX IF NOT EXISTS document_chunks_owner_scope_idx ON document_chunks(owner_id, document_id, ordinal);

ALTER TABLE rag_documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE rag_documents FORCE ROW LEVEL SECURITY;
ALTER TABLE indexing_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE indexing_jobs FORCE ROW LEVEL SECURITY;
ALTER TABLE document_chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE document_chunks FORCE ROW LEVEL SECURITY;

CREATE POLICY rag_documents_owner_policy ON rag_documents
USING (owner_id = current_setting('documind.owner_id', true))
WITH CHECK (owner_id = current_setting('documind.owner_id', true));
CREATE POLICY indexing_jobs_owner_policy ON indexing_jobs
USING (owner_id = current_setting('documind.owner_id', true))
WITH CHECK (owner_id = current_setting('documind.owner_id', true));
CREATE POLICY document_chunks_owner_policy ON document_chunks
USING (owner_id = current_setting('documind.owner_id', true))
WITH CHECK (owner_id = current_setting('documind.owner_id', true));

INSERT INTO schema_migrations(version) VALUES (4) ON CONFLICT (version) DO NOTHING;
