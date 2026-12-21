-- Migration: a linked chat account holds in one workspace (#587, 2.5)
-- Version: V078
-- Database: SQLite
--
-- channel_links.workspace_id: the workspace whose bot the code was sent to. A bot's
-- updates are only as true as its secret token, which the workspace's admins hold, so
-- a link made or undone through one workspace's bot counts in that workspace only
-- (shared/utils/channel_links.py). An account has one link per workspace. Links made
-- before this migration don't say through which bot: they are removed, and are made
-- again with a new code. Codes waiting to be sent stay.

CREATE TABLE channel_links_v078 (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform VARCHAR(20) NOT NULL,
    external_id VARCHAR(64),
    user_id VARCHAR(255) NOT NULL,
    workspace_id INTEGER,
    code_hash VARCHAR(64),
    code_expires_at DATETIME,
    created_at DATETIME NOT NULL,
    linked_at DATETIME,
    CONSTRAINT uq_channel_links_external UNIQUE (platform, external_id, workspace_id),
    CONSTRAINT uq_channel_links_code UNIQUE (code_hash)
);

INSERT INTO channel_links_v078 (id, platform, external_id, user_id, workspace_id, code_hash,
                                code_expires_at, created_at, linked_at)
SELECT id, platform, NULL, user_id, NULL, code_hash, code_expires_at, created_at, NULL
FROM channel_links WHERE external_id IS NULL;

DROP TABLE channel_links;

ALTER TABLE channel_links_v078 RENAME TO channel_links;

CREATE INDEX IF NOT EXISTS idx_channel_links_user ON channel_links (user_id);
