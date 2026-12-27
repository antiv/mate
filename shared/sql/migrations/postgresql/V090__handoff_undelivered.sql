-- Migration: hand-overs, the answers that didn't reach the person (#672, 3.5)
-- Version: V090
-- Database: PostgreSQL
--
-- undelivered: a JSON object, the id of a session event (an operator's answer or a notice)
-- and why the person's chat platform refused it. NULL when it refused none.

ALTER TABLE handoffs ADD COLUMN undelivered TEXT;
