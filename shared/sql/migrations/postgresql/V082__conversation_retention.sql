-- Migration: how long an agent's conversations are kept, as confirmed (#649, part 3)
-- Version: V082
-- Database: PostgreSQL
--
-- agents_config.conversation_retention_confirmed: the agent's setting
-- (tool_config.conversations.retention_days) as last confirmed in the dashboard: days,
-- "keep", or NULL for the workspace's default. A shorter time than this one deletes
-- nothing until it is confirmed.

ALTER TABLE agents_config ADD COLUMN conversation_retention_confirmed VARCHAR(10);
