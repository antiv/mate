#!/usr/bin/env python3
"""
Tests for a graph agent's nodes that aren't its sub-agents: they are built with the graph
from their saved configuration, so they hold the tools they may have as its nodes.
"""

import json
import unittest
from typing import Any, List, Set
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from shared.utils import agent_manager
from shared.utils.models import AgentConfig, Base, Project, WidgetApiKey
from shared.utils.utils import reload_agent_cache

CODE = json.dumps({"code_executor": {"run_in": "server"}})
CODE_TOOLS = {"execute_python_code", "execute_shell_command"}


def _edges(*nodes: str) -> str:
    return json.dumps({"edges": [["START", *nodes]]})


class TestGraphNodes(unittest.TestCase):

    def setUp(self) -> None:
        engine = create_engine("sqlite:///:memory:", poolclass=StaticPool,
                               connect_args={"check_same_thread": False})
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine)
        db = MagicMock()
        db.get_session.side_effect = lambda: self.Session()
        for target in ("shared.utils.database_client.get_database_client",
                       "shared.utils.agent_manager.get_database_client"):
            patcher = patch(target, return_value=db)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.manager = agent_manager.AgentManager()
        patcher = patch.object(agent_manager, "get_agent_manager", return_value=self.manager)
        patcher.start()
        self.addCleanup(patcher.stop)
        with self.Session() as session:
            session.add(Project(id=1, name="P"))
            session.commit()
        self.add("reader")
        self.add("coder", tool_config=CODE)
        self.add("graph", type="graph", planner_config=_edges("reader"))

    def add(self, name: str, **fields: Any) -> None:
        with self.Session() as session:
            session.add(AgentConfig(**{"name": name, "type": "llm", "project_id": 1, "instruction": "x",
                                       "description": "x", "model_name": "gemini-2.5-flash", **fields}))
            session.commit()

    def save(self, name: str, **fields: Any) -> None:
        """Saves the agent and reloads it, as the dashboard does."""
        with self.Session() as session:
            session.query(AgentConfig).filter_by(name=name).update(fields)
            session.commit()
        self.assertTrue(reload_agent_cache(name)["success"])

    def widget_key(self, agent_name: str) -> None:
        with self.Session() as session:
            session.add(WidgetApiKey(api_key="wk", project_id=1, agent_name=agent_name, is_active=True))
            session.commit()

    def load(self, name: str) -> Any:
        """The agent as it is kept once loaded, built when it isn't."""
        return self.manager.initialized_agents.get(name) or self.manager.initialize_agent_hierarchy(name)

    def nodes(self, graph: str) -> List[Any]:
        return [node for edge in self.load(graph).edges for node in edge]

    def code_tools(self, graph: str, node: str) -> Set[str]:
        [found] = [n for n in self.nodes(graph) if n.name == node]
        return CODE_TOOLS & {getattr(tool, "__name__", "") for tool in found.tools}

    def test_a_loaded_agent_that_becomes_a_node_behind_a_widget(self) -> None:
        self.widget_key("graph")
        self.assertEqual(CODE_TOOLS, CODE_TOOLS & {getattr(t, "__name__", "") for t in self.load("coder").tools})
        self.load("graph")
        self.save("graph", planner_config=_edges("reader", "coder"))
        self.assertEqual(self.code_tools("graph", "coder"), set())

    def test_a_node_that_was_not_loaded(self) -> None:
        self.save("graph", planner_config=_edges("reader", "coder"))
        self.assertEqual(self.code_tools("graph", "coder"), CODE_TOOLS)

    def test_a_node_named_twice_is_one(self) -> None:
        self.save("graph", planner_config=json.dumps({"edges": [["START", "reader"], ["reader", "coder"]]}))
        first, second = [n for n in self.nodes("graph") if n.name == "reader"]
        self.assertIs(first, second)

    def test_saving_a_node_reloads_the_graph(self) -> None:
        self.save("graph", planner_config=_edges("reader", "coder"))
        self.assertEqual(self.code_tools("graph", "coder"), CODE_TOOLS)
        self.save("coder", tool_config=None)
        self.assertEqual(self.code_tools("graph", "coder"), set())

    def test_nodes_that_lead_back_to_the_graph(self) -> None:
        self.add("other", type="graph", planner_config=_edges("graph"))
        for back in ("graph", "other"):
            self.save("graph", planner_config=_edges("reader", back))
            with self.assertRaisesRegex(ValueError, "leads back to the graph"):
                self.load("graph")


if __name__ == "__main__":
    unittest.main()
