-- Migration: agents moved to another workspace (#495, Move to workspace)
-- Version: V059
-- Database: SQLite
--
-- One row for each agent of a tree moved to a project of another workspace. The
-- agent's conversations (sessions, their memory, app state and stored credentials)
-- stay in the workspace it left: they are keyed by archive_name from then on, which
-- reads as from_workspace_id's, and the moved agent starts without them.

CREATE TABLE IF NOT EXISTS agent_moves (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_name VARCHAR(255) NOT NULL,
    archive_name VARCHAR(128) UNIQUE,
    from_workspace_id INTEGER NOT NULL,
    from_project_id INTEGER,
    to_workspace_id INTEGER NOT NULL,
    to_project_id INTEGER,
    moved_by VARCHAR(255),
    moved_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_agent_moves_agent_name ON agent_moves (agent_name);
