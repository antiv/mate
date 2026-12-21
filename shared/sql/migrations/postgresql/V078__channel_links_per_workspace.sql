-- Migration: a linked chat account holds in one workspace (#587, 2.5)
-- Version: V078
-- Database: PostgreSQL
--
-- channel_links.workspace_id: the workspace whose bot the code was sent to. A bot's
-- updates are only as true as its secret token, which the workspace's admins hold, so
-- a link made or undone through one workspace's bot counts in that workspace only
-- (shared/utils/channel_links.py). An account has one link per workspace. Links made
-- before this migration don't say through which bot: they are removed, and are made
-- again with a new code. Codes waiting to be sent stay.

DELETE FROM channel_links WHERE external_id IS NOT NULL;

ALTER TABLE channel_links ADD COLUMN workspace_id INTEGER;

ALTER TABLE channel_links DROP CONSTRAINT uq_channel_links_external;

ALTER TABLE channel_links ADD CONSTRAINT uq_channel_links_external UNIQUE (platform, external_id, workspace_id);
