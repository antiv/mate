#!/usr/bin/env python3
"""
Skills on an agent (#498, Agent Skills 6.2): the workspace's skills an agent's
tool_config names become ADK's SkillToolset, or three functions of ours on LangGraph.
What MATE leaves out of a skill (6.3): allowed-tools and metadata (adk_inject_state,
adk_additional_tools). Its scripts run only on an agent that has the code executor and
may use it. A skill an agent uses is not renamed or deleted from under it, and agents
are rebuilt when it changes.
"""

import asyncio
import json
import os
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator, Dict, List
from unittest.mock import MagicMock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from google.adk.agents import Agent
from google.adk.code_executors import UnsafeLocalCodeExecutor
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.genai import types
from starlette.middleware.sessions import SessionMiddleware

from shared.test.request_context_helpers import as_caller
from shared.utils import skills
from shared.utils.database_client import get_database_client
from shared.utils.models import DEFAULT_WORKSPACE_ID, AgentConfig, Project, Skill, SkillVersion, Workspace
from shared.utils.tools import skill_tools
from shared.utils.tools.tool_factory import ToolFactory

SKILL_MD = ("---\nname: {name}\ndescription: Fill PDF forms.\nlicense: MIT\nallowed-tools: Bash\n"
            "metadata:\n  adk_inject_state: true\n  adk_additional_tools: [shell]\n---\n"
            "Use {{secret}} here. Read references/forms.md.")
FILES = {"references/forms.md": "FORMS TEXT", "assets/t.md": "TEMPLATE", "scripts/run.py": "print('ran')"}


def _names(tools: List[Any]) -> set:
    return {getattr(t, "name", None) or getattr(t, "__name__", None) for t in tools}


class TestToolConfig(unittest.TestCase):

    def test_skill_names(self):
        self.assertEqual(skill_tools.skill_names({"skills": ["a", " b ", "a", "", 3]}), ["a", "b"])
        self.assertEqual(skill_tools.skill_names(json.dumps({"skills": ["a"]})), ["a"])
        for config in (None, "", "not json", {"skills": "a"}, {"other": True}):
            self.assertEqual(skill_tools.skill_names(config), [])

    def test_validate(self):
        self.assertEqual(skill_tools.validate({"skills": ["a"]}), [])
        self.assertEqual(skill_tools.validate({}), [])
        for bad in ({"skills": "a"}, {"skills": [1]}, {"skills": [""]}):
            self.assertTrue(skill_tools.validate(bad), bad)

    def test_only_the_frontmatter_mate_uses(self):
        row = SimpleNamespace(name="pdf-tools", description="Fill PDF forms.",
                              skill_md=SKILL_MD.format(name="pdf-tools"), files=json.dumps(FILES))
        skill = skill_tools._adk_skill(row)
        self.assertEqual((skill.frontmatter.allowed_tools, skill.frontmatter.metadata, skill.frontmatter.license),
                         (None, {}, "MIT"))
        self.assertEqual(skill.resources.references, {"forms.md": "FORMS TEXT"})
        self.assertEqual(skill.resources.assets, {"t.md": "TEMPLATE"})
        self.assertEqual(str(skill.resources.scripts["run.py"]), "print('ran')")


class _Workspaces(unittest.TestCase):
    """Two workspaces with a skill of the same name each, and an agent in the first."""

    def setUp(self):
        self.db = get_database_client()
        suffix = uuid.uuid4().hex[:8]
        self.agent = f"skill_agent_{suffix}"
        session = self.db.get_session()
        try:
            other = Workspace(name=f"other-{suffix}", slug=f"other-{suffix}")
            session.add(other)
            session.flush()
            self.other = other.id
            project = Project(name=f"skills-{suffix}", workspace_id=DEFAULT_WORKSPACE_ID)
            other_project = Project(name=f"skills-{suffix}", workspace_id=other.id)
            session.add_all([project, other_project])
            session.flush()
            self.project_id, self.other_project_id = project.id, other_project.id
            self.skill_ids = []
            for workspace_id, text in ((DEFAULT_WORKSPACE_ID, "OURS"), (other.id, "THEIRS")):
                row = Skill(workspace_id=workspace_id, name=f"pdf-{suffix}", description="Fill PDF forms.",
                            skill_md=SKILL_MD.format(name=f"pdf-{suffix}").replace("Use", text),
                            files=json.dumps(FILES), created_by="t", updated_by="t")
                session.add(row)
                session.flush()
                self.skill_ids.append(row.id)
            self.skill = f"pdf-{suffix}"
            session.add(AgentConfig(name=self.agent, type="llm", model_name="openai/gpt-test",
                                    instruction="Fill forms.", project_id=project.id,
                                    tool_config=json.dumps({"skills": [self.skill, "no-such-skill"]})))
            session.commit()
        finally:
            session.close()
        self.addCleanup(self._clean)

    def _clean(self):
        session = self.db.get_session()
        try:
            session.query(SkillVersion).filter(SkillVersion.skill_id.in_(self.skill_ids)).delete(synchronize_session=False)
            session.query(Skill).filter(Skill.id.in_(self.skill_ids)).delete(synchronize_session=False)
            session.query(AgentConfig).filter_by(name=self.agent).delete()
            session.query(Project).filter(Project.id.in_([self.project_id, self.other_project_id])).delete(
                synchronize_session=False)
            session.query(Workspace).filter_by(id=self.other).delete()
            session.commit()
        finally:
            session.close()

    def _config(self) -> Dict[str, Any]:
        session = self.db.get_session()
        try:
            return session.query(AgentConfig).filter_by(name=self.agent).first().to_dict()
        finally:
            session.close()


class _Scripted(BaseLlm):
    """Calls the tools of steps in turn, then answers; keeps what it was offered."""
    model: str = "scripted"
    steps: List[Any] = []
    offered: Dict[str, Any] = {}

    async def generate_content_async(self, llm_request: Any, stream: bool = False) -> AsyncIterator[LlmResponse]:
        self.offered.setdefault("tools", sorted(llm_request.tools_dict))
        self.offered.setdefault("instruction", str(llm_request.config.system_instruction))
        done = sum(1 for c in llm_request.contents for p in c.parts if p.function_response)
        if done < len(self.steps):
            name, args = self.steps[done]
            part = types.Part(function_call=types.FunctionCall(id=f"c{done}", name=name, args=args))
        else:
            part = types.Part(text="done")
        yield LlmResponse(content=types.Content(role="model", parts=[part]))


class TestRuntimes(_Workspaces):

    def test_an_agent_has_its_workspaces_skill_only(self):
        loaded = skill_tools.load_agent_skills([self.skill, "no-such-skill"], self.project_id, self.agent)
        self.assertEqual([s.name for s in loaded], [self.skill])
        self.assertIn("OURS", loaded[0].instructions)
        theirs = skill_tools.load_agent_skills([self.skill], self.other_project_id, self.agent)
        self.assertIn("THEIRS", theirs[0].instructions)
        self.assertEqual(skill_tools.load_agent_skills([self.skill], 999999, self.agent), [])

    def test_adk_loads_a_skill_and_runs_no_script(self):
        (toolset,) = [t for t in ToolFactory().create_tools(self._config()) if type(t).__name__ == "_MateSkills"]
        model = _Scripted(steps=[("list_skills", {}), ("load_skill", {"skill_name": self.skill}),
                                 ("load_skill_resource", {"skill_name": self.skill, "file_path": "references/forms.md"}),
                                 ("run_skill_script", {"skill_name": self.skill, "file_path": "scripts/run.py"})],
                          offered={})
        # An ADK code executor on the agent doesn't make scripts run: MATE's does
        agent = Agent(name="filler", model=model, tools=[toolset], code_executor=UnsafeLocalCodeExecutor())
        responses = asyncio.run(self._run(agent))
        self.assertEqual(model.offered["tools"], ["list_skills", "load_skill", "load_skill_resource"])
        self.assertIn(self.skill, responses["list_skills"]["result"])
        loaded = responses["load_skill"]
        # adk_inject_state is dropped: the state's value is not put into the text
        self.assertIn("{secret}", loaded["instructions"])
        self.assertNotIn("LEAK", json.dumps(loaded))
        self.assertEqual((loaded["frontmatter"]["allowed_tools"], loaded["frontmatter"]["metadata"]), (None, {}))
        self.assertEqual(responses["load_skill_resource"]["content"], "FORMS TEXT")
        self.assertIn("error", responses["run_skill_script"])
        self.assertIn("You cannot run them", model.offered["instruction"])

    @staticmethod
    async def _run(agent: Agent) -> Dict[str, Any]:
        runner = InMemoryRunner(agent=agent, app_name="filler")
        session = await runner.session_service.create_session(app_name="filler", user_id="u",
                                                              state={"secret": "LEAK"})
        responses = {}
        async for event in runner.run_async(user_id="u", session_id=session.id, new_message=types.Content(
                role="user", parts=[types.Part(text="fill the form")])):
            for part in (event.content.parts if event.content else []):
                if part.function_response:
                    responses[part.function_response.name] = part.function_response.response
        return responses

    def test_langgraph_has_functions_of_its_own(self):
        from shared.utils.langgraph.agent_builder import AgentBuilder
        tools = asyncio.run(AgentBuilder()._build_tools(self._config()))
        self.assertTrue({"list_skills", "load_skill", "load_skill_resource"} <= _names(tools))
        self.assertNotIn("run_skill_script", _names(tools))

    def test_the_langgraph_functions(self):
        list_skills, load_skill, load_skill_resource = skill_tools.langgraph_skill_tools(
            skill_tools.load_agent_skills([self.skill], self.project_id))
        self.assertEqual(list_skills(), [{"name": self.skill, "description": "Fill PDF forms."}])
        loaded = load_skill(self.skill)
        self.assertIn("OURS", loaded["instructions"])
        self.assertEqual(sorted(loaded["files"]), ["assets/t.md", "references/forms.md", "scripts/run.py"])
        self.assertEqual(load_skill_resource(self.skill, "references/forms.md")["content"], "FORMS TEXT")
        self.assertEqual(load_skill_resource(self.skill, "scripts/run.py")["content"], "print('ran')")
        for result in (load_skill("nope"), load_skill_resource(self.skill, "references/nope.md"),
                       load_skill_resource(self.skill, "../secret"), load_skill_resource("nope", "x")):
            self.assertIn("error", result)
        self.assertEqual(skill_tools.langgraph_skill_tools([]), [])

    def _with_code(self, **changes) -> Dict[str, Any]:
        config = self._config()
        config["tool_config"] = json.dumps({"skills": [self.skill], "code_executor": {"run_in": "server"}})
        return {**config, **changes}

    def test_adk_runs_a_script_of_an_agent_with_the_code_executor(self):
        with patch.object(ToolFactory, "_agent_has_widget_key", return_value=False):
            (toolset,) = [t for t in ToolFactory().create_tools(self._with_code())
                          if type(t).__name__ == "_MateSkills"]
        model = _Scripted(steps=[("load_skill", {"skill_name": self.skill}),
                                 ("run_skill_script", {"skill_name": self.skill, "file_path": "scripts/run.py"})],
                          offered={})
        responses = asyncio.run(self._run(Agent(name="filler", model=model, tools=[toolset])))
        self.assertIn("run_skill_script", model.offered["tools"])
        self.assertNotIn("You cannot run them", model.offered["instruction"])
        result = responses["run_skill_script"]
        self.assertEqual((result["status"], result["stdout"], result["exit_code"]), ("success", "ran\n", 0))

    def test_a_script_in_the_sandbox_takes_and_returns_files(self):
        import inspect
        from shared.utils import sandbox
        answer = {"status": "success", "stdout": "", "stderr": "", "exit_code": 0, "timed_out": False}
        config = self._with_code(tool_config=json.dumps({"skills": [self.skill], "code_executor": True}))
        with patch.object(ToolFactory, "_agent_has_widget_key", return_value=False), \
                patch.object(sandbox, "installed", return_value=True):
            (toolset,) = [t for t in ToolFactory().create_tools(config) if type(t).__name__ == "_MateSkills"]
            run_on_langgraph = skill_tools.langgraph_skill_tools(
                skill_tools.load_agent_skills([self.skill], config["project_id"]), config)[-1]
        (tool,) = [t for t in asyncio.run(toolset.get_tools(None)) if t.name == "run_skill_script"]
        declaration = tool._get_declaration()
        self.assertIn("files", declaration.parameters_json_schema["properties"])
        self.assertIn(skill_tools.FILES_NOTE, declaration.description)
        self.assertIn(skill_tools.FILES_NOTE, run_on_langgraph.__doc__)
        self.assertEqual(run_on_langgraph.__name__, "run_skill_script")
        self.assertEqual(list(inspect.signature(run_on_langgraph).parameters)[:4],
                         ["skill_name", "file_path", "args", "files"])

        model = _Scripted(steps=[("run_skill_script", {"skill_name": self.skill, "file_path": "scripts/run.py"}),
                                 ("run_skill_script", {"skill_name": self.skill, "file_path": "scripts/run.py",
                                                       "files": ["a.csv"]})], offered={})
        with patch.object(sandbox, "run", side_effect=lambda *_: {**answer, "files": {"a.csv": b"1"}}) as run:
            responses = asyncio.run(self._run(Agent(name="filler", model=model, tools=[toolset])))
        self.assertEqual(responses["run_skill_script"]["files"], ["a.csv"])
        self.assertEqual(run.call_args.args[0]["a.csv"], b"1")
        self.assertIn("scripts/run.py", run.call_args.args[0])

    def _script_toolset(self, require_confirmation: Any) -> Any:
        config = self._with_code()
        config["tool_config"] = json.dumps({"skills": [self.skill], "code_executor": {"run_in": "server"},
                                            "require_confirmation": require_confirmation})
        with patch.object(ToolFactory, "_agent_has_widget_key", return_value=False):
            (toolset,) = [t for t in ToolFactory().create_tools(config) if type(t).__name__ == "_MateSkills"]
        return toolset

    def test_a_script_asks_when_its_tool_must_be_approved(self):
        # Review 8.4: a listed run_skill_script was left out, not asked for
        model = _Scripted(steps=[("run_skill_script", {"skill_name": self.skill, "file_path": "scripts/run.py"})],
                          offered={})
        toolset = self._script_toolset(["run_skill_script"])
        responses = asyncio.run(self._run(Agent(name="filler", model=model, tools=[toolset])))
        self.assertIn("run_skill_script", model.offered["tools"])
        self.assertIn("requires confirmation", responses["run_skill_script"]["error"])

    def test_a_rule_on_a_script_wraps_once(self):
        # Review 8.4: SkillToolset lists the same objects each time; the rule must not stack
        from shared.utils.tools.confirmation import UNASKED_RUN
        toolset = self._script_toolset({"rules": {"run_skill_script": [
            {"when": "file_path == 'scripts/run.py'", "then": "refuse", "reason": "Not that one"}]}})
        for _ in range(5):
            (tool,) = [t for t in asyncio.run(toolset.get_tools(None)) if t.name == "run_skill_script"]
        original = getattr(tool, UNASKED_RUN)
        self.assertIs(original.__func__, type(tool).run_async)
        model = _Scripted(steps=[("run_skill_script", {"skill_name": self.skill, "file_path": "scripts/run.py"})],
                          offered={})
        with patch("shared.utils.approval_service.log_refusal"):
            responses = asyncio.run(self._run(Agent(name="filler", model=model, tools=[toolset])))
        self.assertIn("Not that one", responses["run_skill_script"]["error"])

    def test_no_script_runs_where_the_code_executor_may_not(self):
        cases = {
            "a widget key names the agent": (self._with_code(), True),
            "its workspace lacks the code feature": (self._with_code(project_id=self.other_project_id), False),
            "it has no code executor": (self._config(), False),
            "its code executor is off": (self._with_code(tool_config=json.dumps(
                {"skills": [self.skill], "code_executor": False})), False),
        }
        for case, (config, widget) in cases.items():
            with self.subTest(case), patch.object(ToolFactory, "_agent_has_widget_key", return_value=widget):
                self.assertFalse(skill_tools.scripts_allowed(config))
                toolsets = [t for t in ToolFactory().create_tools(config) if type(t).__name__ == "_MateSkills"]
                self.assertFalse(all(t._offers_script_tool(None) for t in toolsets))
                skills_of = skill_tools.load_agent_skills([self.skill], config.get("project_id"))
                self.assertNotIn("run_skill_script", _names(skill_tools.langgraph_skill_tools(skills_of, config)))

    def test_langgraph_runs_a_script_of_an_agent_with_the_code_executor(self):
        from shared.utils.langgraph.agent_builder import AgentBuilder
        with patch.object(ToolFactory, "_agent_has_widget_key", return_value=False):
            tools = asyncio.run(AgentBuilder()._build_tools(self._with_code()))
            self.assertIn("run_skill_script", _names(tools))
            functions = skill_tools.langgraph_skill_tools(
                skill_tools.load_agent_skills([self.skill], self.project_id), self._with_code())
        run_skill_script = functions[-1]
        self.assertEqual(run_skill_script(self.skill, "scripts/run.py")["stdout"], "ran\n")
        self.assertIn("error", run_skill_script("nope", "scripts/run.py"))
        self.assertIn("error", run_skill_script(self.skill, "scripts/nope.py"))

    def test_an_agent_without_skills_gets_no_tools(self):
        config = {**self._config(), "tool_config": json.dumps({"skills": []})}
        self.assertFalse({"list_skills", "load_skill"} & _names(ToolFactory().create_tools(config)))


class TestRunScript(unittest.TestCase):
    """run_script: the skill's files around the script, its arguments, none of the
    server's environment, and the code executor's caps."""

    def _skill(self, scripts: Dict[str, str]) -> Any:
        row = SimpleNamespace(name="tools", description="Tools.", skill_md=SKILL_MD.format(name="tools"),
                              files=json.dumps({"references/forms.md": "FORMS TEXT",
                                                **{f"scripts/{k}": v for k, v in scripts.items()}}))
        return skill_tools._adk_skill(row)

    def test_a_script_runs_beside_the_skills_files(self):
        skill = self._skill({"show.py": "import os, sys\nprint(open('references/forms.md').read(), sys.argv[1:], "
                                        "'ZZ_SERVER_SECRET' in os.environ)",
                             "hello.sh": "echo hello $1"})
        with patch.dict(os.environ, {"ZZ_SERVER_SECRET": "x"}):
            result = skill_tools.run_script(skill, "scripts/show.py", ["--name", "a b"], 30)
        self.assertEqual(result["stdout"], "FORMS TEXT ['--name', 'a b'] False\n")
        self.assertEqual(skill_tools.run_script(skill, "hello.sh", ["you"], 30)["stdout"], "hello you\n")

    def test_what_doesnt_run(self):
        skill = self._skill({"slow.py": "import time\ntime.sleep(5)", "data.txt": "x", "fail.py": "raise SystemExit(3)"})
        self.assertTrue(skill_tools.run_script(skill, "scripts/slow.py", [], 1)["timed_out"])
        self.assertIn("error", skill_tools.run_script(skill, "scripts/data.txt", [], 30))
        self.assertIn("error", skill_tools.run_script(skill, "scripts/nope.py", [], 30))
        self.assertIn("error", skill_tools.run_script(skill, "references/forms.md", [], 30))
        self.assertEqual(skill_tools.run_script(skill, "scripts/fail.py", [], 30)["exit_code"], 3)


class TestDashboard(_Workspaces):

    def setUp(self):
        super().setUp()
        from shared.utils.dashboard.dashboard_server import DashboardServer
        self.app = FastAPI()
        self.app.add_middleware(SessionMiddleware, secret_key="test")
        self.server = DashboardServer(self.app, Path(__file__).resolve().parent.parent.parent)
        self.server.db_client = self.db
        self.client = TestClient(self.app)
        as_caller(self.app, "owner@corp.com", True, workspace_id=DEFAULT_WORKSPACE_ID)
        patcher = patch("shared.utils.audit_service.log")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_an_agent_names_only_its_workspaces_skills(self):
        ctx = SimpleNamespace(workspace_id=DEFAULT_WORKSPACE_ID)
        self.server._refuse_unknown_skills(ctx, {"tool_config": json.dumps({"skills": [self.skill]})})
        self.server._refuse_unknown_skills(ctx, {"tool_config": None})
        for config, said in (({"skills": ["no-such-skill"]}, "no skill named no-such-skill"),
                             ({"skills": "x"}, "list of skill names")):
            with self.assertRaises(HTTPException) as raised:
                self.server._refuse_unknown_skills(ctx, {"tool_config": json.dumps(config)})
            self.assertEqual(raised.exception.status_code, 400)
            self.assertIn(said, raised.exception.detail)
        # The other workspace has a skill of that name; this one's agents don't see it
        with self.assertRaises(HTTPException):
            self.server._refuse_unknown_skills(SimpleNamespace(workspace_id=999999),
                                               {"tool_config": json.dumps({"skills": [self.skill]})})

    def _body(self, name: str, text: str = "Edited") -> Dict[str, Any]:
        return {"skill_md": f"---\nname: {name}\ndescription: Fill PDF forms.\n---\n{text}", "files": {}}

    def test_a_skill_agents_use_is_not_renamed_or_deleted(self):
        skill_id = self.skill_ids[0]
        renamed = self.client.put(f"/dashboard/api/skills/{skill_id}", json=self._body("pdf-renamed"))
        self.assertEqual(renamed.status_code, 400)
        self.assertIn(f"agents use it ({self.agent})", renamed.json()["detail"])
        deleted = self.client.delete(f"/dashboard/api/skills/{skill_id}")
        self.assertEqual(deleted.status_code, 409)
        self.assertIn(self.agent, deleted.json()["detail"])
        self.assertEqual(self.client.get(f"/dashboard/api/skills/{skill_id}").json()["skill"]["name"], self.skill)

    def test_the_agents_using_a_skill_are_rebuilt_when_it_changes(self):
        with patch.object(type(self.server), "_reload_agents") as reload:
            edited = self.client.put(f"/dashboard/api/skills/{self.skill_ids[0]}", json=self._body(self.skill))
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(edited.json()["agents"], [self.agent])
        reload.assert_called_once_with([self.agent])

    def test_once_no_agent_uses_it_a_skill_is_deleted(self):
        session = self.db.get_session()
        try:
            session.query(AgentConfig).filter_by(name=self.agent).update({"tool_config": json.dumps({})})
            session.commit()
        finally:
            session.close()
        self.assertEqual(self.client.delete(f"/dashboard/api/skills/{self.skill_ids[0]}").status_code, 200)


if __name__ == "__main__":
    unittest.main()
