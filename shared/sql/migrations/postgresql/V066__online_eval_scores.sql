-- Migration: online evals, a judge's scores of an agent's real conversations (#498, part 7)
-- Version: V066
-- Database: PostgreSQL
--
-- One row per agent and session, made before the judge is called, so two processes
-- never score one conversation twice. status: pending | scored | skipped | error.
-- score: the share of the criteria met. details: the judge's verdict per criterion.
-- See shared/utils/online_evals.py.

CREATE TABLE IF NOT EXISTS online_eval_scores (
    id SERIAL PRIMARY KEY,
    agent_name VARCHAR(255) NOT NULL,
    session_id VARCHAR(255) NOT NULL,
    user_id VARCHAR(255),
    status VARCHAR(20) NOT NULL DEFAULT 'pending',
    score DOUBLE PRECISION,
    details TEXT,
    error TEXT,
    judge_model VARCHAR(255),
    conversation_ended_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL,
    scored_at TIMESTAMP,
    project_id INTEGER,
    workspace_id INTEGER,
    CONSTRAINT uq_online_eval_agent_session UNIQUE (agent_name, session_id)
);

CREATE INDEX IF NOT EXISTS ix_online_eval_agent_created ON online_eval_scores (agent_name, created_at);
