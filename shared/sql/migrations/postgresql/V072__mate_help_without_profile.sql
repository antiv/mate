-- Migration: MATE Help without the user profile tools (#587, 0.4)
-- Version: V072
-- Database: PostgreSQL
--
-- V071 added "user_profile": true to every agent that existed, MATE Help (V036)
-- included, and on new installations too. A help agent has no use for the person's
-- profile. Only the tool_config V071 left is changed: one an administrator edited
-- since stays as it is.

UPDATE agents_config
SET tool_config = '{"docs": true}'
WHERE name = 'mate_help'
  AND tool_config = '{"user_profile": true, "docs": true}';
