-- Migration: when an expired personal access token was still used
-- Version: V056
-- Database: PostgreSQL
--
-- A client that keeps sending an expired token got 401 and nobody heard of it. The
-- token now records when it was last refused for having expired, and how many times,
-- at most once a minute (server/pat_auth.py), for the token_refused alert condition.

ALTER TABLE personal_access_tokens ADD COLUMN IF NOT EXISTS last_refused_at TIMESTAMP;
ALTER TABLE personal_access_tokens ADD COLUMN IF NOT EXISTS refused_count INTEGER NOT NULL DEFAULT 0;
