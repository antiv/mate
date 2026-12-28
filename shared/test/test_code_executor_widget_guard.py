#!/usr/bin/env python3
"""
Tests for refusing code_executor on widget-exposed agents (#72).

The executor is explicitly not a sandbox, so granting it to an agent that
anonymous site visitors can prompt through a widget key hands them shell access
to the host. The guard has to fail closed: when it cannot determine exposure it
refuses the tool, because the failure mode of guessing wrong in the other
direction is remote code execution.
"""

import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shared.utils.models import AgentConfig, Base, Project, WidgetApiKey
from shared.utils.tools.tool_factory import ToolFactory

CODE_EXECUTOR_TOOLS = {"execute_python_code", "execute_shell_command"}


class _Guard(unittest.TestCase):

    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:", poolclass=StaticPool,
                                    connect_args={"check_same_thread": False})
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)

        self.db_client = MagicMock()
        self.db_client.get_session.side_effect = lambda: self.Session()
        self.patcher = patch("shared.utils.database_client.get_database_client",
                             return_value=self.db_client)
        self.patcher.start()

        session = self.Session()
        session.add(Project(id=1, name="P"))
        session.commit()
        session.close()

        self.factory = ToolFactory()
        self.config = {"name": "agent_with_executor",
                       "tool_config": json.dumps({"code_executor": {"run_in": "server"}, "user_profile": True})}

    def tearDown(self):
        self.patcher.stop()
        self.engine.dispose()

    def _add_widget_key(self, agent_name, is_active=True):
        session = self.Session()
        session.add(WidgetApiKey(api_key=f"key_{agent_name}_{is_active}", project_id=1,
                                 agent_name=agent_name, is_active=is_active))
        session.commit()
        session.close()

    def _executor_tools(self, config=None):
        tools = self.factory.create_tools(config or self.config)
        return CODE_EXECUTOR_TOOLS.intersection(
            {getattr(t, "__name__", str(t)) for t in tools})

    def _add_agent(self, name, parents=(), project_id=1, **fields):
        session = self.Session()
        session.add(AgentConfig(name=name, type=fields.pop("type", "llm"), project_id=project_id,
                                parent_agents=json.dumps(list(parents)) if parents else None, **fields))
        session.commit()
        session.close()


class TestCodeExecutorWidgetGuard(_Guard):

    def test_agent_without_widget_key_gets_the_tools(self):
        self.assertEqual(self._executor_tools(), CODE_EXECUTOR_TOOLS)

    def test_agent_with_widget_key_is_refused(self):
        self._add_widget_key("agent_with_executor")
        self.assertEqual(self._executor_tools(), set())

    def test_inactive_widget_key_still_refuses(self):
        # Reactivating a key is a dashboard toggle that never touches the agent,
        # so an inactive key is exposure waiting to happen, not absence of it.
        self._add_widget_key("agent_with_executor", is_active=False)
        self.assertEqual(self._executor_tools(), set())

    def test_key_for_a_different_agent_does_not_refuse(self):
        self._add_widget_key("some_other_agent")
        self.assertEqual(self._executor_tools(), CODE_EXECUTOR_TOOLS)

    def test_a_key_of_an_agent_above_refuses(self):
        self._add_agent("root")
        self._add_agent("middle", ["root"])
        self._add_agent("agent_with_executor", ["other_root", "middle"])
        self.assertEqual(self._executor_tools(), CODE_EXECUTOR_TOOLS)
        self._add_widget_key("root")
        self.assertEqual(self._executor_tools(), set())
        with patch.dict(os.environ, {"MATE_ALLOW_CODE_EXECUTOR_ON_WIDGET": "true"}):
            self.assertEqual(self._executor_tools(), CODE_EXECUTOR_TOOLS)

    def test_a_key_of_a_graph_that_names_the_agent_refuses(self):
        self._add_agent("flow", type="graph",
                        planner_config=json.dumps({"edges": [["START", "agent_with_executor"]]}))
        self._add_agent("agent_with_executor")
        self._add_widget_key("flow")
        self.assertEqual(self._executor_tools(), set())

    def test_a_key_of_an_agent_below_or_beside_does_not_refuse(self):
        self._add_agent("root")
        self._add_agent("agent_with_executor", ["root"])
        self._add_agent("child", ["agent_with_executor"])
        self._add_agent("sibling", ["root"])
        self._add_widget_key("child")
        self._add_widget_key("sibling")
        self.assertEqual(self._executor_tools(), CODE_EXECUTOR_TOOLS)

    def test_agents_that_are_each_others_parent_end(self):
        self._add_agent("agent_with_executor", ["other"])
        self._add_agent("other", ["agent_with_executor"])
        self.assertEqual(self._executor_tools(), CODE_EXECUTOR_TOOLS)
        self._add_widget_key("other")
        self.assertEqual(self._executor_tools(), set())

    def test_override_env_var_restores_the_tools(self):
        self._add_widget_key("agent_with_executor")
        with patch.dict(os.environ, {"MATE_ALLOW_CODE_EXECUTOR_ON_WIDGET": "true"}):
            self.assertEqual(self._executor_tools(), CODE_EXECUTOR_TOOLS)

    def test_override_is_off_for_other_values(self):
        self._add_widget_key("agent_with_executor")
        for value in ("", "false", "no", "0"):
            with self.subTest(value=value):
                with patch.dict(os.environ, {"MATE_ALLOW_CODE_EXECUTOR_ON_WIDGET": value}):
                    self.assertEqual(self._executor_tools(), set())

    def test_database_failure_refuses_rather_than_grants(self):
        self.db_client.get_session.side_effect = RuntimeError("db down")
        self.assertEqual(self._executor_tools(), set())

    def test_missing_database_client_refuses(self):
        with patch("shared.utils.database_client.get_database_client", return_value=None):
            self.assertEqual(self._executor_tools(), set())

    def test_other_tools_are_unaffected_by_the_refusal(self):
        self._add_widget_key("agent_with_executor")
        tools = self.factory.create_tools(self.config)
        names = {getattr(t, "__name__", str(t)) for t in tools}
        # The refusal must not take the rest of the agent's toolset down with it.
        self.assertIn("get_user_profile", names)


class TestTheAgentsAreBuiltAnew(_Guard):
    """A loaded agent keeps its tools, so a key that starts or stops reaching one reloads them."""

    def setUp(self):
        super().setUp()
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from server import widget_routes
        from shared.test.request_context_helpers import as_caller
        app = FastAPI()
        app.include_router(widget_routes.dashboard_widget_router)
        as_caller(app, "admin", True)
        self.client = TestClient(app)
        for name in ("agent_with_executor", "other"):
            self._add_agent(name)
        self.tools = []
        answer = MagicMock()

        def reload(url, **_):
            self.assertTrue(url.endswith("/api/reload-all-agents"))
            self.tools.append(self._executor_tools())
            return answer
        self.answer = answer
        for patcher in (patch.object(widget_routes, "get_database_client", return_value=self.db_client),
                        patch.object(widget_routes.httpx, "post", side_effect=reload)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _ok(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _new_key(self, agent_name):
        return self._ok(self.client.post("/dashboard/api/widget-keys", json={
            "project_id": 1, "agent_name": agent_name}))["key"]["id"]

    def test_when_a_key_is_made_moved_and_deleted(self):
        key = f"/dashboard/api/widget-keys/{self._new_key('agent_with_executor')}"
        self.assertEqual(self.tools, [set()])
        self._ok(self.client.put(key, json={"label": "Shop", "agent_name": "agent_with_executor"}))
        self.assertEqual(len(self.tools), 1)
        self._ok(self.client.put(key, json={"agent_name": "other"}))
        self._ok(self.client.put(key, json={"agent_name": "agent_with_executor"}))
        self._ok(self.client.delete(key))
        self.assertEqual(self.tools, [set(), CODE_EXECUTOR_TOOLS, set(), CODE_EXECUTOR_TOOLS])

    def test_an_agent_server_that_fails_does_not_lose_the_key(self):
        import httpx
        self.answer.raise_for_status.side_effect = httpx.ConnectError("down")
        with self.assertLogs("server.widget_routes", "WARNING"):
            self._new_key("other")


if __name__ == "__main__":
    unittest.main()
