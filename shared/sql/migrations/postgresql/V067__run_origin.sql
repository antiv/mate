-- Migration: where a run came from, on the usage log (#498, part 11)
-- Version: V067
-- Database: PostgreSQL
--
-- origin: the surface a run came in through. The auth server puts it on the run
-- (chat, api, widget, or app:<client id> for a connected app); other runs keep the
-- rules of shared/utils/response_metrics.resolve_origin (trigger, slack, eval, mcp, a2a).
-- NULL for rows written before. agent_responses.origin grows to hold an app's name.

ALTER TABLE token_usage_logs ADD COLUMN origin VARCHAR(80);
ALTER TABLE agent_responses ALTER COLUMN origin TYPE VARCHAR(80);
