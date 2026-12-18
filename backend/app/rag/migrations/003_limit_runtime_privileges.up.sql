REVOKE ALL ON TABLE schema_migrations FROM documind_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE embedding_model_versions, rag_documents, indexing_jobs, document_chunks TO documind_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM documind_app;
INSERT INTO schema_migrations(version) VALUES (3) ON CONFLICT (version) DO NOTHING;
