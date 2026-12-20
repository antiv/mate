-- Migration: handing a conversation to a person (#587, 1.1)
-- Version: V074
-- Database: SQLite
--
-- handoffs: one row per hand-over of a conversation to an operator. open_session is
-- the session id while the row is waiting or taken, NULL once it is closed, expired or
-- cancelled, so the unique constraint allows one open hand-over per conversation on
-- every database. See documents/design/operator-handoff.md and shared/utils/handoff.py.

CREATE TABLE IF NOT EXISTS handoffs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    status VARCHAR(20) NOT NULL DEFAULT 'waiting',
    workspace_id INTEGER,
    project_id INTEGER,
    agent_name VARCHAR(255) NOT NULL,
    app_name VARCHAR(255) NOT NULL,
    user_id VARCHAR(255) NOT NULL,
    session_id VARCHAR(255) NOT NULL,
    open_session VARCHAR(255),
    channel VARCHAR(20),
    channel_ref VARCHAR(255),
    person VARCHAR(40),
    reason VARCHAR(20) NOT NULL,
    started_by VARCHAR(255),
    note TEXT,
    summary TEXT,
    operator VARCHAR(255),
    new_messages INTEGER NOT NULL DEFAULT 0,
    started_at DATETIME NOT NULL,
    expires_at DATETIME,
    taken_at DATETIME,
    closed_at DATETIME,
    CONSTRAINT uq_handoffs_open_session UNIQUE (open_session)
);

CREATE INDEX IF NOT EXISTS idx_handoffs_workspace_status ON handoffs (workspace_id, status);
CREATE INDEX IF NOT EXISTS idx_handoffs_session ON handoffs (session_id);
