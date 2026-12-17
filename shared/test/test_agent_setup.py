#!/usr/bin/env python3
"""
What GET /api/client/context reads of an agent: its tools measured on the agent server
(shared/utils/agent_setup.py), and the compaction and cache an agent's App gets
(shared/utils/utils.py).
"""

import asyncio
import os
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from typing import Any, List, Optional
from unittest.mock import patch

from google.adk.agents import LlmAgent
from google.adk.skills.models import Frontmatter, Skill
from google.adk.tools.base_toolset import BaseToolset
from google.adk.tools.function_tool import FunctionTool
from google.adk.tools.skill_toolset import SkillToolset

from shared.utils import agent_setup
from shared.utils.agent_setup import estimate_tokens, measure, setup_of


def lookup_order(order_id: str) -> dict:
    """Finds an order by its id."""
    return {"id": order_id}


def cancel_order(order_id: str, reason: str) -> dict:
    """Cancels an order, giving the customer the reason."""
    return {"id": order_id}


class _FakeMcp(BaseToolset):
    """An MCP server's tools, as McpToolset lists them."""

    def __init__(self, tools: List[Any], fail: bool = False):
        super().__init__()
        self._tools, self._fail = tools, fail

    async def get_tools(self, readonly_context: Optional[Any] = None) -> List[Any]:
        if self._fail:
            raise ConnectionError("MCP server down")
        return self._tools


def _measure(*tools: Any) -> dict:
    agent = LlmAgent(name="bot", model="gemini-2.5-flash", instruction="Help.", tools=list(tools))
    with patch("google.adk.tools.mcp_tool.mcp_toolset.McpToolset", _FakeMcp):
        return asyncio.run(measure(agent))


class TestMeasure(unittest.TestCase):

    def test_estimate(self):
        self.assertEqual((estimate_tokens(""), estimate_tokens("abcd"), estimate_tokens("abcde")), (0, 1, 2))

    def test_function_tools(self):
        one = _measure(lookup_order)
        self.assertGreater(one["server_tool_catalog_tokens"], 0)
        self.assertEqual((one["server_mcp_tokens"], one["skills_tokens"]), (0, 0))
        both = _measure(lookup_order, FunctionTool(func=cancel_order))
        self.assertGreater(both["server_tool_catalog_tokens"], one["server_tool_catalog_tokens"])

    def test_mcp_tools_count_apart(self):
        found = _measure(lookup_order, _FakeMcp([FunctionTool(func=cancel_order)]))
        self.assertEqual(found["server_mcp_tokens"], _measure(cancel_order)["server_tool_catalog_tokens"])
        self.assertEqual(found["server_tool_catalog_tokens"], _measure(lookup_order)["server_tool_catalog_tokens"])

    def test_an_mcp_server_that_fails_is_not_known(self):
        found = _measure(lookup_order, _FakeMcp([], fail=True))
        self.assertIsNone(found["server_mcp_tokens"])
        self.assertGreater(found["server_tool_catalog_tokens"], 0)
        # One that answers doesn't make the other known
        self.assertIsNone(_measure(_FakeMcp([FunctionTool(func=cancel_order)]),
                                   _FakeMcp([], fail=True))["server_mcp_tokens"])

    def test_mcp_servers_that_never_answer_are_waited_for_at_once(self):
        class Hanging(_FakeMcp):
            async def get_tools(self, readonly_context=None):
                await asyncio.sleep(10)

        with patch.object(agent_setup, "TOOLSET_TIMEOUT_SECONDS", 0.3):
            started = time.monotonic()
            found = _measure(Hanging([]), Hanging([]), Hanging([]), lookup_order)
            took = time.monotonic() - started
        self.assertIsNone(found["server_mcp_tokens"])
        self.assertGreater(found["server_tool_catalog_tokens"], 0)
        # Not one timeout after another
        self.assertLess(took, 0.8)

    def test_skills_count_their_tools_and_their_guidance(self):
        skill = Skill(frontmatter=Frontmatter(name="pdf-tools", description="Reads PDFs."),
                      instructions="Use pdftotext.")
        found = _measure(SkillToolset(skills=[skill]))["skills_tokens"]
        with patch.object(agent_setup, "_skill_instruction_tokens", return_value=0):
            declarations = _measure(SkillToolset(skills=[skill]))["skills_tokens"]
        self.assertGreater(declarations, 0)
        # The guidance the toolset adds to the system instruction
        self.assertGreater(found, declarations + 100)


class _Loader:
    """ADK's AgentLoader, as setup_of uses it."""

    def __init__(self, loaded: Any):
        self.loaded = loaded

    def list_agents(self) -> List[str]:
        return ["bot"]

    def load_agent(self, name: str) -> Any:
        return self.loaded


class TestSetupOf(unittest.TestCase):

    def setUp(self):
        patcher = patch.object(agent_setup, "_measured", {})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _setup(self, loader: _Loader, name: str = "bot") -> dict:
        with patch("google.adk.tools.mcp_tool.mcp_toolset.McpToolset", _FakeMcp):
            return asyncio.run(setup_of(loader, name))

    def test_an_agent_it_does_not_have(self):
        with self.assertRaises(LookupError):
            self._setup(_Loader(None), "nope")

    def test_the_root_agent_of_an_app(self):
        from google.adk.apps.app import App
        agent = LlmAgent(name="bot", model="gemini-2.5-flash", tools=[lookup_order])
        found = self._setup(_Loader(App(name="bot", root_agent=agent)))
        self.assertEqual(found, _measure(lookup_order))

    def test_kept_until_the_agent_is_built_anew(self):
        mcp = _FakeMcp([FunctionTool(func=cancel_order)])
        listed = []
        real = mcp.get_tools

        async def get_tools(readonly_context=None):
            listed.append(1)
            return await real(readonly_context)

        mcp.get_tools = get_tools
        loader = _Loader(LlmAgent(name="bot", model="gemini-2.5-flash", tools=[mcp]))
        first = self._setup(loader)
        self.assertEqual(self._setup(loader), first)
        self.assertEqual(len(listed), 1)
        # A reload builds another agent
        loader.loaded = LlmAgent(name="bot", model="gemini-2.5-flash", tools=[lookup_order])
        self.assertEqual(self._setup(loader)["server_mcp_tokens"], 0)

    def test_a_measure_with_a_failure_is_not_kept(self):
        mcp = _FakeMcp([], fail=True)
        loader = _Loader(LlmAgent(name="bot", model="gemini-2.5-flash", tools=[mcp]))
        self.assertIsNone(self._setup(loader)["server_mcp_tokens"])
        mcp._fail = False
        self.assertEqual(self._setup(loader)["server_mcp_tokens"], 0)


class TestLangGraph(unittest.TestCase):
    """The same measure on the LangGraph runtime: AgentBuilder.setup_of and its route."""

    def _servers(self, answers: dict) -> dict:
        from shared.utils.langgraph import mcp_client

        async def server_tools(connection):
            answer = answers[connection["name"]]
            if answer == "hang":
                await asyncio.sleep(10)
            if isinstance(answer, Exception):
                raise answer
            return answer

        with patch.object(mcp_client, "_connections", return_value={n: {"name": n} for n in answers}), \
                patch.object(mcp_client, "_server_tools", side_effect=server_tools):
            return asyncio.run(mcp_client.tools_by_server("{}", "bot", 1, 0.3))

    def test_each_mcp_server_is_listed_at_once(self):
        tool = StructuredToolOf(cancel_order)
        started = time.monotonic()
        found = self._servers({"up": [tool], "down": ConnectionError("refused"), "slow": "hang", "slower": "hang"})
        self.assertLess(time.monotonic() - started, 0.8)
        self.assertEqual(found, {"up": [tool], "down": None, "slow": None, "slower": None})

    def _setup(self, builder, own, skills, servers, approvals=None, local_tools=None):
        from shared.utils.langgraph import agent_builder as module
        approvals = approvals or SimpleNamespace(tools=[], rules={})
        local_tools = local_tools or (lambda self, config: (own, skills, "{}", approvals))
        with patch.object(module, "_load_agent_config", return_value={"name": "bot", "project_id": 1}), \
                patch.object(module.AgentBuilder, "_local_tools", local_tools), \
                patch("shared.utils.langgraph.mcp_client.tools_by_server", return_value=servers):
            return asyncio.run(builder.setup_of("bot"))

    def test_the_tools_as_the_approval_wrapping_leaves_them(self):
        from shared.utils.agent_setup import langchain_tokens
        from shared.utils.langgraph.agent_builder import AgentBuilder
        # A tool that asks keeps its declaration
        asks = SimpleNamespace(tools=["lookup_order"], rules={})
        self.assertEqual(self._setup(AgentBuilder(), [lookup_order], [], {}, asks)["server_tool_catalog_tokens"],
                         langchain_tokens([lookup_order]))

        # One the wrapping leaves out isn't counted
        def leaves_out_cancel(tools, names, agent_name="unknown", rules=None):
            return [t for t in tools if getattr(t, "__name__", None) != "cancel_order"]

        with patch("shared.utils.langgraph.hitl.apply_confirmation_wrapping", side_effect=leaves_out_cancel):
            found = self._setup(AgentBuilder(), [lookup_order, cancel_order], [], {})
        self.assertEqual(found["server_tool_catalog_tokens"], langchain_tokens([lookup_order]))

    def test_the_tools_are_built_on_the_event_loop(self):
        from shared.utils.langgraph.agent_builder import AgentBuilder
        threads = []

        def local_tools(self, config):
            threads.append(threading.current_thread())
            return [lookup_order], [], "{}", SimpleNamespace(tools=[], rules={})

        self._setup(AgentBuilder(), None, None, {}, local_tools=local_tools)
        self.assertEqual(threads, [threading.main_thread()])

    def test_no_mcp_servers(self):
        from shared.utils.langgraph import mcp_client
        for config in ('{"mcpServers": null}', '{"mcpServers": []}', '{"mcpServers": {}}', "{}", None):
            self.assertEqual(mcp_client._connections(config, "bot", 1), {}, config)
            self.assertEqual(asyncio.run(mcp_client.create_mcp_tools(config, "bot", 1)), [], config)

    def test_a_stdio_server_that_never_answers_is_stopped(self):
        from shared.utils.langgraph import mcp_client
        with tempfile.TemporaryDirectory() as folder:
            pid_file = os.path.join(folder, "pid")
            script = os.path.join(folder, "server.py")
            with open(script, "w") as f:
                # Starts, never answers initialize
                f.write(f"import os, time\nopen({pid_file!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)\n")
            connection = {"transport": "stdio", "command": sys.executable, "args": [script], "env": dict(os.environ)}
            with patch.object(mcp_client, "_connections", return_value={"slow": connection}):
                found = asyncio.run(mcp_client.tools_by_server("{}", "bot", 1, 1.0))
            self.assertEqual(found, {"slow": None})
            with open(pid_file) as f:
                pid = int(f.read())
        # Listing it timed out, and the SDK stopped the process on the way out
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and _alive(pid):
            time.sleep(0.05)
        self.assertFalse(_alive(pid))

    def test_the_agent_s_tools_by_kind(self):
        from shared.utils.agent_setup import langchain_tokens
        from shared.utils.langgraph.agent_builder import AgentBuilder
        found = self._setup(AgentBuilder(), [lookup_order], [cancel_order],
                            {"crm": [StructuredToolOf(cancel_order)]})
        self.assertEqual(found, {"server_tool_catalog_tokens": langchain_tokens([lookup_order]),
                                 "skills_tokens": langchain_tokens([cancel_order]),
                                 "server_mcp_tokens": langchain_tokens([StructuredToolOf(cancel_order)])})
        self.assertGreater(found["server_tool_catalog_tokens"], 0)

    def test_an_mcp_server_that_failed_is_not_known_nor_kept(self):
        from shared.utils.langgraph.agent_builder import AgentBuilder
        builder = AgentBuilder()
        self.assertIsNone(self._setup(builder, [lookup_order], [], {"crm": None, "erp": []})["server_mcp_tokens"])
        self.assertEqual(self._setup(builder, [lookup_order], [], {"crm": []})["server_mcp_tokens"], 0)

    def test_kept_until_the_agent_is_reloaded(self):
        from shared.utils.langgraph.agent_builder import AgentBuilder
        builder = AgentBuilder()
        first = self._setup(builder, [lookup_order], [], {})
        self.assertEqual(self._setup(builder, [lookup_order, cancel_order], [], {}), first)
        builder.invalidate("bot")
        self.assertGreater(self._setup(builder, [lookup_order, cancel_order], [], {})["server_tool_catalog_tokens"],
                           first["server_tool_catalog_tokens"])

    def test_an_agent_it_does_not_have(self):
        from shared.utils.langgraph import agent_builder as module
        with patch.object(module, "_load_agent_config", return_value=None):
            with self.assertRaises(module.AgentNotFoundError):
                asyncio.run(module.AgentBuilder().setup_of("nope"))

    def test_the_route(self):
        from fastapi.testclient import TestClient
        from shared.utils.langgraph import agent_builder as module
        from shared.utils.langgraph.api import create_app
        measure = {"server_tool_catalog_tokens": 1, "server_mcp_tokens": 2, "skills_tokens": 3}
        builder = module.AgentBuilder()

        async def setup_of(app_name):
            if app_name != "bot":
                raise module.AgentNotFoundError(app_name)
            return measure

        with patch.object(module, "get_agent_builder", return_value=builder), \
                patch.object(builder, "setup_of", side_effect=setup_of):
            client = TestClient(create_app())
            self.assertEqual(client.get("/api/agent-setup/bot").json(), measure)
            self.assertEqual(client.get("/api/agent-setup/nope").status_code, 404)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A child that exited but wasn't reaped yet still answers signal 0
    try:
        return os.waitpid(pid, os.WNOHANG) == (0, 0)
    except ChildProcessError:
        return True


def StructuredToolOf(func: Any) -> Any:
    """A LangChain tool, as an MCP server's tools are on LangGraph."""
    from langchain_core.tools import StructuredTool
    return StructuredTool.from_function(func)


class TestAppSettings(unittest.TestCase):

    def test_compaction_is_off_by_default(self):
        from shared.utils.utils import compaction_settings
        with patch.dict(os.environ, clear=False):
            for name in ("CONTEXT_COMPACTION_ENABLED", "CONTEXT_COMPACTION_INTERVAL",
                         "CONTEXT_COMPACTION_OVERLAP_SIZE", "CONTEXT_COMPACTION_SUMMARIZER_MODEL"):
                os.environ.pop(name, None)
            self.assertEqual(compaction_settings(), {"enabled": False, "interval": None, "overlap_size": None,
                                                     "summarizer_model": None})

    def test_compaction_off_reads_nothing_else(self):
        # A value left in .env that isn't a number doesn't stop the App being built
        from shared.utils.utils import compaction_settings, create_app_with_context_caching
        env = {"CONTEXT_COMPACTION_ENABLED": "false", "CONTEXT_COMPACTION_INTERVAL": "",
               "CONTEXT_COMPACTION_OVERLAP_SIZE": "x"}
        with patch.dict(os.environ, env):
            self.assertFalse(compaction_settings()["enabled"])
            app = create_app_with_context_caching(LlmAgent(name="bot", model="gemini-2.5-flash"), app_name="bot")
        self.assertIsNone(app.events_compaction_config)

    def test_the_app_gets_what_the_settings_say(self):
        from shared.utils.utils import compaction_settings, context_cache_settings, create_app_with_context_caching
        env = {"CONTEXT_COMPACTION_ENABLED": "true", "CONTEXT_COMPACTION_INTERVAL": "5",
               "CONTEXT_COMPACTION_OVERLAP_SIZE": "2", "CONTEXT_CACHE_MIN_TOKENS": "4096",
               "CONTEXT_CACHE_TTL_SECONDS": "900", "CONTEXT_CACHE_INTERVALS": "7"}
        with patch.dict(os.environ, env):
            os.environ.pop("CONTEXT_COMPACTION_SUMMARIZER_MODEL", None)
            app = create_app_with_context_caching(LlmAgent(name="bot", model="gemini-2.5-flash"), app_name="bot")
            compaction, cache = compaction_settings(), context_cache_settings()
        self.assertEqual((app.events_compaction_config.compaction_interval,
                          app.events_compaction_config.overlap_size),
                         (compaction["interval"], compaction["overlap_size"]))
        self.assertEqual(cache, {"min_tokens": 4096, "ttl_seconds": 900, "cache_intervals": 7})
        self.assertEqual((app.context_cache_config.min_tokens, app.context_cache_config.ttl_seconds,
                          app.context_cache_config.cache_intervals), (4096, 900, 7))


if __name__ == "__main__":
    unittest.main()
