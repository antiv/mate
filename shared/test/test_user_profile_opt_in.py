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


if __name__ == "__main__":
    unittest.main()
