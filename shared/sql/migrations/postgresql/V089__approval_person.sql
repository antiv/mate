-- Migration: approvals, whether the paused run had a signed-in person (#672, 1.4)
-- Version: V089
-- Database: PostgreSQL
--
-- person_base: MATE's own address as the person's run had it, '' when unknown. The run the
-- inbox resumes then has that person again, with the accounts they connected. NULL when
-- nobody was signed in: a trigger's run, a widget's visitor.

ALTER TABLE approval_requests ADD COLUMN person_base VARCHAR(500);
