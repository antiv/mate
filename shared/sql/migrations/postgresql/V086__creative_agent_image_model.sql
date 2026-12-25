-- Migration: an image model that stays for the creative agent
-- Version: V086
-- Database: PostgreSQL
--
-- V003 gave the creative agent google/gemini-2.5-flash-image, which Google ends on
-- 2027-03-15 at the earliest. gemini-3.1-flash-lite-image is the replacement Google
-- names. An agent an administrator gave another image model stays as it is.

UPDATE agents_config
SET tool_config = REPLACE(tool_config, 'openrouter/google/gemini-2.5-flash-image', 'openrouter/google/gemini-3.1-flash-lite-image')
WHERE name = 'creative_agent'
  AND tool_config LIKE '%openrouter/google/gemini-2.5-flash-image%';
