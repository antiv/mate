"""Runs code in the sandbox: a container without MATE's keys, files or network.

``run`` sends one request to a container of the ``sandbox`` service (``sandbox/runner.py``)
over a unix socket in a folder the two share. Each container takes one request and starts
again. With ``MATE_SANDBOX=docker``, for development, it starts a container for each run with
``docker run`` instead. The design is ``documents/design/code-sandbox.md``.
"""

import base64
import glob
import json
import logging
import os
import shutil
import socket
import struct
import subprocess
import time
import uuid
from typing import Any, Dict, List, Mapping, Optional

logger = logging.getLogger(__name__)

SOCKETS = "/run/mate-sandbox"  # where docker-compose.yml mounts the shared volume
WAIT_SECONDS = 30  # for a free container
# A waiting container says it is there every 5 seconds. All of them may be busy meanwhile: with
# the longest run (120 s), its grace, and the start of the next container
ALIVE_SECONDS = 180
MAX_FILES_BYTES = 25 * 1024 * 1024
MAX_ANSWER_BYTES = 32 * 1024 * 1024
# What the runner may need beyond the code's own time: writing the files, reading the output
GRACE_SECONDS = 30

IMAGE = "mate-sandbox"  # for MATE_SANDBOX=docker: docker build -t mate-sandbox sandbox
# The service's settings in docker-compose.sandbox.yml, for one run
DOCKER_RUN = [
    "docker", "run", "--rm", "-i", "--pull", "never", "--network", "none", "--read-only",
    "--cap-drop", "ALL", "--cap-add", "SETUID", "--cap-add", "SETGID", "--cap-add", "KILL",
    "--security-opt", "no-new-privileges:true", "--memory", "1g", "--memory-swap", "1g",
    "--pids-limit", "128", "--cpus", "1", "--tmpfs", "/work:size=100m,mode=1777,exec"]

SANDBOX, SERVER = "sandbox", "server"


def run_in(tool_config: Any) -> Optional[str]:
    """Where an agent's code runs, by its tool_config (a dict or its JSON): SERVER when
    code_executor.run_in says so, SANDBOX otherwise, None without the code executor."""
    if isinstance(tool_config, str):
        try:
            tool_config = json.loads(tool_config) if tool_config.strip() else None
        except ValueError:
            return None
    settings = tool_config.get("code_executor") if isinstance(tool_config, dict) else None
    if settings is None or settings is False:
        return None
    return SERVER if isinstance(settings, dict) and settings.get("run_in") == SERVER else SANDBOX


def _by_docker_run() -> bool:
    return os.getenv("MATE_SANDBOX", "").strip().lower() == "docker"


def installed() -> bool:
    """Whether this installation has a sandbox, running or not."""
    if _by_docker_run():
        # In a container, MATE would need the Docker socket, and with it the host
        return not os.path.exists("/.dockerenv") and shutil.which("docker") is not None
    return os.path.isdir(SOCKETS)


def available() -> bool:
    """Whether this installation has a sandbox that runs. Its containers may all be busy. One
    that was stopped counts for up to three minutes more."""
    if _by_docker_run():
        return installed()
    try:
        return time.time() - os.stat(os.path.join(SOCKETS, "alive")).st_mtime < ALIVE_SECONDS
    except OSError:
        return False


def state() -> str:
    """For an agent's page: "running", "stopped" or "missing"."""
    if not installed():
        return "missing"
    return "running" if available() else "stopped"


def _error(message: str) -> Dict[str, Any]:
    return {"status": "error", "error_message": message, "exit_code": -1, "timed_out": False}


def _take() -> Optional[socket.socket]:
    """A connection to a free container. Whoever renames a socket has it, so two runs never
    share one."""
    for path in glob.glob(os.path.join(SOCKETS, "*.sock")):
        taken = path + ".taken"
        try:
            os.rename(path, taken)
        except OSError:
            continue  # another run was faster
        connection = socket.socket(socket.AF_UNIX)
        try:
            connection.settimeout(5)
            connection.connect(taken)
            return connection
        except OSError:
            connection.close()  # left by a container that was killed
        finally:
            os.unlink(taken)
    return None


def _receive(connection: socket.socket, size: int, deadline: float) -> bytes:
    data = bytearray()
    while len(data) < size:
        connection.settimeout(max(0.01, deadline - time.monotonic()))
        chunk = connection.recv(min(size - len(data), 1024 * 1024))
        if not chunk:
            raise EOFError
        data += chunk
    return bytes(data)


def run(files: Mapping[str, bytes], argv: List[str], timeout: int) -> Dict[str, Any]:
    """Runs ``argv`` in the sandbox, in a folder that holds ``files`` (path in it: content),
    and answers as ``code_executor_tools.run_capped`` does, with what the code left in the
    folder's ``out`` in ``"files"`` (name: content), and in ``"left_out"``
    the names of what isn't a file or is over the limits. Blocks until the code ends."""
    if sum(len(content) for content in files.values()) > MAX_FILES_BYTES:
        return _error(f"The files are over {MAX_FILES_BYTES // 1024 // 1024} MB together.")
    if not available():
        return _error("The sandbox isn't running.")
    request = json.dumps({
        "files": {name: base64.b64encode(content).decode() for name, content in files.items()},
        "argv": argv, "timeout": timeout}).encode()

    if _by_docker_run():
        return _answered(_docker_run(request, timeout), timeout)
    return _answered(_service_run(request, timeout), timeout)


def _docker_run(request: bytes, timeout: int) -> Dict[str, Any]:
    name = f"mate-sandbox-{uuid.uuid4().hex}"
    try:
        done = subprocess.run(
            [*DOCKER_RUN, "--name", name, IMAGE, "python", "-I", "/runner.py", "--stdin"],
            input=struct.pack("!I", len(request)) + request, capture_output=True,
            timeout=timeout + GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "kill", name], capture_output=True)
        return {"error": "The sandbox stopped before it answered."}
    except OSError as error:
        return {"error": f"Docker didn't start: {error}"}
    try:
        return json.loads(done.stdout[4:])
    except ValueError:
        problem = done.stderr.decode(errors="replace").strip()
        logger.error("The sandbox didn't answer: %s", problem)
        if "No such image" in problem:
            return {"error": f"There is no image {IMAGE}. Build it: docker build -t {IMAGE} sandbox"}
        return {"error": "The sandbox stopped before it answered."}


def _service_run(request: bytes, timeout: int) -> Dict[str, Any]:
    give_up = time.monotonic() + WAIT_SECONDS
    while (connection := _take()) is None:
        if time.monotonic() > give_up:
            return {"error": "The sandbox is busy. Try again in a moment."}
        time.sleep(0.1)

    with connection:
        try:
            connection.settimeout(GRACE_SECONDS)
            connection.sendall(struct.pack("!I", len(request)) + request)
            deadline = time.monotonic() + timeout + GRACE_SECONDS
            size, = struct.unpack("!I", _receive(connection, 4, deadline))
            if size > MAX_ANSWER_BYTES:
                raise ValueError(f"an answer of {size} bytes")
            return json.loads(_receive(connection, size, deadline))
        except (OSError, EOFError, ValueError) as error:
            logger.error("The sandbox didn't answer: %r", error)
            return {"error": "The sandbox stopped before it answered."}


def _answered(answer: Dict[str, Any], timeout: int) -> Dict[str, Any]:
    if "error" in answer:
        return _error(answer["error"])
    out = answer.get("out") or {}
    if "problem" in out:
        logger.error("The files the code left couldn't be read: %s", out["problem"])
    files: Dict[str, Any] = {}
    if out.get("files"):
        files["files"] = {name: base64.b64decode(content) for name, content in out["files"].items()}
    if out.get("left_out"):
        files["left_out"] = out["left_out"]
    if answer["timed_out"]:
        return {"status": "error", "stdout": "", "exit_code": -1, "timed_out": True,
                "stderr": f"Execution timed out after {timeout} seconds.", **files}
    return {"status": "success", "stdout": answer["stdout"], "stderr": answer["stderr"],
            "exit_code": answer["exit_code"], "timed_out": False, **files}
