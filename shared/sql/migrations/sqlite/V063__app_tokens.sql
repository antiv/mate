-- Migration: sign-in from an app (#498, MATE Desktop 9.1)
-- Version: V063
-- Database: SQLite
--
-- app_authorization_codes: a code the browser hands an app on its loopback address,
-- exchanged once, within two minutes, with the PKCE verifier (shared/utils/app_tokens.py).
-- app_tokens: one row per signed-in app: the person's access and refresh tokens, as
-- SHA-256 hashes, with their expiry. A refresh replaces both; previous_refresh_hash
-- tells a refresh token used twice, which deletes the row. Signing an app out deletes
-- its row.

CREATE TABLE IF NOT EXISTS app_authorization_codes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code_hash VARCHAR(64) NOT NULL UNIQUE,
    user_id VARCHAR(255) NOT NULL,
    client_id VARCHAR(64) NOT NULL,
    device_name VARCHAR(100) NOT NULL,
    redirect_uri VARCHAR(255) NOT NULL,
    code_challenge VARCHAR(128) NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at DATETIME NOT NULL
);

CREATE TABLE IF NOT EXISTS app_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id VARCHAR(255) NOT NULL,
    client_id VARCHAR(64) NOT NULL,
    device_name VARCHAR(100) NOT NULL,
    access_hash VARCHAR(64) NOT NULL UNIQUE,
    access_expires_at DATETIME NOT NULL,
    refresh_hash VARCHAR(64) NOT NULL UNIQUE,
    refresh_expires_at DATETIME NOT NULL,
    previous_refresh_hash VARCHAR(64),
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_used_at DATETIME
);

CREATE INDEX IF NOT EXISTS idx_app_tokens_previous_refresh_hash ON app_tokens (previous_refresh_hash);
CREATE INDEX IF NOT EXISTS idx_app_tokens_user_id ON app_tokens (user_id);
