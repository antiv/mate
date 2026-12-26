-- Migration: accounts people connect to an agent's MCP servers (#672, 1.1)
-- Version: V087
-- Database: SQLite
--
-- account_connections: what the MCP SDK's OAuth keeps. A person's tokens for one root
-- agent and one server, and for a short while a sign-in in progress or a client
-- registration. The value is encrypted with MATE_SECRET_KEY, and nothing is written
-- without one. See shared/utils/account_connections.py.

CREATE TABLE IF NOT EXISTS account_connections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    store_key VARCHAR(128) NOT NULL,
    kind VARCHAR(32) NOT NULL,
    user_id VARCHAR(255),
    workspace_id INTEGER,
    agent_config_id INTEGER,
    server_url TEXT,
    value TEXT NOT NULL,
    revision VARCHAR(32) NOT NULL,
    expires_at DATETIME,
    created_at DATETIME NOT NULL,
    last_used_at DATETIME,
    CONSTRAINT uq_account_connections_key UNIQUE (store_key)
);

CREATE INDEX IF NOT EXISTS idx_account_connections_user ON account_connections (user_id);
CREATE INDEX IF NOT EXISTS idx_account_connections_agent ON account_connections (agent_config_id);
CREATE INDEX IF NOT EXISTS idx_account_connections_expires ON account_connections (expires_at);
