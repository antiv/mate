#!/usr/bin/env python3
"""
The user profile tools are an option per agent (#592): an agent has get_user_profile
and update_user_profile only when its tool_config turns user_profile on.
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from shared.utils.tools.tool_factory import ToolFactory
from shared.utils.tools.user_profile_tools import (keep_agents_profile_choice, snapshot_with_profile_tools,
                                                   update_user_profile)

PROFILE_TOOLS = {"get_user_profile", "update_user_profile"}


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
        doc = update_user_profile.__doc__ or ""
        self.assertNotIn("AUTOMATICALLY", doc)
        self.assertIn("Do not infer", doc)


class TestTemplatesThatUseTheProfile(unittest.TestCase):
    """Templates whose instructions call update_user_profile turn the tools on."""

    def test_templates_turn_it_on_where_their_instructions_use_it(self) -> None:
        folder = os.path.join(os.path.dirname(__file__), "..", "..", "templates", "agent_templates")
        for file_name in sorted(os.listdir(folder)):
            if not file_name.endswith(".json"):
                continue
            with open(os.path.join(folder, file_name), encoding="utf-8") as f:
                template = json.load(f)
            blocks = " ".join(b.get("value", "") for b in template.get("memory_blocks", []))
            for agent in template.get("agents", []):
                uses = "update_user_profile" in (agent.get("instruction") or "") or (
                    "update_user_profile" in blocks and "system_instruction_shared_" in (agent.get("instruction") or ""))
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
        root = SimpleNamespace(name="root", tools=root_tools or [])
        agent = SimpleNamespace(name="agent", tools=agent_tools, root_agent=root)
        context = MagicMock()
        context._invocation_context.agent = agent
        context._invocation_context.user_id = "ana"
        context.state = {}
        request = MagicMock()
        request.contents = []
        service = MagicMock()
        service.get_user_profile.return_value = "Ana, a chess coach."
        with patch.object(user_profile_callback, "get_user_service", return_value=service):
            user_profile_callback.user_profile_context_callback(context, request)
        return bool(request.contents)

    def test_adk_agent_without_the_tools_is_not_given_it(self) -> None:
        self.assertFalse(self._adk([]))

    def test_adk_agent_with_the_tools_is_given_it(self) -> None:
        self.assertTrue(self._adk([update_user_profile]))

    def test_adk_sub_agent_of_a_root_with_the_tools_is_given_it(self) -> None:
        self.assertTrue(self._adk([], root_tools=[update_user_profile]))

    def _langgraph(self, with_profile: bool) -> str:
        from unittest.mock import patch
        from langchain_core.messages import HumanMessage
        from shared.utils.langgraph.agent_builder import _make_prompt
        with patch("shared.utils.langgraph.hooks.get_user_profile_block", return_value="PROFILE"):
            prompt = _make_prompt("You help.", with_profile=with_profile)
            return prompt.invoke({"messages": [HumanMessage(content="hi")]},
                                 config={"configurable": {"user_id": "ana"}})[0].content

    def test_langgraph_prompt(self) -> None:
        self.assertEqual(self._langgraph(False), "You help.")
        self.assertEqual(self._langgraph(True), "You help.\n\nPROFILE")


class TestWhatIsSaved(unittest.TestCase):
    """#587, 0.2: a profile is checked as a fact long-term memory keeps."""

    def _save(self, text, guardrail_config=None, guarded=None):
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch
        from shared.utils.tools import user_profile_tools
        service = MagicMock()
        service.update_user_profile.return_value = True
        agent = SimpleNamespace(name="coach", guardrail_config=guardrail_config, project_id=1)
        context = SimpleNamespace(user_id="ana", agent_name="coach", session_id="s1")
        with patch.object(user_profile_tools, "get_user_service", return_value=service), \
                patch.object(user_profile_tools, "_agent_config", return_value=agent), \
                patch("shared.utils.memory_extraction.guarded_text", side_effect=guarded or (lambda a, t, s: t)):
            answer = update_user_profile(text, context)
        saved = service.update_user_profile.call_args[0][1] if service.update_user_profile.called else None
        return answer, saved

    def test_a_plain_profile_is_saved(self) -> None:
        answer, saved = self._save("Ana. Plays the Sicilian.")
        self.assertEqual(saved, "Ana. Plays the Sicilian.")

    def test_a_secret_is_refused(self) -> None:
        for text in ("Ana. Password: hunter2", "Card 4111 1111 1111 1111", "key sk-abcdefghijklmnopqrstu"):
            with self.subTest(text=text):
                answer, saved = self._save(text)
                self.assertIsNone(saved)
                self.assertTrue(answer.startswith("Not saved"), answer)

    def test_the_guardrails_can_block_or_redact(self) -> None:
        answer, saved = self._save("Ana, ana@example.com", guardrail_config="{}",
                                   guarded=lambda a, t, s: None)
        self.assertIsNone(saved)
        self.assertIn("guardrails", answer)
        answer, saved = self._save("Ana, ana@example.com", guardrail_config="{}",
                                   guarded=lambda a, t, s: "Ana, [EMAIL]")
        self.assertEqual(saved, "Ana, [EMAIL]")

    def test_guardrails_that_dont_load_refuse_the_save(self) -> None:
        def broken(a, t, s):
            raise ValueError("bad config")
        answer, saved = self._save("Ana", guardrail_config="{", guarded=broken)
        self.assertIsNone(saved)


if __name__ == "__main__":
    unittest.main()
