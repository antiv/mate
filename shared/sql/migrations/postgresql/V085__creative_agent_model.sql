-- Migration: a model that answers for the creative agent
-- Version: V085
-- Database: PostgreSQL
--
-- V003 gave the creative agent google/gemini-2.5-flash, which OpenRouter no longer
-- has: every call fails. gemini-3.5-flash-lite is Google's replacement for it, at the
-- same price. An agent an administrator gave another model stays as it is.

UPDATE agents_config
SET model_name = 'openrouter/google/gemini-3.5-flash-lite'
WHERE name = 'creative_agent'
  AND model_name = 'openrouter/google/gemini-2.5-flash';
