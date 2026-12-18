CREATE TABLE medical_document_indexes (
    owner_id TEXT NOT NULL,
    record_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    rag_document_id TEXT NOT NULL,
    source_checksum TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued','indexing','ready','failed','stale')),
    progress INTEGER NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
    chunk_count INTEGER NOT NULL DEFAULT 0 CHECK (chunk_count >= 0),
    last_error_code TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, document_id),
    UNIQUE (owner_id, rag_document_id),
    FOREIGN KEY (owner_id, record_id) REFERENCES medical_records(owner_id, record_id) ON DELETE CASCADE,
    FOREIGN KEY (owner_id, document_id) REFERENCES medical_documents(owner_id, document_id) ON DELETE CASCADE
);

CREATE TABLE medical_document_chunks (
    owner_id TEXT NOT NULL,
    record_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    rag_document_id TEXT NOT NULL,
    chunk_id TEXT NOT NULL,
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    content_hash TEXT NOT NULL,
    chunk_text TEXT NOT NULL,
    page_number INTEGER,
    section_heading TEXT,
    source_label TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, document_id, chunk_id),
    UNIQUE (owner_id, document_id, ordinal),
    FOREIGN KEY (owner_id, document_id) REFERENCES medical_document_indexes(owner_id, document_id) ON DELETE CASCADE,
    FOREIGN KEY (owner_id, record_id) REFERENCES medical_records(owner_id, record_id) ON DELETE CASCADE,
    FOREIGN KEY (owner_id, document_id) REFERENCES medical_documents(owner_id, document_id) ON DELETE CASCADE
);

CREATE INDEX medical_document_chunks_scope ON medical_document_chunks(owner_id, record_id, document_id, ordinal);
CREATE INDEX medical_document_indexes_rag_id ON medical_document_indexes(owner_id, rag_document_id);

CREATE TABLE medical_chat_conversations (
    owner_id TEXT NOT NULL,
    record_id TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, record_id, conversation_id),
    FOREIGN KEY (owner_id, record_id) REFERENCES medical_records(owner_id, record_id) ON DELETE CASCADE
);

CREATE TABLE medical_chat_messages (
    owner_id TEXT NOT NULL,
    record_id TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user','assistant')),
    content TEXT NOT NULL,
    citations_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, conversation_id, message_id),
    FOREIGN KEY (owner_id, record_id, conversation_id)
      REFERENCES medical_chat_conversations(owner_id, record_id, conversation_id) ON DELETE CASCADE
);

CREATE INDEX medical_chat_history_owner_record ON medical_chat_conversations(owner_id, record_id, updated_at DESC);
CREATE INDEX medical_chat_messages_order ON medical_chat_messages(owner_id, conversation_id, created_at, message_id);

INSERT INTO schema_migrations(version, applied_at) VALUES(7, datetime('now'));
