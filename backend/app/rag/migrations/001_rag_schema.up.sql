CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS embedding_model_versions (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    model_name TEXT NOT NULL,
    model_digest TEXT NOT NULL,
    dimensions INTEGER NOT NULL CHECK (dimensions = 768),
    context_tokens INTEGER NOT NULL CHECK (context_tokens > 0),
    document_prefix TEXT NOT NULL DEFAULT 'search_document: ',
    query_prefix TEXT NOT NULL DEFAULT 'search_query: ',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (model_name, model_digest, dimensions)
);

-- SQLite remains the authoritative file/document metadata store in Phase 3.
-- This table contains only the index's checksum and lifecycle state.
CREATE TABLE IF NOT EXISTS rag_documents (
    document_id CHAR(32) PRIMARY KEY,
    source_checksum CHAR(64) NOT NULL,
    indexing_status TEXT NOT NULL CHECK (indexing_status IN ('queued','indexing','ready','failed','cancelled','stale')),
    index_model_version_id BIGINT REFERENCES embedding_model_versions(id),
    index_progress INTEGER NOT NULL DEFAULT 0 CHECK (index_progress BETWEEN 0 AND 100),
    indexed_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_error_code TEXT
);

CREATE TABLE IF NOT EXISTS indexing_jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id CHAR(32) NOT NULL REFERENCES rag_documents(document_id) ON DELETE CASCADE,
    job_kind TEXT NOT NULL CHECK (job_kind IN ('index','reindex')),
    status TEXT NOT NULL CHECK (status IN ('queued','processing','ready','failed','cancelled')),
    progress INTEGER NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
    attempt INTEGER NOT NULL DEFAULT 0 CHECK (attempt >= 0),
    cancel_requested BOOLEAN NOT NULL DEFAULT false,
    error_code TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS indexing_jobs_queue_idx ON indexing_jobs(status, created_at);
CREATE INDEX IF NOT EXISTS rag_documents_status_idx ON rag_documents(indexing_status, updated_at);

CREATE TABLE IF NOT EXISTS document_chunks (
    chunk_id CHAR(36) PRIMARY KEY,
    document_id CHAR(32) NOT NULL REFERENCES rag_documents(document_id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    content_hash CHAR(64) NOT NULL,
    chunk_text TEXT NOT NULL,
    page_number INTEGER,
    section_heading TEXT,
    source_label TEXT NOT NULL,
    source_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    embedding VECTOR(768) NOT NULL,
    embedding_model_version_id BIGINT NOT NULL REFERENCES embedding_model_versions(id),
    indexed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    search_vector TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple'::regconfig, chunk_text)) STORED,
    UNIQUE (document_id, ordinal)
);

CREATE INDEX IF NOT EXISTS document_chunks_scope_idx ON document_chunks(document_id, ordinal);
CREATE INDEX IF NOT EXISTS document_chunks_search_idx ON document_chunks USING GIN(search_vector);
CREATE INDEX IF NOT EXISTS document_chunks_embedding_idx ON document_chunks USING hnsw (embedding vector_cosine_ops);

INSERT INTO schema_migrations(version) VALUES (1) ON CONFLICT (version) DO NOTHING;
