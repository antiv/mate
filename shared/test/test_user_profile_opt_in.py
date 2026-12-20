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
from shared.utils.tools.user_profile_tools import update_user_profile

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


if __name__ == "__main__":
    unittest.main()
