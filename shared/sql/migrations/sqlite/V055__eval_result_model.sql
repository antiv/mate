-- Migration: the model an eval result was answered by
-- Version: V055
-- Database: SQLite
--
-- An agent on a model group (shared/utils/model_groups.py) changes its model when the
-- group changes, without a new version, so a result records the model that answered
-- and the group, from the token_usage_logs rows of its run. NULL for an output that was
-- typed in, and for results from before this migration.

ALTER TABLE eval_results ADD COLUMN model_name VARCHAR(255);
ALTER TABLE eval_results ADD COLUMN model_group VARCHAR(40);
