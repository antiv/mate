-- Migration: approvals, the rule that made a request ask (#498, Approvals with conditions 8.2)
-- Version: V061
-- Database: PostgreSQL
--
-- matched_rule: the condition of the rule in require_confirmation.rules that made
-- the call ask. NULL for a tool that asks on every call, and for requests recorded before.

ALTER TABLE approval_requests ADD COLUMN matched_rule VARCHAR(600);
