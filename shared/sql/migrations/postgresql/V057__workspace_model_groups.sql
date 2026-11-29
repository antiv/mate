-- Migration: a workspace's own list of models for a model group
-- Version: V057
-- Database: PostgreSQL
--
-- A model group's list is the installation's (model_groups.models). A workspace may keep
-- its own for a group, on Models and keys: its agents on group/<name> then go by it, in
-- order, as they go by the installation's list otherwise. Deleting the group or the
-- workspace deletes it.

CREATE TABLE IF NOT EXISTS workspace_model_groups (
    workspace_id INTEGER NOT NULL,
    group_id INTEGER NOT NULL,
    models TEXT NOT NULL,
    updated_by VARCHAR(255),
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (workspace_id, group_id),
    CONSTRAINT fk_workspace_model_groups_workspace FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE,
    CONSTRAINT fk_workspace_model_groups_group FOREIGN KEY (group_id) REFERENCES model_groups(id) ON DELETE CASCADE
);
