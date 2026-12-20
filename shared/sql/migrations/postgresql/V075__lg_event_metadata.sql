-- Migration: custom metadata on LangGraph events (#587, step 2)
-- Version: V075
-- Database: PostgreSQL
--
-- lg_events.custom_metadata: the event's customMetadata as JSON, as ADK keeps it on its
-- own events. A hand-over's notice (mate_handoff) and an operator's answer
-- (mate_operator, the name the person sees) keep their marks in the history.
-- See shared/utils/handoff.py.

ALTER TABLE lg_events ADD COLUMN custom_metadata TEXT;
