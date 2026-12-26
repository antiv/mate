-- Migration: agents that have the code executor go on running on the server
-- Version: V088
-- Database: PostgreSQL
--
-- code_executor.run_in says where an agent's code runs, and without it that is the
-- sandbox. An agent that has the tool before the upgrade keeps the server until an
-- administrator chooses the sandbox on its page (documents/design/code-sandbox.md).
-- A tool_config that isn't JSON stays as it is.

DO $$
DECLARE
    agent RECORD;
    tools JSONB;
BEGIN
    FOR agent IN SELECT id, tool_config FROM agents_config WHERE tool_config LIKE '%code_executor%' LOOP
        BEGIN
            tools := agent.tool_config::jsonb;
            IF jsonb_typeof(tools->'code_executor') = 'object' THEN
                tools := jsonb_set(tools, '{code_executor,run_in}', '"server"');
            ELSIF tools->'code_executor' NOT IN ('null'::jsonb, 'false'::jsonb) THEN
                tools := jsonb_set(tools, '{code_executor}', '{"run_in": "server"}');
            ELSE
                CONTINUE;
            END IF;
            UPDATE agents_config SET tool_config = tools::text WHERE id = agent.id;
        EXCEPTION WHEN data_exception THEN
            NULL;
        END;
    END LOOP;
END $$;
