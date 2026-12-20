-- Migration: the user profile as facts (#587, 0.3)
-- Version: V073
-- Database: PostgreSQL
--
-- person_memories.kind: memory, a fact long-term memory extracted after a conversation,
-- or profile, a fact an agent kept on purpose with remember_about_user. Both belong to
-- a workspace, a root agent and a person, so a profile fact moves, is renamed and is
-- deleted with its agent as a memory is. Existing rows are memories.
-- See documents/design/profile-facts.md and shared/utils/person_memory.py.

ALTER TABLE person_memories ADD COLUMN kind VARCHAR(10) NOT NULL DEFAULT 'memory';
