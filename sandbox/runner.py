"""Runs one piece of code in this container, answers, and exits.

The sandbox of documents/design/code-sandbox.md. The container has no network: the request
comes over a unix socket in a folder that only MATE and the sandbox share. Docker starts the
container again after each run, so nothing of a run is left for the next one. With --stdin, for
development, the request comes on stdin and the answer goes to stdout.

The runner is root, with three capabilities: to become the code's user, and to kill it. What
touches the code's files is done as the code's user, so a link it leaves opens nothing more
for the runner than it does for the code.

Only the standard library, and nothing of MATE: this file is all of it in the image.
"""

import base64
import json
import os
import random
import resource
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Union

SOCKETS = "/run/sandbox/sockets"  # its parent is root's alone, so the code can't reach it
WORK = "/work"
OUT = f"{WORK}/out"  # what the code leaves here is returned
ALIVE = f"{SOCKETS}/alive"  # touched while a container waits: how MATE knows there are any
MAX_REQUEST_BYTES = 40 * 1024 * 1024
MAX_OUTPUT_CHARS = 50_000
MAX_OUT_FILES = 10
MAX_OUT_BYTES = 20 * 1024 * 1024  # together
MAX_TIMEOUT_SECONDS = 120
MEMORY_BYTES = 512 * 1024 * 1024
PROCESSES = 64  # below the container's pids_limit, so the runner can always start its own
# Docker restarts a container that ran for less than ten seconds later each time
MIN_UPTIME_SECONDS = 10.5

# A user of this container's own: the limit on processes is counted per user on the whole
# host, so runs that shared one would use up each other's.
UID = random.randint(20_000, 59_999)

ENVIRONMENT = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "HOME": f"{WORK}/.home",
    "TMPDIR": f"{WORK}/.tmp",
    "USER": "sandbox",
    "LANG": "C.UTF-8",
    "MPLBACKEND": "Agg",
    "PYTHONDONTWRITEBYTECODE": "1",
    # One thread each: they'd start one per core of the host, and count as processes
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
}


def become_the_user() -> None:
    os.setgroups([])
    os.setresgid(UID, UID, UID)
    os.setresuid(UID, UID, UID)


def before_the_code() -> None:
    """In the new process, just before the command replaces it."""
    os.setsid()
    # When the container is out of memory, the kernel ends the code and not the runner
    with open("/proc/self/oom_score_adj", "w") as f:
        f.write("1000")
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))
    resource.setrlimit(resource.RLIMIT_NPROC, (PROCESSES, PROCESSES))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    become_the_user()


def as_the_user(work: Callable[[], Any]) -> Any:
    """What work() returns, run in a process of the code's user; {"problem": ...} if it failed."""
    read_end, write_end = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            os.close(read_end)
            become_the_user()
            result = work()
        except BaseException as error:
            result = {"problem": f"{type(error).__name__}: {error}"[:500]}
        with os.fdopen(write_end, "wb") as pipe:
            pipe.write(json.dumps(result).encode())
            pipe.flush()
            os._exit(0)
    os.close(write_end)
    with os.fdopen(read_end, "rb") as pipe:
        data = pipe.read()
    os.waitpid(pid, 0)
    return json.loads(data) if data else {"problem": "it was ended"}


def write_files(files: Dict[str, str]) -> Optional[str]:
    """Puts the request's files (path in /work: base64) there. Returns what went wrong."""
    def write() -> Dict[str, Any]:
        for folder in (ENVIRONMENT["HOME"], ENVIRONMENT["TMPDIR"], OUT):
            os.makedirs(folder)
        for name, content in files.items():
            path = os.path.join(WORK, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(base64.b64decode(content))
        return {}

    return as_the_user(write).get("problem")


def read_files() -> Dict[str, Any]:
    """What the code left in OUT: {"files": {name: base64}, "left_out": the first names of
    folders, links and files over the limits}. Called when no process of the code is left."""
    def read() -> Dict[str, Any]:
        files: Dict[str, str] = {}
        left_out: List[str] = []
        room = MAX_OUT_BYTES
        for name in sorted(os.listdir(OUT)):
            path = os.path.join(OUT, name)
            found = os.lstat(path)
            if (not stat.S_ISREG(found.st_mode) or found.st_size > room or len(files) == MAX_OUT_FILES
                    or not os.access(path, os.R_OK)):
                left_out.append(name)
                continue
            room -= found.st_size
            with open(path, "rb") as f:
                files[name] = base64.b64encode(f.read()).decode()
        return {"files": files, "left_out": left_out[:MAX_OUT_FILES]}

    return as_the_user(read)


class Output:
    """Reads a stream to its end and keeps the start of it."""

    def __init__(self, stream: Any) -> None:
        self._stream = stream
        self._kept = bytearray()
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def _read(self) -> None:
        while chunk := self._stream.read1(65536):
            # A character is at most four bytes
            self._kept += chunk[: 4 * MAX_OUTPUT_CHARS - len(self._kept)]

    def text(self) -> str:
        self._thread.join(5)
        return bytes(self._kept).decode(errors="replace")[:MAX_OUTPUT_CHARS]


def run(argv: List[str], timeout: float) -> Dict[str, Any]:
    try:
        process = subprocess.Popen(argv, cwd=WORK, env=ENVIRONMENT, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   preexec_fn=before_the_code)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return {"error": f"The command didn't start: {error}"}
    stdout, stderr = Output(process.stdout), Output(process.stderr)
    timed_out = False
    try:
        process.wait(min(timeout, MAX_TIMEOUT_SECONDS))
    except subprocess.TimeoutExpired:
        timed_out = True
    # Everything the code started, also what it left in the background: that would hold the
    # output open. As process 1, this one isn't among them.
    try:
        os.kill(-1, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()
    return {"stdout": stdout.text(), "stderr": stderr.text(), "exit_code": process.returncode,
            "timed_out": timed_out, "out": read_files()}


class Standard:
    """stdin and stdout, used as the socket is."""

    recv = staticmethod(sys.stdin.buffer.read1)

    @staticmethod
    def sendall(data: bytes) -> None:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


def receive(connection: Union[socket.socket, Standard], size: int) -> bytes:
    data = bytearray()
    while len(data) < size:
        chunk = connection.recv(min(size - len(data), 1024 * 1024))
        if not chunk:
            raise EOFError
        data += chunk
    return bytes(data)


def say_alive() -> None:
    with open(ALIVE, "a"):
        os.utime(ALIVE)


def next_connection() -> socket.socket:
    """Offers a socket and waits until MATE takes it, by renaming it, and connects."""
    if os.stat(SOCKETS).st_mode & 0o777 != 0o777:
        os.chmod(SOCKETS, 0o777)  # a new volume is root's, and MATE is some other user
    path = f"{SOCKETS}/{uuid.uuid4().hex}"
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(path)
    os.chmod(path, 0o666)
    listener.listen(1)

    def stop(*_: Any) -> None:
        try:
            os.unlink(path + ".sock")
        except OSError:
            pass
        os._exit(0)

    signal.signal(signal.SIGTERM, stop)  # process 1 gets no signal it doesn't ask for
    say_alive()
    os.rename(path, path + ".sock")  # only now can MATE find it, ready to connect to
    listener.settimeout(5)
    taken = False
    while True:
        try:
            connection, _ = listener.accept()
            listener.close()
            return connection
        except socket.timeout:
            if taken:
                sys.exit("MATE took the socket and didn't connect")
            taken = not os.path.exists(path + ".sock")
            say_alive()


def answer(connection: Union[socket.socket, Standard]) -> None:
    """Takes one request, runs it and answers."""
    try:
        size, = struct.unpack("!I", receive(connection, 4))
        if size > MAX_REQUEST_BYTES:
            result: Dict[str, Any] = {"error": "The files are too large"}
        else:
            request = json.loads(receive(connection, size))
            problem = write_files(request["files"])
            result = ({"error": f"The files couldn't be written: {problem}"} if problem
                      else run(request["argv"], request["timeout"]))
        data = json.dumps(result).encode()
        connection.sendall(struct.pack("!I", len(data)) + data)
    except (OSError, EOFError) as error:
        print(f"MATE went away: {error!r}", file=sys.stderr)


def main() -> None:
    if os.getpid() != 1 or os.getuid() != 0:
        sys.exit("The runner must be root and process 1 of its own container: it kills every "
                 "other process it sees")
    if "--stdin" in sys.argv:
        return answer(Standard())
    started = time.monotonic()
    connection = next_connection()
    connection.settimeout(30)
    answer(connection)
    connection.close()
    time.sleep(max(0.0, MIN_UPTIME_SECONDS - (time.monotonic() - started)))


if __name__ == "__main__":
    main()
