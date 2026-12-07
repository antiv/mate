-- Migration: the knowledge store, sources, their documents and chunks (#555, 2.0)
-- Version: V068
-- Database: PostgreSQL
--
-- A chunk keeps its text and, when its source has an embedding model, its vector as
-- float32 little-endian bytes, with the model and the number of dimensions.
-- Keyword search: a generated tsvector column (the 'simple'
-- configuration) with a GIN index.
-- On PostgreSQL with pgvector, MATE also keeps knowledge_chunk_vectors, made at run
-- time. See documents/design/knowledge-store.md and shared/utils/knowledge_store.py.

CREATE TABLE IF NOT EXISTS knowledge_sources (
    id SERIAL PRIMARY KEY,
    workspace_id INTEGER NOT NULL,
    project_id INTEGER NOT NULL,
    kind VARCHAR(20) NOT NULL,
    name VARCHAR(255) NOT NULL,
    embedding_model VARCHAR(255),
    created_at TIMESTAMP NOT NULL,
    updated_at TIMESTAMP NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_knowledge_sources_project ON knowledge_sources (project_id);

CREATE TABLE IF NOT EXISTS knowledge_documents (
    id SERIAL PRIMARY KEY,
    workspace_id INTEGER NOT NULL,
    project_id INTEGER NOT NULL,
    source_id INTEGER NOT NULL,
    external_id VARCHAR(1000) NOT NULL,
    title VARCHAR(500),
    url VARCHAR(2000),
    content_hash VARCHAR(64),
    created_at TIMESTAMP NOT NULL,
    updated_at TIMESTAMP NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_knowledge_documents_source ON knowledge_documents (source_id);

CREATE TABLE IF NOT EXISTS knowledge_chunks (
    id SERIAL PRIMARY KEY,
    workspace_id INTEGER NOT NULL,
    project_id INTEGER NOT NULL,
    source_id INTEGER NOT NULL,
    document_id INTEGER NOT NULL,
    chunk_index INTEGER NOT NULL,
    content TEXT NOT NULL,
    embedding BYTEA,
    embedding_model VARCHAR(255),
    dimensions INTEGER,
    created_at TIMESTAMP NOT NULL,
    content_search TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple', content)) STORED
);

CREATE INDEX IF NOT EXISTS ix_knowledge_chunks_vectors ON knowledge_chunks (project_id, embedding_model, dimensions);
CREATE INDEX IF NOT EXISTS ix_knowledge_chunks_document ON knowledge_chunks (document_id);
CREATE INDEX IF NOT EXISTS ix_knowledge_chunks_source ON knowledge_chunks (source_id);

CREATE INDEX IF NOT EXISTS ix_knowledge_chunks_search ON knowledge_chunks USING GIN (content_search);
