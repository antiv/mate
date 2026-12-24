-- Migration: conversations that are not stored (#649, part 3)
-- Version: V083
-- Database: MySQL
--
-- conversation_deletions: a conversation with `store: false` on /v1, from before its run
-- until it is deleted, so that a server that stops in between leaves nothing behind.
-- No text of the conversation.

CREATE TABLE conversation_deletions (
    id INTEGER AUTO_INCREMENT PRIMARY KEY,
    app_name VARCHAR(255) NOT NULL,
    user_id VARCHAR(255) NOT NULL,
    session_id VARCHAR(255) NOT NULL UNIQUE,
    conversation_key VARCHAR(255) NOT NULL,
    due_at DATETIME NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX ix_conversation_deletions_conversation_key ON conversation_deletions (conversation_key);
CREATE INDEX ix_conversation_deletions_due_at ON conversation_deletions (due_at);
