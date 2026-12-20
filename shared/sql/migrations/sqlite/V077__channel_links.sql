-- Migration: a chat account linked to a MATE user (#587, 2.2)
-- Version: V077
-- Database: SQLite
--
-- channel_links: a person's account on a chat platform (a Telegram user id), linked to
-- their MATE user so a click on Approve there is theirs. A row starts with code_hash,
-- the sha256 of a one-time code the user got in MATE, and no external_id; sending the
-- code to the bot (/link) fills external_id and clears the code. See
-- shared/utils/channel_links.py.

CREATE TABLE IF NOT EXISTS channel_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform VARCHAR(20) NOT NULL,
    external_id VARCHAR(64),
    user_id VARCHAR(255) NOT NULL,
    code_hash VARCHAR(64),
    code_expires_at DATETIME,
    created_at DATETIME NOT NULL,
    linked_at DATETIME,
    CONSTRAINT uq_channel_links_external UNIQUE (platform, external_id),
    CONSTRAINT uq_channel_links_code UNIQUE (code_hash)
);

CREATE INDEX IF NOT EXISTS idx_channel_links_user ON channel_links (user_id);
