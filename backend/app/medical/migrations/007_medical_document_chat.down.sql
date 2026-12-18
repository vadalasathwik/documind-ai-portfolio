DROP TABLE IF EXISTS medical_chat_messages;
DROP TABLE IF EXISTS medical_chat_conversations;
DROP TABLE IF EXISTS medical_document_chunks;
DROP TABLE IF EXISTS medical_document_indexes;
DELETE FROM schema_migrations WHERE version=7;
