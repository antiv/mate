-- Migration: approvals, an answer that didn't reach the person's channel (#649, 4)
-- Version: V084
-- Database: PostgreSQL
--
-- delivery_error: why Slack, Telegram or WhatsApp refused the agent's answer after the
-- decision. NULL when it was posted, and for a run that came from no channel.

ALTER TABLE approval_requests ADD COLUMN delivery_error VARCHAR(500);
