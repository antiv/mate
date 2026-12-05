-- Migration: an app's refresh token family (#498, MATE Desktop 9.5)
-- Version: V064
-- Database: PostgreSQL
--
-- refresh_family: a random id in every refresh token of one sign-in, so a replaced token
-- of the sign-in used again signs the app out, however many refreshes ago it was
-- replaced. NULL for apps signed in before: their refresh tokens carry no family and
-- they sign in again.
-- refreshed_at: when the refresh token was last replaced.

ALTER TABLE app_tokens ADD COLUMN refresh_family VARCHAR(64);
ALTER TABLE app_tokens ADD COLUMN refreshed_at TIMESTAMP;
CREATE UNIQUE INDEX IF NOT EXISTS uq_app_tokens_refresh_family ON app_tokens (refresh_family);
