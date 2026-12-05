-- Migration: online evals, a judge's scores of an agent's real conversations (#498, part 7)
-- Version: V066
-- Database: MySQL
--
-- One row per agent and session, made before the judge is called, so two processes
-- never score one conversation twice. status: pending | scored | skipped | error.
-- score: the share of the criteria met. details: the judge's verdict per criterion.
-- See shared/utils/online_evals.py.

CREATE TABLE online_eval_scores (
    id INT AUTO_INCREMENT PRIMARY KEY,
    agent_name VARCHAR(255) NOT NULL,
    session_id VARCHAR(255) NOT NULL,
    user_id VARCHAR(255),
    status VARCHAR(20) NOT NULL DEFAULT 'pending',
    score DOUBLE,
    details TEXT,
    error TEXT,
    judge_model VARCHAR(255),
    conversation_ended_at DATETIME,
    created_at DATETIME NOT NULL,
    scored_at DATETIME,
    project_id INTEGER,
    workspace_id INTEGER,
    CONSTRAINT uq_online_eval_agent_session UNIQUE (agent_name, session_id)
);

CREATE INDEX ix_online_eval_agent_created ON online_eval_scores (agent_name, created_at);
