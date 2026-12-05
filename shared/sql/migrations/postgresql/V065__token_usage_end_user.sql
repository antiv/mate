-- Migration: who a run was for, on the usage log (#498, part 10)
-- Version: V065
-- Database: PostgreSQL
--
-- end_user: an HMAC tag of the run's end user, "id:" and 32 hex characters for a
-- value the caller named or the entry point knew, "ip:" for the client's IP address
-- (keyed for one day). Never the value itself. NULL for rows written before, and for
-- runs that came in some other way. See shared/utils/end_users.py.

ALTER TABLE token_usage_logs ADD COLUMN end_user VARCHAR(40);
