"""Where an agent's code runs (documents/design/code-sandbox.md): the code executor and the
skills' scripts go to the sandbox unless the agent's settings say the server."""

import json
import unittest
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import patch

from shared.utils import sandbox
from shared.utils.tools import skill_tools
from shared.utils.tools.code_executor_tools import create_code_executor_tools_from_config
from shared.utils.tools.tool_factory import ToolFactory

ANSWER = {"status": "success", "stdout": "ran", "stderr": "", "exit_code": 0, "timed_out": False}


class TestRunIn(unittest.TestCase):

    def test_where(self) -> None:
        cases: List[Tuple[Any, Optional[str]]] = [
            (None, None), ("", None), ("{broken", None), ("[]", None), ({}, None),
            ({"code_executor": None}, None), ({"code_executor": False}, None),
            ({"code_executor": True}, "sandbox"), ('{"code_executor": {}}', "sandbox"),
            ({"code_executor": {"run_in": "sandbox"}}, "sandbox"),
            ({"code_executor": {"run_in": "Server"}}, "sandbox"),
            ('{"code_executor": {"timeout": 5, "run_in": "server"}}', "server"),
        ]
        for tool_config, where in cases:
            with self.subTest(tool_config):
                self.assertEqual(sandbox.run_in(tool_config), where)


class TestTools(unittest.TestCase):

    def setUp(self) -> None:
        patcher = patch.object(sandbox, "run", return_value=ANSWER)
        self.run_ = patcher.start()
        self.addCleanup(patcher.stop)

    def _tools(self, setting: Any) -> Dict[str, Any]:
        tools = create_code_executor_tools_from_config({"tool_config": json.dumps({"code_executor": setting})})
        return {tool.__name__: tool for tool in tools}

    def test_in_the_sandbox(self) -> None:
        tools = self._tools({"timeout": 60})
        self.assertEqual(tools["execute_python_code"]("  print(1)"), ANSWER)
        self.run_.assert_called_with({"script.py": b"print(1)"}, ["python", "script.py"], 60)
        self.assertEqual(tools["execute_shell_command"]("ls | wc", timeout_seconds=500), ANSWER)
        self.run_.assert_called_with({}, ["bash", "-c", "ls | wc"], 120)
        self.assertEqual(tools["execute_python_code"](" ")["status"], "error")
        self.assertEqual(self.run_.call_count, 2)
        for tool in tools.values():
            self.assertIn("no network", tool.__doc__)

    def test_on_the_server(self) -> None:
        tools = self._tools({"run_in": "server"})
        self.assertEqual(tools["execute_shell_command"]("echo here")["stdout"], "here\n")
        self.run_.assert_not_called()
        self.assertNotIn("no network", tools["execute_shell_command"].__doc__)

    def test_a_skill_s_script(self) -> None:
        row = SimpleNamespace(name="tools", description="Tools.", skill_md="---\nname: tools\ndescription: T.\n---\nX",
                              files=json.dumps({"references/a.md": "ć", "scripts/x.py": "1", "scripts/y.sh": "2"}))
        skill = skill_tools._adk_skill(row)
        self.assertEqual(skill_tools.run_script(skill, "scripts/x.py", ["--n", 1], 9, where="sandbox"), ANSWER)
        files = {"references/a.md": "ć".encode(), "scripts/x.py": b"1", "scripts/y.sh": b"2"}
        self.run_.assert_called_with(files, ["python", "scripts/x.py", "--n", "1"], 9)
        skill_tools.run_script(skill, "y.sh", [], 9, where="sandbox")
        self.run_.assert_called_with(files, ["bash", "scripts/y.sh"], 9)


class TestWhoGetsThem(unittest.TestCase):

    def _names(self, setting: Any, installed: bool) -> List[str]:
        with patch.object(sandbox, "installed", return_value=installed), \
                patch("shared.utils.tools.tool_factory.may_use", return_value=True), \
                patch.object(ToolFactory, "_agent_has_widget_key", return_value=False), \
                patch.object(ToolFactory, "_agent_in_client_app", return_value=False):
            tools = ToolFactory().create_tools(
                {"name": "coder", "tool_config": json.dumps({"code_executor": setting})})
        return [tool.__name__ for tool in tools]

    def test_the_sandbox_only_where_there_is_one(self) -> None:
        both = ["execute_python_code", "execute_shell_command"]
        self.assertEqual(self._names(True, installed=True), both)
        with self.assertLogs("shared.utils.tools.tool_factory", "ERROR") as logs:
            self.assertEqual(self._names(True, installed=False), [])
        self.assertIn("installation has none", logs.output[0])
        with self.assertLogs("shared.utils.tools.tool_factory", "WARNING") as logs:
            self.assertEqual(self._names({"run_in": "server"}, installed=False), both)
        self.assertIn("runs code on the server", logs.output[0])

    def test_turned_off_is_off(self) -> None:
        self.assertEqual(self._names(False, installed=True), [])


if __name__ == "__main__":
    unittest.main()
