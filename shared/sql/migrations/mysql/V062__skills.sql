-- Migration: skills of a workspace (#498, Agent Skills 6.1)
-- Version: V062
-- Database: MySQL
--
-- skills: a workspace's skills, each a SKILL.md and the text files of its folder
-- (references/, assets/, scripts/) as JSON, unique by name in the workspace.
-- skill_versions: each save of a skill, deleted with it.
-- MEDIUMTEXT: a skill's files may hold up to 1 MB, past TEXT's 64 KB.

CREATE TABLE IF NOT EXISTS skills (
    id INT AUTO_INCREMENT PRIMARY KEY,
    workspace_id INT NOT NULL,
    name VARCHAR(64) NOT NULL,
    description TEXT NOT NULL,
    skill_md MEDIUMTEXT NOT NULL,
    files MEDIUMTEXT,
    version INT NOT NULL DEFAULT 1,
    created_by VARCHAR(255),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_by VARCHAR(255),
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_skills_workspace_name (workspace_id, name),
    INDEX idx_skills_workspace_id (workspace_id)
);

CREATE TABLE IF NOT EXISTS skill_versions (
    id INT AUTO_INCREMENT PRIMARY KEY,
    skill_id INT NOT NULL,
    version INT NOT NULL,
    name VARCHAR(64) NOT NULL,
    description TEXT NOT NULL,
    skill_md MEDIUMTEXT NOT NULL,
    files MEDIUMTEXT,
    saved_by VARCHAR(255),
    saved_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_skill_versions_skill_version (skill_id, version),
    INDEX idx_skill_versions_skill_id (skill_id),
    FOREIGN KEY (skill_id) REFERENCES skills(id) ON DELETE CASCADE
);
