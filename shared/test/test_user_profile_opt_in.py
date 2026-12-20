#!/usr/bin/env python3
"""
The user profile tools are an option per agent (#592): an agent has get_user_profile,
remember_about_user and forget_about_user only when its tool_config turns user_profile
on, and only such an agent, or a sub-agent of a root with them, is given the profile.
The facts themselves: test_profile_facts.py.
"""

import asyncio
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from shared.utils.tools.tool_factory import ToolFactory
from shared.utils.tools.user_profile_tools import (keep_agents_profile_choice, remember_about_user,
                                                   snapshot_with_profile_tools)

PROFILE_TOOLS = {"get_user_profile", "remember_about_user", "forget_about_user", "update_user_profile"}


def _names(tool_config: object) -> set:
    config = {"name": "profile_agent"}
    if tool_config is not None:
        config["tool_config"] = json.dumps(tool_config)
    return {getattr(t, "__name__", getattr(t, "name", None)) for t in ToolFactory().create_tools(config)}


class TestUserProfileOptIn(unittest.TestCase):

    def test_off_without_the_option(self) -> None:
        for tool_config in (None, {}, {"memory_blocks": True}):
            with self.subTest(tool_config=tool_config):
                self.assertFalse(_names(tool_config) & PROFILE_TOOLS)

    def test_on_with_true(self) -> None:
        self.assertLessEqual(PROFILE_TOOLS, _names({"user_profile": True}))

    def test_on_with_an_object(self) -> None:
        self.assertLessEqual(PROFILE_TOOLS, _names({"user_profile": {"enabled": True}}))
        self.assertLessEqual(PROFILE_TOOLS, _names({"user_profile": {}}))

    def test_off_when_disabled(self) -> None:
        for value in (False, {"enabled": False}, "yes"):
            with self.subTest(value=value):
                self.assertFalse(_names({"user_profile": value}) & PROFILE_TOOLS)

    def test_description_asks_for_stated_facts_only(self) -> None:
        doc = remember_about_user.__doc__ or ""
        self.assertNotIn("AUTOMATICALLY", doc)
        self.assertIn("Do not infer", doc)


class TestTemplatesThatUseTheProfile(unittest.TestCase):
    """Templates whose instructions call the profile tools turn them on."""

    def test_templates_turn_it_on_where_their_instructions_use_it(self) -> None:
        folder = os.path.join(os.path.dirname(__file__), "..", "..", "templates", "agent_templates")
        for file_name in sorted(os.listdir(folder)):
            if not file_name.endswith(".json"):
                continue
            with open(os.path.join(folder, file_name), encoding="utf-8") as f:
                template = json.load(f)
            blocks = " ".join(b.get("value", "") for b in template.get("memory_blocks", []))
            for agent in template.get("agents", []):
                instruction = agent.get("instruction") or ""
                uses = "remember_about_user" in instruction or (
                    "remember_about_user" in blocks and "system_instruction_shared_" in instruction)
                if not uses:
                    continue
                with self.subTest(template=file_name, agent=agent["name"]):
                    config = json.loads(agent.get("tool_config") or "{}")
                    self.assertIs(config.get("user_profile"), True)


class TestTemplateSync(unittest.TestCase):
    """V071 gave the agents of every template "user_profile": true; a sync keeps it."""

    def test_the_agents_value_is_kept_when_the_template_names_none(self) -> None:
        agent = '{"user_profile": true, "memory_blocks": true}'
        self.assertEqual(json.loads(keep_agents_profile_choice('{"memory_blocks": true}', agent)),
                         {"memory_blocks": True, "user_profile": True})
        self.assertEqual(keep_agents_profile_choice({"memory_blocks": True}, agent),
                         {"memory_blocks": True, "user_profile": True})

    def test_the_templates_value_wins_when_it_names_one(self) -> None:
        self.assertEqual(keep_agents_profile_choice('{"user_profile": false}', '{"user_profile": true}'),
                         '{"user_profile": false}')

    def test_nothing_is_added_for_an_agent_without_it_or_a_template_without_tools(self) -> None:
        self.assertEqual(keep_agents_profile_choice('{"a": 1}', '{"a": 1}'), '{"a": 1}')
        self.assertIsNone(keep_agents_profile_choice(None, '{"user_profile": true}'))


class TestRollback(unittest.TestCase):
    """A version saved before V071 is restored with the tools the agent had then."""

    def setUp(self) -> None:
        from sqlalchemy import create_engine, text
        from sqlalchemy.orm import Session
        self.engine = create_engine("sqlite://")
        with self.engine.begin() as db:
            db.execute(text("CREATE TABLE schema_migrations (version VARCHAR(20), applied_at DATETIME)"))
            db.execute(text("INSERT INTO schema_migrations VALUES ('071', '2026-12-20 08:00:00')"))
        self.session = Session(self.engine)
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.session.close)

    def _restored(self, tool_config, saved_at):
        return snapshot_with_profile_tools(self.session, {"name": "a", "tool_config": tool_config}, saved_at)

    def test_a_version_from_before_gets_the_tools(self) -> None:
        from datetime import datetime, timezone
        before = datetime(2026, 12, 1, tzinfo=timezone.utc)
        self.assertEqual(json.loads(self._restored('{"memory_blocks": true}', before)["tool_config"]),
                         {"memory_blocks": True, "user_profile": True})
        self.assertEqual(json.loads(self._restored(None, before)["tool_config"]), {"user_profile": True})

    def test_a_version_from_after_is_restored_as_saved(self) -> None:
        from datetime import datetime
        after = datetime(2026, 12, 21)
        self.assertEqual(self._restored('{"memory_blocks": true}', after)["tool_config"], '{"memory_blocks": true}')

    def test_an_own_choice_is_kept(self) -> None:
        from datetime import datetime
        self.assertEqual(self._restored('{"user_profile": false}', datetime(2026, 1, 1))["tool_config"],
                         '{"user_profile": false}')


class TestWhoIsGivenTheProfile(unittest.TestCase):
    """#587, 0.1: only an agent with the tools, or whose root agent has them, is given it."""

    def _adk(self, agent_tools, root_tools=None):
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch
        from shared.callbacks import user_profile_callback
        from shared.utils import person_memory
        root = SimpleNamespace(name="root", tools=root_tools or [])
        agent = SimpleNamespace(name="agent", tools=agent_tools, root_agent=root)
        context = MagicMock()
        context._invocation_context.agent = agent
        context._invocation_context.user_id = "ana"
        context.invocation_id = f"inv-{id(agent)}"
        request = MagicMock()
        with patch.object(person_memory, "profile_block_of_run", return_value="PROFILE"):
            asyncio.run(user_profile_callback.user_profile_context_callback(context, request))
        return request.append_instructions.call_args[0][0] if request.append_instructions.called else None

    def test_adk_agent_without_the_tools_is_not_given_it(self) -> None:
        self.assertIsNone(self._adk([]))

    def test_adk_agent_with_the_tools_is_given_it(self) -> None:
        self.assertEqual(self._adk([remember_about_user]), ["PROFILE"])

    def test_adk_sub_agent_of_a_root_with_the_tools_is_given_it(self) -> None:
        self.assertEqual(self._adk([], root_tools=[remember_about_user]), ["PROFILE"])

    def _langgraph(self, with_profile: bool) -> str:
        from langchain_core.messages import HumanMessage
        from shared.utils.langgraph.agent_builder import _make_prompt
        from shared.utils.langgraph.tool_adapter import RunContext, reset_run_context, set_run_context
        run_context = RunContext(app_name="root", user_id="ana", session_id="s1", agent_name="root")
        run_context.profile = "PROFILE"
        token = set_run_context(run_context)
        try:
            return _make_prompt("You help.", with_profile=with_profile).invoke(
                {"messages": [HumanMessage(content="hi")]})[0].content
        finally:
            reset_run_context(token)

    def test_langgraph_prompt(self) -> None:
        self.assertEqual(self._langgraph(False), "You help.")
        self.assertEqual(self._langgraph(True), "You help.\n\nPROFILE")


if __name__ == "__main__":
    unittest.main()
