"""
Code executor tools for agents.

Runs agent-written Python and shell commands in the sandbox (shared/utils/sandbox.py), or,
with {"code_executor": {"run_in": "server"}}, in a subprocess on the server. That is NOT a
sandbox: the subprocess runs as the server user, with the server's environment and full
filesystem and network access — only the timeout and output size are capped. It gives
whoever can prompt the agent code execution on the host, so keep the tool off
public/widget agents.
"""

import logging
import os
import subprocess
import tempfile
import textwrap
from typing import Dict, Any, List, Optional

from google.adk.tools.tool_context import ToolContext

from .. import sandbox
from . import sandbox_files

logger = logging.getLogger(__name__)

MAX_OUTPUT_CHARS = 50_000
DEFAULT_TIMEOUT_SECONDS = 30
MAX_TIMEOUT_SECONDS = 120


def configured_timeout(tool_config: Any) -> int:
    """The agent's timeout for code it runs: {"code_executor": {"timeout": 60}}, at most
    MAX_TIMEOUT_SECONDS; DEFAULT_TIMEOUT_SECONDS otherwise."""
    if isinstance(tool_config, str):
        import json
        try:
            tool_config = json.loads(tool_config)
        except Exception:
            tool_config = {}
    timeout = DEFAULT_TIMEOUT_SECONDS
    if isinstance(tool_config, dict):
        ce_cfg = tool_config.get("code_executor", {})
        if isinstance(ce_cfg, dict):
            timeout = min(ce_cfg.get("timeout", DEFAULT_TIMEOUT_SECONDS), MAX_TIMEOUT_SECONDS)
    return timeout


def run_capped(argv: List[str], timeout: int, cwd: Optional[str] = None,
               env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Runs argv (no shell) with the executor's timeout and output caps, and answers
    as execute_python_code does."""
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, cwd=cwd, env=env)
    except subprocess.TimeoutExpired:
        return {"status": "error", "stdout": "", "stderr": f"Execution timed out after {timeout} seconds.",
                "exit_code": -1, "timed_out": True}
    except Exception as e:
        logger.error(f"Code execution failed: {e}")
        return {"status": "error", "error_message": str(e), "exit_code": -1, "timed_out": False}
    return {"status": "success", "stdout": (result.stdout or "")[:MAX_OUTPUT_CHARS],
            "stderr": (result.stderr or "")[:MAX_OUTPUT_CHARS], "exit_code": result.returncode,
            "timed_out": False}


def _sandbox_tools(timeout: int) -> List[Any]:
    """The same two tools in the sandbox, which also take and return files."""

    async def execute_python_code(
        code: str,
        files: Optional[List[str]] = None,
        timeout_seconds: Optional[int] = None,
        tool_context: ToolContext = None,
        **kwargs,
    ) -> Dict[str, Any]:
        """Execute a Python script in a sandbox and return its stdout, stderr, exit code and files.

        There is no network and no package can be installed. Python has matplotlib, numpy,
        openpyxl, pandas, Pillow and pypdf. Nothing is kept for the next call. To give the
        person a file, such as a chart or a spreadsheet, save it in the folder "out", not in a
        folder inside it: at most 10 files, 20 MB together.

        Args:
            code: Python source code to execute.
            files: Names of files of this conversation the script needs, such as one an earlier
                call made. They are in the script's working folder.
            timeout_seconds: Max execution time in seconds (default 30, max 120).

        Returns:
            Dict with keys: status, stdout, stderr, exit_code, timed_out, and files, the names
            of the files saved in the conversation.
        """
        if not code or not code.strip():
            return {"status": "error", "error_message": "No code provided."}
        return await sandbox_files.run({"script.py": textwrap.dedent(code).encode()}, ["python", "script.py"],
                                       min(timeout_seconds or timeout, MAX_TIMEOUT_SECONDS), tool_context, files)

    async def execute_shell_command(
        command: str,
        files: Optional[List[str]] = None,
        timeout_seconds: Optional[int] = None,
        tool_context: ToolContext = None,
        **kwargs,
    ) -> Dict[str, Any]:
        """Execute a bash command in a sandbox and return its stdout, stderr, exit code and files.

        There is no network and nothing can be installed. Nothing is kept for the next call. To
        give the person a file, save it in the folder "out", not in a folder inside it: at most
        10 files, 20 MB together.

        Args:
            command: Shell command to execute.
            files: Names of files of this conversation the command needs, such as one an earlier
                call made. They are in the command's working folder.
            timeout_seconds: Max execution time in seconds (default 30, max 120).

        Returns:
            Dict with keys: status, stdout, stderr, exit_code, timed_out, and files, the names
            of the files saved in the conversation.
        """
        if not command or not command.strip():
            return {"status": "error", "error_message": "No command provided."}
        return await sandbox_files.run({}, ["bash", "-c", command],
                                       min(timeout_seconds or timeout, MAX_TIMEOUT_SECONDS), tool_context, files)

    return [execute_python_code, execute_shell_command]


def create_code_executor_tools_from_config(config: Dict[str, Any]) -> List[Any]:
    """
    Create code executor tools from agent config.
    tool_config example: {"code_executor": true}
    or with options:     {"code_executor": {"timeout": 60, "run_in": "server"}}
    """
    timeout = configured_timeout(config.get("tool_config"))
    if sandbox.run_in(config.get("tool_config")) != sandbox.SERVER:
        return _sandbox_tools(timeout)

    def execute_python_code(
        code: str,
        timeout_seconds: Optional[int] = None,
        tool_context: ToolContext = None,
        **kwargs,
    ) -> Dict[str, Any]:
        """Execute a Python script and return its stdout, stderr, and exit code.

        Args:
            code: Python source code to execute.
            timeout_seconds: Max execution time in seconds (default 30, max 120).

        Returns:
            Dict with keys: status, stdout, stderr, exit_code, timed_out.
        """
        effective_timeout = min(timeout_seconds or timeout, MAX_TIMEOUT_SECONDS)

        if not code or not code.strip():
            return {"status": "error", "error_message": "No code provided."}

        code = textwrap.dedent(code)

        tmp_dir = tempfile.mkdtemp(prefix="mate_exec_")
        script_path = os.path.join(tmp_dir, "script.py")

        try:
            with open(script_path, "w") as f:
                f.write(code)

            result = subprocess.run(
                ["python", script_path],
                capture_output=True,
                text=True,
                timeout=effective_timeout,
                cwd=tmp_dir,
                env={
                    **os.environ,
                    "PYTHONDONTWRITEBYTECODE": "1",
                },
            )

            stdout = result.stdout[:MAX_OUTPUT_CHARS] if result.stdout else ""
            stderr = result.stderr[:MAX_OUTPUT_CHARS] if result.stderr else ""

            return {
                "status": "success",
                "stdout": stdout,
                "stderr": stderr,
                "exit_code": result.returncode,
                "timed_out": False,
            }

        except subprocess.TimeoutExpired:
            return {
                "status": "error",
                "stdout": "",
                "stderr": f"Execution timed out after {effective_timeout} seconds.",
                "exit_code": -1,
                "timed_out": True,
            }
        except Exception as e:
            logger.error(f"Code execution failed: {e}")
            return {
                "status": "error",
                "error_message": str(e),
                "exit_code": -1,
                "timed_out": False,
            }
        finally:
            try:
                os.unlink(script_path)
                os.rmdir(tmp_dir)
            except OSError:
                pass

    def execute_shell_command(
        command: str,
        timeout_seconds: Optional[int] = None,
        tool_context: ToolContext = None,
        **kwargs,
    ) -> Dict[str, Any]:
        """Execute a shell command and return its stdout, stderr, and exit code.

        Args:
            command: Shell command to execute.
            timeout_seconds: Max execution time in seconds (default 30, max 120).

        Returns:
            Dict with keys: status, stdout, stderr, exit_code, timed_out.
        """
        effective_timeout = min(timeout_seconds or timeout, MAX_TIMEOUT_SECONDS)

        if not command or not command.strip():
            return {"status": "error", "error_message": "No command provided."}

        try:
            result = subprocess.run(
                command,
                shell=True,
                capture_output=True,
                text=True,
                timeout=effective_timeout,
            )

            stdout = result.stdout[:MAX_OUTPUT_CHARS] if result.stdout else ""
            stderr = result.stderr[:MAX_OUTPUT_CHARS] if result.stderr else ""

            return {
                "status": "success",
                "stdout": stdout,
                "stderr": stderr,
                "exit_code": result.returncode,
                "timed_out": False,
            }

        except subprocess.TimeoutExpired:
            return {
                "status": "error",
                "stdout": "",
                "stderr": f"Command timed out after {effective_timeout} seconds.",
                "exit_code": -1,
                "timed_out": True,
            }
        except Exception as e:
            logger.error(f"Shell command execution failed: {e}")
            return {
                "status": "error",
                "error_message": str(e),
                "exit_code": -1,
                "timed_out": False,
            }

    return [execute_python_code, execute_shell_command]
