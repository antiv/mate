"""Where an agent's code runs (documents/design/code-sandbox.md): the code executor and the
skills' scripts go to the sandbox unless the agent's settings say the server."""

import asyncio
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import patch

from google.genai import types

from shared.utils import sandbox
from shared.utils.langgraph.artifact_adapter import ArtifactAdapter
from shared.utils.langgraph.tool_adapter import MateToolContext, RunContext
from shared.utils.tools import skill_tools
from shared.utils.tools.code_executor_tools import create_code_executor_tools_from_config
from shared.utils.tools.tool_factory import ToolFactory

ANSWER = {"status": "success", "stdout": "ran", "stderr": "", "exit_code": 0, "timed_out": False}


class Conversation:
    """A tool's context on LangGraph, with ADK's artifact service in memory."""

    def __init__(self) -> None:
        from google.adk.artifacts.in_memory_artifact_service import InMemoryArtifactService
        self.run_context = RunContext("coder", "ana", "s1", "coder",
                                      artifact_adapter=ArtifactAdapter(InMemoryArtifactService()))
        self.tool_context = MateToolContext(self.run_context)

    def add(self, name: str, content: bytes) -> None:
        asyncio.run(self.tool_context.save_artifact(name, types.Part.from_bytes(data=content, mime_type="text/csv")))

    def blob(self, name: str) -> Any:
        return asyncio.run(self.tool_context.load_artifact(name)).inline_data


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
        patcher = patch.object(sandbox, "run", side_effect=lambda *_: dict(ANSWER))
        self.run_ = patcher.start()
        self.addCleanup(patcher.stop)

    def _tools(self, setting: Any) -> Dict[str, Any]:
        tools = create_code_executor_tools_from_config({"tool_config": json.dumps({"code_executor": setting})})
        return {tool.__name__: tool for tool in tools}

    def test_in_the_sandbox(self) -> None:
        tools = self._tools({"timeout": 60})
        self.assertEqual(asyncio.run(tools["execute_python_code"]("  print(1)")), ANSWER)
        self.run_.assert_called_with({"script.py": b"print(1)"}, ["python", "script.py"], 60)
        self.assertEqual(asyncio.run(tools["execute_shell_command"]("ls | wc", timeout_seconds=500)), ANSWER)
        self.run_.assert_called_with({}, ["bash", "-c", "ls | wc"], 120)
        self.assertEqual(asyncio.run(tools["execute_python_code"](" "))["status"], "error")
        self.assertEqual(self.run_.call_count, 2)
        for tool in tools.values():
            self.assertIn("no network", tool.__doc__)

    def test_a_run_leaves_the_loop_s_threads_free(self) -> None:
        ended = threading.Event()
        self.addCleanup(ended.set)
        self.run_.side_effect = lambda *_: ended.wait(20) and dict(ANSWER)

        async def talk() -> str:
            asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(1))
            run = asyncio.create_task(self._tools({})["execute_python_code"]("1"))
            while not self.run_.called:
                await asyncio.sleep(0.01)
            answer = await asyncio.wait_for(asyncio.to_thread(lambda: "another conversation"), 5)
            ended.set()
            self.assertEqual(await run, ANSWER)
            return answer

        self.assertEqual(asyncio.run(talk()), "another conversation")

    def test_on_the_server(self) -> None:
        tools = self._tools({"run_in": "server"})
        self.assertEqual(tools["execute_shell_command"]("echo here")["stdout"], "here\n")
        self.run_.assert_not_called()
        self.assertNotIn("no network", tools["execute_shell_command"].__doc__)

    def test_a_skill_s_script(self) -> None:
        row = SimpleNamespace(name="tools", description="Tools.", skill_md="---\nname: tools\ndescription: T.\n---\nX",
                              files=json.dumps({"references/a.md": "ć", "scripts/x.py": "1", "scripts/y.sh": "2"}))
        skill = skill_tools._adk_skill(row)

        def run(file_path: str, argv: List[Any]) -> Dict[str, Any]:
            return asyncio.run(skill_tools.run_script_in_sandbox(skill, file_path, argv, 9, "coder", None))

        self.assertEqual(run("scripts/x.py", ["--n", 1]), ANSWER)
        files = {"references/a.md": "ć".encode(), "scripts/x.py": b"1", "scripts/y.sh": b"2"}
        self.run_.assert_called_with(files, ["python", "scripts/x.py", "--n", "1"], 9)
        run("y.sh", [])
        self.run_.assert_called_with(files, ["bash", "scripts/y.sh"], 9)
        self.assertIn("no script", run("z.sh", [])["error"])

    def test_the_files_the_code_made(self) -> None:
        self.run_.side_effect = lambda *_: {**ANSWER, "left_out": ["big.bin"], "files": {
            "Prodaja – čaj.png": b"png", "Prodaja - caj.png": b"2", ".": b"3", "a.xlsx": b"xlsx"}}
        chat = Conversation()
        result = asyncio.run(self._tools({})["execute_python_code"]("1", tool_context=chat.tool_context))
        self.assertEqual(result["files"], ["Prodaja_caj.png", "Prodaja_-_caj.png", "file", "a.xlsx"])
        self.assertEqual(result["files_not_saved"], ["big.bin"])
        self.assertNotIn("left_out", result)
        self.assertEqual(chat.run_context.artifact_delta, dict.fromkeys(result["files"], 0))
        self.assertEqual((chat.blob("Prodaja_caj.png").mime_type, chat.blob("Prodaja_caj.png").data), ("image/png", b"png"))
        self.assertIn("spreadsheet", chat.blob("a.xlsx").mime_type)

    def test_a_file_that_can_t_be_saved(self) -> None:
        self.run_.side_effect = lambda *_: {**ANSWER, "files": {"a.txt": b"a"}}
        chat = Conversation()
        with patch.object(chat.tool_context, "save_artifact", side_effect=OSError("full")), \
                self.assertLogs("shared.utils.tools.sandbox_files", "WARNING"):
            result = asyncio.run(self._tools({})["execute_shell_command"]("x", tool_context=chat.tool_context))
        self.assertEqual(result, {**ANSWER, "files_not_saved": ["a.txt"]})

    def test_files_of_the_conversation(self) -> None:
        chat = Conversation()
        chat.add("sales.csv", b"1,2")
        chat.add("user:mine.csv", b"3")
        python = self._tools({})["execute_python_code"]
        asyncio.run(python("1", files=["sales.csv", "user:mine.csv"], tool_context=chat.tool_context))
        self.run_.assert_called_with({"sales.csv": b"1,2", "mine.csv": b"3", "script.py": b"1"},
                                     ["python", "script.py"], 30)
        self.run_.reset_mock()
        for name in ("nope.csv", "../../ben/s2/sales.csv", "user:../s1/sales.csv", ".."):
            with self.subTest(name):
                result = asyncio.run(python("1", files=[name], tool_context=chat.tool_context))
                self.assertEqual(result["error_message"], f"This conversation has no file {name}. "
                                                          "Its files: sales.csv, user:mine.csv.")
        self.run_.assert_not_called()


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
