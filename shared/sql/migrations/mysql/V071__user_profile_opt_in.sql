-- Migration: the user profile tools become an option per agent (#592)
-- Version: V071
-- Database: MySQL
--
-- Until now the tool factory gave get_user_profile and update_user_profile to every
-- agent. They are now given only to an agent whose tool_config has "user_profile": true
-- (shared/utils/tools/user_profile_tools.py). So that the agents that exist today keep
-- them, "user_profile": true is added to every agent's tool_config here. An agent that
-- already names user_profile keeps its own value. Agents made after this migration,
-- and agents imported from a template, have the tools only when they are turned on.
--
-- tool_config stays JSON when its secrets are encrypted (shared/utils/config_secrets.py),
-- so the key is added as text after the opening brace.

UPDATE agents_config
SET tool_config = '{"user_profile": true}'
WHERE tool_config IS NULL
   OR TRIM(tool_config) = ''
   OR TRIM(tool_config) = 'null'
   OR REPLACE(REPLACE(REPLACE(REPLACE(tool_config, ' ', ''), CHAR(9), ''), CHAR(10), ''), CHAR(13), '') = '{}';

UPDATE agents_config
SET tool_config = CONCAT('{"user_profile": true, ', SUBSTR(TRIM(tool_config), 2))
WHERE TRIM(tool_config) LIKE '{%'
  AND tool_config NOT LIKE '%"user_profile"%';
