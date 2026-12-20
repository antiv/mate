-- Migration: preparing a hand-over for the team (#587, step 2)
-- Version: V076
-- Database: PostgreSQL
--
-- handoffs.prepared_at: when the background pass claimed the hand-over to tell the
-- team and to write its summary (shared/utils/handoff_prepare.py). NULL until then;
-- a hand-over is prepared once.

ALTER TABLE handoffs ADD COLUMN prepared_at TIMESTAMP;
