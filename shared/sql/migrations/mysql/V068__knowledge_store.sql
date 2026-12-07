-- Migration: the knowledge store, sources, their documents and chunks (#555, 2.0)
-- Version: V068
-- Database: MySQL
--
-- A chunk keeps its text and, when its source has an embedding model, its vector as
-- float32 little-endian bytes, with the model and the number of dimensions.
-- Keyword search: a FULLTEXT index.
-- On PostgreSQL with pgvector, MATE also keeps knowledge_chunk_vectors, made at run
-- time. See documents/design/knowledge-store.md and shared/utils/knowledge_store.py.

CREATE TABLE knowledge_sources (
    id INT AUTO_INCREMENT PRIMARY KEY,
    workspace_id INTEGER NOT NULL,
    project_id INTEGER NOT NULL,
    kind VARCHAR(20) NOT NULL,
    name VARCHAR(255) NOT NULL,
    embedding_model VARCHAR(255),
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL
);

CREATE INDEX ix_knowledge_sources_project ON knowledge_sources (project_id);

CREATE TABLE knowledge_documents (
    id INT AUTO_INCREMENT PRIMARY KEY,
    workspace_id INTEGER NOT NULL,
    project_id INTEGER NOT NULL,
    source_id INTEGER NOT NULL,
    external_id VARCHAR(1000) NOT NULL,
    title VARCHAR(500),
    url VARCHAR(2000),
    content_hash VARCHAR(64),
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL
);

CREATE INDEX ix_knowledge_documents_source ON knowledge_documents (source_id);

CREATE TABLE knowledge_chunks (
    id INT AUTO_INCREMENT PRIMARY KEY,
    workspace_id INTEGER NOT NULL,
    project_id INTEGER NOT NULL,
    source_id INTEGER NOT NULL,
    document_id INTEGER NOT NULL,
    chunk_index INTEGER NOT NULL,
    content MEDIUMTEXT NOT NULL,
    embedding MEDIUMBLOB,
    embedding_model VARCHAR(255),
    dimensions INTEGER,
    created_at DATETIME NOT NULL,
    FULLTEXT KEY ft_knowledge_chunks_content (content)
);

CREATE INDEX ix_knowledge_chunks_vectors ON knowledge_chunks (project_id, embedding_model, dimensions);
CREATE INDEX ix_knowledge_chunks_document ON knowledge_chunks (document_id);
CREATE INDEX ix_knowledge_chunks_source ON knowledge_chunks (source_id);
