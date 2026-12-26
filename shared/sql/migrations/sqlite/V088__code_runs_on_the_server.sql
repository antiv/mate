-- Migration: agents that have the code executor go on running on the server
-- Version: V088
-- Database: SQLite
--
-- code_executor.run_in says where an agent's code runs, and without it that is the
-- sandbox. An agent that has the tool before the upgrade keeps the server until an
-- administrator chooses the sandbox on its page (documents/design/code-sandbox.md).
-- A tool_config that isn't JSON stays as it is.

UPDATE agents_config
SET tool_config = CASE json_type(tool_config, '$.code_executor')
    WHEN 'object' THEN json_set(tool_config, '$.code_executor.run_in', 'server')
    ELSE json_set(tool_config, '$.code_executor', json_object('run_in', 'server')) END
WHERE CASE WHEN json_valid(tool_config)
    THEN json_type(tool_config, '$.code_executor') NOT IN ('null', 'false') ELSE 0 END;
