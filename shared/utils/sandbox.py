"""Runs code in the sandbox: a container without MATE's keys, files or network.

``run`` sends one request to a container of the ``sandbox`` service (``sandbox/runner.py``)
over a unix socket in a folder the two share. Each container takes one request and starts
again. The design is ``documents/design/code-sandbox.md``.
"""

import base64
import glob
import json
import logging
import os
import socket
import struct
import time
from typing import Any, Dict, List, Mapping, Optional

logger = logging.getLogger(__name__)

SOCKETS = "/run/mate-sandbox"  # where docker-compose.yml mounts the shared volume
WAIT_SECONDS = 30  # for a free container
# A waiting container says it is there every 5 seconds. All of them may be busy meanwhile: with
# the longest run (120 s), its grace, and the start of the next container
ALIVE_SECONDS = 180
MAX_FILES_BYTES = 25 * 1024 * 1024
MAX_ANSWER_BYTES = 4 * 1024 * 1024
# What the runner may need beyond the code's own time: writing the files, reading the output
GRACE_SECONDS = 30


def available() -> bool:
    """Whether this installation has a sandbox that runs. Its containers may all be busy. One
    that was stopped counts for up to three minutes more."""
    try:
        return time.time() - os.stat(os.path.join(SOCKETS, "alive")).st_mtime < ALIVE_SECONDS
    except OSError:
        return False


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
    and answers as ``code_executor_tools.run_capped`` does. Blocks until the code ends."""
    if sum(len(content) for content in files.values()) > MAX_FILES_BYTES:
        return _error(f"The files are over {MAX_FILES_BYTES // 1024 // 1024} MB together.")
    if not available():
        return _error("The sandbox isn't running.")
    request = json.dumps({
        "files": {name: base64.b64encode(content).decode() for name, content in files.items()},
        "argv": argv, "timeout": timeout}).encode()

    give_up = time.monotonic() + WAIT_SECONDS
    while (connection := _take()) is None:
        if time.monotonic() > give_up:
            return _error("The sandbox is busy. Try again in a moment.")
        time.sleep(0.1)

    with connection:
        try:
            connection.settimeout(GRACE_SECONDS)
            connection.sendall(struct.pack("!I", len(request)) + request)
            deadline = time.monotonic() + timeout + GRACE_SECONDS
            size, = struct.unpack("!I", _receive(connection, 4, deadline))
            if size > MAX_ANSWER_BYTES:
                raise ValueError(f"an answer of {size} bytes")
            answer = json.loads(_receive(connection, size, deadline))
        except (OSError, EOFError, ValueError) as error:
            logger.error("The sandbox didn't answer: %r", error)
            return _error("The sandbox stopped before it answered.")

    if "error" in answer:
        return _error(answer["error"])
    if answer["timed_out"]:
        return {"status": "error", "stdout": "", "exit_code": -1, "timed_out": True,
                "stderr": f"Execution timed out after {timeout} seconds."}
    return {"status": "success", "stdout": answer["stdout"], "stderr": answer["stderr"],
            "exit_code": answer["exit_code"], "timed_out": False}
