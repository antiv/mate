-- Migration: a person's own knowledge source (#587, step 3.1)
-- Version: V079
-- Database: PostgreSQL
--
-- knowledge_sources.owner_user_id: the person a source of kind client is theirs alone,
-- sent from a folder on their computer by an app such as MATE Workroom. Only their own
-- runs search it. NULL for every other source, which the whole project searches.
-- knowledge_sources.sharing: for an owned source, NULL, 'requested' when the owner asks
-- to share it with the project, or 'yes' once an admin of the workspace allowed it.

ALTER TABLE knowledge_sources ADD COLUMN owner_user_id VARCHAR(255);
ALTER TABLE knowledge_sources ADD COLUMN sharing VARCHAR(20);
