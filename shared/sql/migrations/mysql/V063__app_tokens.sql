-- Migration: sign-in from an app (#498, MATE Desktop 9.1)
-- Version: V063
-- Database: MySQL
--
-- app_authorization_codes: a code the browser hands an app on its loopback address,
-- exchanged once, within two minutes, with the PKCE verifier (shared/utils/app_tokens.py).
-- app_tokens: one row per signed-in app: the person's access and refresh tokens, as
-- SHA-256 hashes, with their expiry. A refresh replaces both; previous_refresh_hash
-- tells a refresh token used twice, which deletes the row. Signing an app out deletes
-- its row.

CREATE TABLE IF NOT EXISTS app_authorization_codes (
    id INT AUTO_INCREMENT PRIMARY KEY,
    code_hash VARCHAR(64) NOT NULL,
    user_id VARCHAR(255) NOT NULL,
    client_id VARCHAR(64) NOT NULL,
    device_name VARCHAR(100) NOT NULL,
    redirect_uri VARCHAR(255) NOT NULL,
    code_challenge VARCHAR(128) NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at DATETIME NOT NULL,
    UNIQUE KEY uq_app_authorization_codes_hash (code_hash)
);

CREATE TABLE IF NOT EXISTS app_tokens (
    id INT AUTO_INCREMENT PRIMARY KEY,
    user_id VARCHAR(255) NOT NULL,
    client_id VARCHAR(64) NOT NULL,
    device_name VARCHAR(100) NOT NULL,
    access_hash VARCHAR(64) NOT NULL,
    access_expires_at DATETIME NOT NULL,
    refresh_hash VARCHAR(64) NOT NULL,
    refresh_expires_at DATETIME NOT NULL,
    previous_refresh_hash VARCHAR(64),
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_used_at DATETIME,
    UNIQUE KEY uq_app_tokens_access_hash (access_hash),
    UNIQUE KEY uq_app_tokens_refresh_hash (refresh_hash),
    INDEX idx_app_tokens_previous_refresh_hash (previous_refresh_hash),
    INDEX idx_app_tokens_user_id (user_id)
);
