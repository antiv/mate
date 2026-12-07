-- Migration: long-term memory per person (#555, part 1)
-- Version: V070
-- Database: SQLite
--
-- person_memories: short facts an agent remembers about a person, extracted from
-- their conversations after they end. A memory belongs to a workspace, a root agent
-- (agent_name) and a person: the run's end-user tag (id:<hmac>, shared/utils/end_users.py),
-- never the value it was made from. via says which kind of entry point the person came
-- through (user, widget, app) and via_id the widget key's id or the token owner's user
-- id, so their memories can be found and deleted. The vector, when an embedding model
-- is set, is float32 little-endian bytes as in knowledge_chunks. expires_at is
-- updated_at plus the agent's retention.
--
-- memory_extractions: how far each conversation was read, one row per agent and
-- session, claimed before the model is called. status: running | done | skipped | error.
-- See shared/utils/person_memory.py and shared/utils/memory_extraction.py.

CREATE TABLE IF NOT EXISTS person_memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id INTEGER NOT NULL,
    project_id INTEGER,
    agent_name VARCHAR(255) NOT NULL,
    person VARCHAR(40) NOT NULL,
    via VARCHAR(10) NOT NULL,
    via_id VARCHAR(255),
    content TEXT NOT NULL,
    embedding BLOB,
    embedding_model VARCHAR(255),
    dimensions INTEGER,
    session_id VARCHAR(255),
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    expires_at DATETIME NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_person_memories_person ON person_memories (workspace_id, agent_name, person);
CREATE INDEX IF NOT EXISTS ix_person_memories_expires ON person_memories (expires_at);

CREATE TABLE IF NOT EXISTS memory_extractions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_name VARCHAR(255) NOT NULL,
    session_id VARCHAR(255) NOT NULL,
    person VARCHAR(40),
    status VARCHAR(20) NOT NULL DEFAULT 'running',
    extracted_through DATETIME,
    events_read INTEGER NOT NULL DEFAULT 0,
    model VARCHAR(255),
    error TEXT,
    claimed_at DATETIME,
    created_at DATETIME NOT NULL,
    updated_at DATETIME,
    project_id INTEGER,
    workspace_id INTEGER,
    CONSTRAINT uq_memory_extraction_agent_session UNIQUE (agent_name, session_id)
);
