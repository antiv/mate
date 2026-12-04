-- Migration: agents moved to another workspace (#495, Move to workspace)
-- Version: V059
-- Database: MySQL
--
-- One row for each agent of a tree moved to a project of another workspace. The
-- agent's conversations (sessions, their memory, app state and stored credentials)
-- stay in the workspace it left: they are keyed by archive_name from then on, which
-- reads as from_workspace_id's, and the moved agent starts without them.

CREATE TABLE IF NOT EXISTS agent_moves (
    id INT AUTO_INCREMENT PRIMARY KEY,
    agent_name VARCHAR(255) NOT NULL,
    archive_name VARCHAR(128) UNIQUE,
    from_workspace_id INT NOT NULL,
    from_project_id INT,
    to_workspace_id INT NOT NULL,
    to_project_id INT,
    moved_by VARCHAR(255),
    moved_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_agent_moves_agent_name (agent_name)
);
