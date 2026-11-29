#!/usr/bin/env python3
"""
Own servers only (shared/utils/model_groups.py): an agent on such a group keeps its whole
tree there, on save and when the agent is built, and what MATE sends a conversation to
beside the agent's model (a title, a summary, a judge, a guardrail, embeddings) asks
aside_refusal() first.
"""

import os
import unittest
from typing import Any, Dict, Optional
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from shared.test.test_model_groups import COSTS, _addresses
from shared.utils import model_groups
from shared.utils.model_groups import ModelGroupError, aside_refusal, build_refusal, save_refusal
from shared.utils.models import (
    AgentConfig, Base, ModelGroup, Project, Workspace, WorkspaceProviderKey,
)
from shared.utils.utils import ModelContext

LOCAL = "group/local"
CLOUD = "group/standard"


class _Trees(unittest.TestCase):
    """Workspace 1 with a project, the groups local (Own servers only, on the
    installation's Ollama) and standard, and a tree: root, and sub under it."""

    def setUp(self) -> None:
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.addCleanup(engine.dispose)
        self.Session = sessionmaker(bind=engine)
        session = self.Session()
        # The default workspace comes with the tables
        session.add(Workspace(id=2, name="Other", slug="other", allow_platform_keys=False))
        session.flush()
        project = Project(name="p", workspace_id=1)
        other = Project(name="q", workspace_id=2)
        session.add_all([project, other])
        session.flush()
        self.project, self.other_project = project.id, other.id
        session.add_all([
            ModelGroup(name="local", label="Local", own_servers_only=True,
                       models='[{"model": "ollama/llama3.1", "confirmed": []}]'),
            ModelGroup(name="standard", label="Standard", models='[{"model": "openai/gpt-4o", "confirmed": []}]'),
        ])
        session.commit()
        session.close()
        db = MagicMock()
        db.get_session.side_effect = lambda: self.Session()
        for patcher in (patch("shared.utils.database_client.get_database_client", return_value=db),
                        patch("litellm.model_cost", COSTS),
                        patch.dict(os.environ, {"OPENAI_API_KEY": "k"}),
                        _addresses(localhost="127.0.0.1", api__openai__com="162.159.140.245",
                                   ollama__example__com="8.8.8.8")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _agent(self, name: str, model: Optional[str], parents: Optional[str] = None,
               kind: str = "llm", project: Optional[int] = None, disabled: bool = False) -> None:
        session = self.Session()
        session.add(AgentConfig(name=name, type=kind, model_name=model, parent_agents=parents,
                                project_id=project or self.project, disabled=disabled))
        session.commit()
        session.close()

    def _save(self, config: Dict[str, Any], stored: Optional[Dict[str, Any]] = None) -> Optional[str]:
        session = self.Session()
        try:
            return save_refusal(session, {"project_id": self.project, **config}, stored)
        finally:
            session.close()


class TestTrees(_Trees):

    def test_a_tree_with_an_agent_on_own_servers_stays_there(self) -> None:
        self._agent("root", LOCAL)
        # A sub-agent elsewhere would see the root's conversation
        refusal = self._save({"name": "sub", "model_name": "openai/gpt-4o", "parent_agents": ["root"]})
        self.assertIn("sub is in one agent tree with root", refusal)
        self.assertIsNone(self._save({"name": "sub", "model_name": LOCAL, "parent_agents": ["root"]}))
        # A loop or graph agent has no model of its own
        self.assertIsNone(self._save({"name": "steps", "type": "loop", "model_name": None,
                                      "parent_agents": ["root"]}))

    def test_either_way_and_through_the_whole_tree(self) -> None:
        self._agent("root", "openai/gpt-4o")
        self._agent("mid", CLOUD, '["root"]')
        # A local agent under them: the root sees what it says
        refusal = self._save({"name": "leaf", "model_name": LOCAL, "parent_agents": ["mid"]})
        self.assertIn("mid", refusal)
        # Nor may an agent of the tree leave it later, nor one turned off come back so
        self._agent("solo", LOCAL)
        self._agent("off", LOCAL, '["solo"]', disabled=True)
        stored = {"name": "off", "model_name": LOCAL, "parent_agents": '["solo"]', "type": "llm",
                  "project_id": self.project}
        self.assertIsNotNone(self._save({"name": "off", "model_name": "gemini-2.5-flash"}, stored))
        # Nor a rename that leaves the tree on another model
        self.assertIsNotNone(self._save({"name": "renamed", "model_name": "gemini-2.5-flash"}, stored))

    def test_a_tree_off_own_servers_is_as_before(self) -> None:
        self._agent("root", "openai/gpt-4o")
        self.assertIsNone(self._save({"name": "sub", "model_name": CLOUD, "parent_agents": ["root"]}))
        self.assertIsNone(self._save({"name": "sub", "model_name": None, "parent_agents": ["root"]}))

    def test_an_agent_that_would_leave_is_not_built(self) -> None:
        from shared.utils.utils import create_model_from_agent_config
        self._agent("root", LOCAL)
        # Stored where no save was checked
        self._agent("sub", "openai/gpt-4o", '["root"]')
        self.assertIsNone(build_refusal({"name": "root", "model_name": LOCAL}))
        self.assertIn("not built", build_refusal({"name": "sub", "model_name": "openai/gpt-4o"}))
        with self.assertRaises(ModelGroupError):
            create_model_from_agent_config({"name": "sub", "model_name": "openai/gpt-4o", "project_id": self.project})
        # Another workspace's agent of the same shape is its own tree
        self._agent("elsewhere", "openai/gpt-4o", '["root"]', project=self.other_project)
        self.assertIsNone(build_refusal({"name": "elsewhere", "model_name": "openai/gpt-4o"}))

    def test_own_servers_only_is_not_turned_on_under_a_mixed_tree(self) -> None:
        self._agent("root", CLOUD)
        self._agent("sub", "openai/gpt-4o", '["root"]')
        session = self.Session()
        try:
            group = session.query(ModelGroup).filter_by(name="standard").one()
            self.assertIn("sub", model_groups.own_servers_refusal(session, group))
            session.query(AgentConfig).filter_by(name="sub").update({"model_name": CLOUD})
            session.commit()
            self.assertIsNone(model_groups.own_servers_refusal(session, group))
        finally:
            session.close()


class TestAside(_Trees):

    def test_a_model_beside_the_agent_stays_on_own_servers_with_it(self) -> None:
        self._agent("root", LOCAL)
        self._agent("sub", LOCAL, '["root"]')
        self._agent("cloudy", CLOUD)
        refusal = aside_refusal("openai/gpt-4o", ModelContext(agent_name="sub"))
        self.assertIn("sub keep conversations on your own servers", refusal)
        # A bare name is placed as litellm places it
        self.assertIn("openai", aside_refusal("gpt-4o", ModelContext(agent_name="root")))
        self.assertIsNone(aside_refusal("ollama/llama3.1", ModelContext(agent_name="root")))
        self.assertIsNone(aside_refusal("openai/gpt-4o", ModelContext(agent_name="cloudy")))
        self.assertIsNone(aside_refusal(None, ModelContext(agent_name="root")))
        # Memory blocks are the project's: one of its agents keeps to its own servers
        self.assertIsNotNone(aside_refusal("gemini/gemini-embedding-001", ModelContext(project_id=self.project)))
        self.assertIsNone(aside_refusal("gemini/gemini-embedding-001", ModelContext(project_id=self.other_project)))

    def test_the_workspace_s_own_endpoint_is_where_the_call_goes(self) -> None:
        self._agent("there", LOCAL, project=self.other_project)
        session = self.Session()
        session.add(WorkspaceProviderKey(workspace_id=2, provider="ollama", api_key="k",
                                         base_url="http://ollama.example.com:11434"))
        session.commit()
        session.close()
        # The installation's Ollama is local, the workspace's isn't
        self.assertIn("ollama.example.com", aside_refusal("ollama/llama3.1", ModelContext(agent_name="there")))

    def test_the_callers_skip_the_model(self) -> None:
        from shared.utils import embedding_service
        from shared.utils.agent_improver import ImproveError, propose_instruction
        from shared.utils.eval_runner import EvalRunner
        from shared.utils.guardrails.hallucination import check_hallucination
        self._agent("root", LOCAL)
        context = ModelContext(agent_name="root", project_id=self.project)
        with patch("litellm.completion") as completion, patch("litellm.embedding") as embedding, \
                patch.dict(os.environ, {"EMBEDDING_MODEL": "openai/text-embedding-3-small"}):
            self.assertIsNone(embedding_service.embed_texts(["a secret"], ModelContext(project_id=self.project)))
            result = check_hallucination("a secret", "block", "output", {"model": "openai/gpt-4o"}, context=context)
            self.assertFalse(result.triggered)
            self.assertIn("skipped", result.details)
            with self.assertRaisesRegex(ImproveError, "own servers"):
                propose_instruction("i", "d", "q", "a", None, None, "openai/gpt-4o", context=context)
            case = MagicMock(id=1, agent_name="root", eval_method="llm_judge", threshold=None,
                             judge_model="openai/gpt-4o", input="q", expected_output="a")
            judged = EvalRunner().score_output(case, "a secret", 1)
            self.assertIsNone(judged.score)
            self.assertIn("Skipped", judged.details)
            completion.assert_not_called()
            embedding.assert_not_called()


if __name__ == "__main__":
    unittest.main()
