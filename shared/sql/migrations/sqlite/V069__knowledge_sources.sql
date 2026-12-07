-- Migration: knowledge sources and their sync (#555, 2.1)
-- Version: V069
-- Database: SQLite
--
-- A source's settings (config, JSON) and its credentials (encrypted with
-- MATE_SECRET_KEY, JSON inside), a cron schedule and the state of its sync:
-- idle, syncing, ok or error, with the error's text. A document keeps the version
-- the source gave it (a Drive file's modified time, an S3 object's ETag), so an
-- unchanged one isn't read again. See shared/utils/knowledge_sync.py.

ALTER TABLE knowledge_sources ADD COLUMN config TEXT;
ALTER TABLE knowledge_sources ADD COLUMN credentials TEXT;
ALTER TABLE knowledge_sources ADD COLUMN schedule VARCHAR(100);
ALTER TABLE knowledge_sources ADD COLUMN next_sync_at DATETIME;
ALTER TABLE knowledge_sources ADD COLUMN last_sync_at DATETIME;
ALTER TABLE knowledge_sources ADD COLUMN sync_started_at DATETIME;
ALTER TABLE knowledge_sources ADD COLUMN status VARCHAR(20) NOT NULL DEFAULT 'idle';
ALTER TABLE knowledge_sources ADD COLUMN error TEXT;
ALTER TABLE knowledge_sources ADD COLUMN created_by VARCHAR(255);
ALTER TABLE knowledge_documents ADD COLUMN version VARCHAR(255);
