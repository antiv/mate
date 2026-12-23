-- Migration: keys for client apps (#649, part 1)
-- Version: V080
-- Database: MySQL
--
-- client_apps: an app (mobile, desktop, a server) that calls the workspace's agents on
-- /v1 without being a person. client_app_agents: the agents it may call, by name.
-- client_app_keys: its keys, only as SHA-256 hashes; an app may have several, so an
-- installed version keeps working until its own key is revoked. An app's id is part of
-- its users' ids (client_app_<id>_...), so an id is never given out twice. See
-- shared/utils/client_apps.py.

CREATE TABLE client_apps (
    id INT AUTO_INCREMENT PRIMARY KEY,
    workspace_id INT NOT NULL,
    name VARCHAR(255) NOT NULL,
    created_by VARCHAR(255),
    created_at DATETIME NOT NULL
);

CREATE INDEX idx_client_apps_workspace ON client_apps (workspace_id);

CREATE TABLE client_app_agents (
    id INT AUTO_INCREMENT PRIMARY KEY,
    app_id INT NOT NULL,
    agent_name VARCHAR(255) NOT NULL,
    CONSTRAINT uq_client_app_agents UNIQUE (app_id, agent_name)
);

CREATE INDEX idx_client_app_agents_agent ON client_app_agents (agent_name);

CREATE TABLE client_app_keys (
    id INT AUTO_INCREMENT PRIMARY KEY,
    app_id INT NOT NULL,
    name VARCHAR(255) NOT NULL,
    key_hash VARCHAR(64) NOT NULL,
    key_prefix VARCHAR(24) NOT NULL,
    created_by VARCHAR(255),
    created_at DATETIME NOT NULL,
    last_used_at DATETIME,
    CONSTRAINT uq_client_app_keys_hash UNIQUE (key_hash)
);

CREATE INDEX idx_client_app_keys_app ON client_app_keys (app_id);
