-- Migration: skills of a workspace (#498, Agent Skills 6.1)
-- Version: V062
-- Database: PostgreSQL
--
-- skills: a workspace's skills, each a SKILL.md and the text files of its folder
-- (references/, assets/, scripts/) as JSON, unique by name in the workspace.
-- skill_versions: each save of a skill, deleted with it.

CREATE TABLE IF NOT EXISTS skills (
    id SERIAL PRIMARY KEY,
    workspace_id INTEGER NOT NULL,
    name VARCHAR(64) NOT NULL,
    description TEXT NOT NULL,
    skill_md TEXT NOT NULL,
    files TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    created_by VARCHAR(255),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_by VARCHAR(255),
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (workspace_id, name)
);

CREATE INDEX IF NOT EXISTS idx_skills_workspace_id ON skills (workspace_id);

CREATE TABLE IF NOT EXISTS skill_versions (
    id SERIAL PRIMARY KEY,
    skill_id INTEGER NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    name VARCHAR(64) NOT NULL,
    description TEXT NOT NULL,
    skill_md TEXT NOT NULL,
    files TEXT,
    saved_by VARCHAR(255),
    saved_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (skill_id, version)
);

CREATE INDEX IF NOT EXISTS idx_skill_versions_skill_id ON skill_versions (skill_id);
