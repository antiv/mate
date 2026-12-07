-- Migration: knowledge sources and their sync (#555, 2.1)
-- Version: V069
-- Database: PostgreSQL
--
-- A source's settings (config, JSON) and its credentials (encrypted with
-- MATE_SECRET_KEY, JSON inside), a cron schedule and the state of its sync:
-- idle, syncing, ok or error, with the error's text. A document keeps the version
-- the source gave it (a Drive file's modified time, an S3 object's ETag), so an
-- unchanged one isn't read again. See shared/utils/knowledge_sync.py.

ALTER TABLE knowledge_sources ADD COLUMN IF NOT EXISTS config TEXT;
ALTER TABLE knowledge_sources ADD COLUMN IF NOT EXISTS credentials TEXT;
ALTER TABLE knowledge_sources ADD COLUMN IF NOT EXISTS schedule VARCHAR(100);
ALTER TABLE knowledge_sources ADD COLUMN IF NOT EXISTS next_sync_at TIMESTAMP;
ALTER TABLE knowledge_sources ADD COLUMN IF NOT EXISTS last_sync_at TIMESTAMP;
ALTER TABLE knowledge_sources ADD COLUMN IF NOT EXISTS sync_started_at TIMESTAMP;
ALTER TABLE knowledge_sources ADD COLUMN IF NOT EXISTS status VARCHAR(20) NOT NULL DEFAULT 'idle';
ALTER TABLE knowledge_sources ADD COLUMN IF NOT EXISTS error TEXT;
ALTER TABLE knowledge_sources ADD COLUMN IF NOT EXISTS created_by VARCHAR(255);
ALTER TABLE knowledge_documents ADD COLUMN IF NOT EXISTS version VARCHAR(255);
