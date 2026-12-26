-- Migration: agents that have the code executor go on running on the server
-- Version: V088
-- Database: MySQL
--
-- code_executor.run_in says where an agent's code runs, and without it that is the
-- sandbox. An agent that has the tool before the upgrade keeps the server until an
-- administrator chooses the sandbox on its page (documents/design/code-sandbox.md).
-- A tool_config that isn't JSON stays as it is.

UPDATE agents_config
SET tool_config = IF(JSON_TYPE(JSON_EXTRACT(tool_config, '$.code_executor')) = 'OBJECT',
    JSON_SET(tool_config, '$.code_executor.run_in', 'server'),
    JSON_SET(tool_config, '$.code_executor', JSON_OBJECT('run_in', 'server')))
WHERE JSON_UNQUOTE(JSON_EXTRACT(IF(JSON_VALID(tool_config), tool_config, '{}'), '$.code_executor'))
    NOT IN ('null', 'false');
