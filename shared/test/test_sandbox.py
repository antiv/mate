"""The sandbox: MATE's side of it against a stand-in, and the service itself in Docker.

The second part needs Docker and runs with MATE_SANDBOX_TESTS=1, as CI does.
"""

import json
import os
import socket
import struct
import subprocess
import tempfile
import textwrap
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest import mock

from shared.utils import sandbox

ROOT = Path(__file__).resolve().parents[2]


class TestClient(unittest.TestCase):

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.alive = Path(self.folder, "alive")
        self.alive.touch()
        for name, value in (("SOCKETS", self.folder), ("WAIT_SECONDS", 0.3)):
            patcher = mock.patch.object(sandbox, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.requests: List[Dict[str, Any]] = []

    def container(self, answer: Optional[Dict[str, Any]], name: str = "a") -> None:
        """A stand-in that takes one request; with no answer it hangs up."""
        listener = socket.socket(socket.AF_UNIX)
        listener.bind(os.path.join(self.folder, f"{name}.sock"))
        listener.listen(1)

        def serve() -> None:
            connection, _ = listener.accept()
            with connection, connection.makefile("rb") as stream:
                size, = struct.unpack("!I", stream.read(4))
                self.requests.append(json.loads(stream.read(size)))
                if answer is not None:
                    data = json.dumps(answer).encode()
                    connection.sendall(struct.pack("!I", len(data)) + data)
            listener.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)

    def test_a_run_and_its_answer(self) -> None:
        self.container({"stdout": "4\n", "stderr": "", "exit_code": 0, "timed_out": False})
        self.assertEqual(
            sandbox.run({"script.py": b"print(4)"}, ["python", "script.py"], 7),
            {"status": "success", "stdout": "4\n", "stderr": "", "exit_code": 0, "timed_out": False})
        self.assertEqual(self.requests, [{"files": {"script.py": "cHJpbnQoNCk="},
                                          "argv": ["python", "script.py"], "timeout": 7}])
        self.assertEqual(os.listdir(self.folder), ["alive"])

    def test_a_timeout_reads_as_on_the_server(self) -> None:
        self.container({"stdout": "x", "stderr": "", "exit_code": -9, "timed_out": True})
        self.assertEqual(sandbox.run({}, ["sleep", "9"], 1), {
            "status": "error", "stdout": "", "stderr": "Execution timed out after 1 seconds.",
            "exit_code": -1, "timed_out": True})

    def test_the_files_it_left(self) -> None:
        answer = {"stdout": "", "stderr": "", "exit_code": 0, "timed_out": False}
        self.container({**answer, "out": {"files": {"a.png": "aGk="}, "left_out": ["big"]}})
        result = sandbox.run({}, ["true"], 1)
        self.assertEqual((result["files"], result["left_out"]), ({"a.png": b"hi"}, ["big"]))
        self.container({**answer, "out": {"problem": "FileNotFoundError: out"}}, "b")
        with self.assertLogs("shared.utils.sandbox", "ERROR"):
            self.assertEqual(sandbox.run({}, ["true"], 1)["status"], "success")

    def test_no_free_container(self) -> None:
        self.assertIn("busy", sandbox.run({}, ["true"], 1)["error_message"])

    def test_a_socket_nobody_listens_on_is_passed_over(self) -> None:
        dead = socket.socket(socket.AF_UNIX)
        dead.bind(os.path.join(self.folder, "dead.sock"))
        dead.close()
        self.assertIn("busy", sandbox.run({}, ["true"], 1)["error_message"])
        self.assertEqual(os.listdir(self.folder), ["alive"])

    def test_a_container_that_dies_during_the_run(self) -> None:
        self.container(None)
        self.assertIn("stopped", sandbox.run({}, ["true"], 1)["error_message"])

    def test_the_runner_s_own_error(self) -> None:
        self.container({"error": "The command didn't start: nope"})
        result = sandbox.run({}, ["nope"], 1)
        self.assertEqual((result["status"], result["error_message"]),
                         ("error", "The command didn't start: nope"))

    def test_files_over_the_limit_take_no_container(self) -> None:
        with mock.patch.object(sandbox, "MAX_FILES_BYTES", 3):
            self.assertIn("over", sandbox.run({"a": b"1234"}, ["true"], 1)["error_message"])

    def test_available_while_containers_say_so(self) -> None:
        self.assertTrue(sandbox.available())
        stopped = time.time() - sandbox.ALIVE_SECONDS - 1
        os.utime(self.alive, (stopped, stopped))
        self.assertFalse(sandbox.available())
        with mock.patch.object(sandbox, "WAIT_SECONDS", 60):  # answers without waiting
            self.assertIn("isn't running", sandbox.run({}, ["true"], 1)["error_message"])
        self.alive.unlink()
        self.assertFalse(sandbox.available())

    def test_installed_without_running(self) -> None:
        self.assertEqual((sandbox.installed(), sandbox.state()), (True, "running"))
        self.alive.unlink()
        self.assertEqual((sandbox.installed(), sandbox.state()), (True, "stopped"))
        with mock.patch.object(sandbox, "SOCKETS", os.path.join(self.folder, "nope")):
            self.assertEqual((sandbox.installed(), sandbox.state()), (False, "missing"))


class TestDockerRun(unittest.TestCase):
    """MATE_SANDBOX=docker, against a stand-in for the docker command."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        exists = os.path.exists
        for patcher in (mock.patch.dict(os.environ, {"MATE_SANDBOX": "docker", "PATH": f"{self.folder}:{os.environ['PATH']}"}),
                        mock.patch("os.path.exists", side_effect=lambda p: p != "/.dockerenv" and exists(p))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def docker(self, script: str) -> None:
        path = Path(self.folder, "docker")
        path.write_text(f"#!/bin/sh\n{script}\n")
        path.chmod(0o755)

    def test_the_answer(self) -> None:
        self.docker("""echo "$@" > "$(dirname "$0")/args"; cat > "$(dirname "$0")/request"
                    printf '\\000\\000\\000\\000{"stdout": "hi", "stderr": "", "exit_code": 0, "timed_out": false}'""")
        self.assertTrue(sandbox.available())
        self.assertEqual(sandbox.run({}, ["true"], 5)["stdout"], "hi")
        self.assertIn("--network none --read-only", Path(self.folder, "args").read_text())
        self.assertEqual(json.loads(Path(self.folder, "request").read_bytes()[4:]),
                         {"files": {}, "argv": ["true"], "timeout": 5})

    def test_no_answer(self) -> None:
        self.docker("echo 'Error: No such image: mate-sandbox' >&2; exit 125")
        self.assertIn("docker build -t mate-sandbox", sandbox.run({}, ["true"], 5)["error_message"])
        self.docker("exit 1")
        self.assertIn("stopped", sandbox.run({}, ["true"], 5)["error_message"])
        self.docker("exec sleep 5")
        with mock.patch.object(sandbox, "GRACE_SECONDS", 0):
            self.assertIn("stopped", sandbox.run({}, ["true"], 1)["error_message"])

    def test_not_from_inside_a_container(self) -> None:
        self.docker("exit 0")
        with mock.patch("os.path.exists", return_value=True):
            self.assertFalse(sandbox.installed())
            self.assertIn("isn't running", sandbox.run({}, ["true"], 5)["error_message"])

    def test_the_same_limits_as_the_service(self) -> None:
        import yaml
        service = yaml.safe_load((ROOT / "docker-compose.sandbox.yml").read_text())["services"]["sandbox"]
        options = iter(sandbox.DOCKER_RUN[2:])
        given = [(o, next(options)) for o in options if o not in ("--rm", "-i", "--read-only")]
        self.assertEqual(given, [
            ("--pull", "never"), ("--network", service["network_mode"]),
            *[("--cap-drop", c) for c in service["cap_drop"]], *[("--cap-add", c) for c in service["cap_add"]],
            *[("--security-opt", o) for o in service["security_opt"]],
            ("--memory", service["mem_limit"]), ("--memory-swap", service["memswap_limit"]),
            ("--pids-limit", str(service["pids_limit"])), ("--cpus", str(service["cpus"])),
            *[("--tmpfs", t) for t in service["tmpfs"]]])


@unittest.skipUnless(os.environ.get("MATE_SANDBOX_TESTS"), "needs Docker: MATE_SANDBOX_TESTS=1")
class TestService(unittest.TestCase):
    """The service as docker-compose.yml starts it. Only its volume is another folder, so that
    this process can reach the sockets."""

    @classmethod
    def compose(cls, *args: str) -> str:
        return subprocess.run(
            ["docker", "compose", "-p", "mate-sandbox-test", "-f", str(ROOT / "docker-compose.yml"),
             "-f", os.path.join(cls.folder, "test.yml"), *args],
            env={**os.environ, "AUTH_PASSWORD": "x"}, check=True, stdout=subprocess.PIPE,
            text=True).stdout

    @classmethod
    def setUpClass(cls) -> None:
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = folder.name
        sockets = os.path.join(cls.folder, "sockets")
        os.mkdir(sockets)
        os.chmod(sockets, 0o777)
        Path(cls.folder, "test.yml").write_text(textwrap.dedent(f"""
            volumes:
              sandbox:
                driver_opts: {{type: none, o: bind, device: "{sockets}"}}
        """))
        patcher = mock.patch.object(sandbox, "SOCKETS", sockets)
        patcher.start()
        cls.addClassCleanup(patcher.stop)
        cls.addClassCleanup(cls.compose, "down", "-v", "-t", "1")
        cls.compose("up", "-d", "--build", "sandbox")
        for _ in range(100):
            if sandbox.available():
                break
            time.sleep(0.1)

    def python(self, code: str, timeout: int = 20) -> Dict[str, Any]:
        return sandbox.run({"script.py": textwrap.dedent(code).encode()},
                           ["python", "script.py"], timeout)

    def refused(self, *expressions: str) -> None:
        """Each expression must raise in the sandbox."""
        result = self.python(f"""
            import ctypes, os, socket, subprocess
            for expression in {expressions!r}:
                try:
                    print("ALLOWED", expression, repr(eval(expression))[:200])
                except OSError:
                    print("refused")
        """)
        self.assertEqual(result["stdout"], "refused\n" * len(expressions), result)

    def test_the_answer(self) -> None:
        result = self.python("""
            import sys
            print("ć")
            print("wrong", file=sys.stderr)
            sys.exit(3)
        """)
        self.assertEqual(result, {"status": "success", "stdout": "ć\n", "stderr": "wrong\n",
                                  "exit_code": 3, "timed_out": False})

    def test_a_container_for_each_run(self) -> None:
        """MATE_SANDBOX=docker: the same image, with the request on stdin."""
        with mock.patch.dict(os.environ, {"MATE_SANDBOX": "docker"}), \
                mock.patch.object(sandbox, "IMAGE", "mate-sandbox-test-sandbox"):
            result = sandbox.run({"a.txt": b"one"}, ["bash", "-c", "cat a.txt; ls /sys/class/net"], 10)
            self.assertTrue(result.get("stdout", "").startswith("one"), result)
            self.assertTrue(sandbox.run({}, ["sleep", "9"], 1)["timed_out"])

    def test_files_and_shell(self) -> None:
        result = sandbox.run({"a/b.txt": b"one", "run.sh": b"cat a/b.txt; pwd; echo x >> a/b.txt"},
                             ["bash", "run.sh"], 10)
        self.assertEqual((result["stdout"], result["stderr"]), ("one/work\n", ""))

    def test_the_files_it_leaves(self) -> None:
        result = self.python("""
            import os
            open("out/ž 1.txt", "w").write("one")
            open("not-out.txt", "w").write("two")
            os.mkdir("out/folder"); os.symlink("/etc/passwd", "out/link"); os.mkfifo("out/pipe")
            open("out/secret", "w").close(); os.chmod("out/secret", 0)
        """)
        self.assertEqual(result["files"], {"ž 1.txt": b"one"}, result)
        self.assertEqual(result["left_out"], ["folder", "link", "pipe", "secret"])
        big = self.python("""
            open("out/a", "wb").write(bytes(20 << 20))
            open("out/b", "wb").write(b"x")
        """)
        self.assertEqual((list(big["files"]), len(big["files"]["a"]), big["left_out"]), (["a"], 20 << 20, ["b"]))
        many = self.python("for i in range(12): open(f'out/{i:02}', 'w').close()")
        self.assertEqual((len(many["files"]), many["left_out"]), (10, ["10", "11"]))
        self.assertEqual(self.python("open('out/a', 'w').close(); 1/0")["files"], {"a": b""})
        self.assertEqual(self.python("import os; os.rmdir('out')")["status"], "success")

    def test_a_file_outside_work(self) -> None:
        self.assertIn("couldn't be written",
                      sandbox.run({"/etc/x": b""}, ["true"], 5)["error_message"])

    def test_a_command_that_isn_t_there(self) -> None:
        self.assertIn("didn't start", sandbox.run({}, ["nope"], 5)["error_message"])

    def test_the_packages(self) -> None:
        result = self.python("""
            import matplotlib.pyplot as plt, numpy, openpyxl, pandas, PIL, pypdf
            pandas.DataFrame({"a": [1, 2]}).to_excel("a.xlsx")
            plt.plot(numpy.arange(3)); plt.savefig("a.png")
            print(pandas.read_excel("a.xlsx")["a"].sum(), PIL.Image.open("a.png").format)
        """, 60)
        self.assertEqual(result["stdout"], "3 PNG\n", result)

    def test_no_network(self) -> None:
        # Docker Desktop's kernel adds tunnels to every container, which are down
        up = self.python("""
            import fcntl, socket, struct
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            def flags(name):
                return struct.unpack_from("H", fcntl.ioctl(s, 0x8913, struct.pack("256s", name.encode())), 16)[0]
            print([name for _, name in socket.if_nameindex() if flags(name) & 1])
        """)
        self.assertEqual(up["stdout"], "['lo']\n", up)
        self.refused("socket.create_connection(('1.1.1.1', 53), 2)",
                     "socket.getaddrinfo('example.com', 80)")

    def test_what_the_code_may_not_do(self) -> None:
        self.refused("os.listdir('/run/sandbox')", "os.listdir('/run/sandbox/sockets')",
                     "open('/proc/1/environ').read()", "open('/proc/1/mem', 'rb').read(1)",
                     "os.listdir('/proc/1/fd')", "os.kill(1, 9)", "os.setuid(0)",
                     "open('/x', 'w')", "open('/runner.py', 'a')", "open('/tmp/x', 'w')")
        status = self.python("print(open('/proc/self/status').read())")["stdout"]
        for name in ("CapInh", "CapPrm", "CapEff", "CapAmb"):
            self.assertRegex(status, rf"{name}:\s+0+\n")
        self.assertRegex(status, r"NoNewPrivs:\s+1\n")

    def test_the_kernel_s_other_doors(self) -> None:
        """What has been a way out of containers, or past a missing network: Docker's seccomp
        profile refuses it, unless the service is started without one."""
        result = self.python("""
            import ctypes, os, socket
            libc = ctypes.CDLL(None, use_errno=True)
            def call(name, *args):
                if getattr(libc, name)(*args) < 0:
                    raise OSError(ctypes.get_errno(), name)
            attempts = {
                "vsock, to the host of a virtual machine": lambda: socket.socket(40, socket.SOCK_STREAM),
                "the kernel's crypto": lambda: socket.socket(38, socket.SOCK_SEQPACKET),
                "raw packets": lambda: socket.socket(17, socket.SOCK_RAW),
                "a user namespace, to be root in": lambda: call("unshare", 0x10000000),
                "mount": lambda: call("mount", b"x", b"/work", b"tmpfs", 0, None),
                "ptrace of the runner": lambda: call("ptrace", 16, 1, 0, 0),
                "io_uring": lambda: call("syscall", 425, 8, ctypes.create_string_buffer(256)),
                "core_pattern": lambda: open("/proc/sys/kernel/core_pattern", "w"),
            }
            for name, attempt in attempts.items():
                try:
                    attempt()
                    print("ALLOWED", name)
                except OSError:
                    pass
            print("tried", len(attempts))
        """)
        self.assertEqual(result["stdout"], "tried 8\n", result)

    def test_more_small_files_than_memory(self) -> None:
        """Their names take memory that is no process's: the container ends, and the next run finds one."""
        self.python("""
            import itertools
            for i in itertools.count():
                open(f"out/{i}", "w").close()
        """, 20)
        self.assertEqual(self.python("print(1)").get("stdout"), "1\n")

    def test_the_environment_is_its_own(self) -> None:
        names = self.python("import os; print(*sorted(os.environ))")["stdout"].split()
        self.assertEqual(set(names) - {"LC_CTYPE"},
                         {"HOME", "LANG", "MPLBACKEND", "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS",
                          "PATH", "PYTHONDONTWRITEBYTECODE", "TMPDIR", "USER"})

    def test_the_time_limit_and_what_stays_in_the_background(self) -> None:
        self.assertTrue(self.python("while True: pass", 2)["timed_out"])
        started = time.monotonic()
        result = self.python("""
            import subprocess
            subprocess.Popen(["sleep", "60"], start_new_session=True)
            print("done")
        """, 50)
        self.assertEqual(result["stdout"], "done\n")
        self.assertLess(time.monotonic() - started, 45)

    def test_the_limits(self) -> None:
        self.assertIn("MemoryError", self.python("bytearray(900 << 20)")["stderr"])
        self.assertIn("No space left",
                      self.python("open('big', 'wb').write(bytes(150 << 20))")["stderr"])
        bomb = self.python("""
            import os, time
            while True:
                try: os.fork()
                except OSError: time.sleep(0.01)
        """, 3)
        self.assertTrue(bomb["timed_out"], bomb)
        self.assertEqual(len(self.python("print('x' * 5_000_000)")["stdout"]), 50_000)

    def test_memory_of_all_processes_together(self) -> None:
        """The kernel ends the code, and the runner still answers."""
        result = self.python("""
            import os, time
            for _ in range(5):
                if os.fork() == 0:
                    block = bytearray(b"x") * (400 << 20)
                    time.sleep(5)
                    os._exit(0)
            print([os.waitstatus_to_exitcode(os.wait()[1]) for _ in range(5)])
        """, 30)
        self.assertIn("-9", result.get("stdout", "") + str(result["exit_code"]), result)

    def test_nothing_is_left_for_the_next_runs(self) -> None:
        """Two runs per container, each leaving files wherever it can: about 21 seconds of the
        30 a run waits. gVisor makes /tmp writable; Docker alone doesn't."""
        code = """
            import os, subprocess
            print(sorted(os.listdir("/work")), os.listdir("/dev/shm"), os.listdir("/tmp"),
                  len([p for p in os.listdir("/proc") if p.isdigit()]))
            open("/work/left", "w"); open("/dev/shm/left", "w")
            if os.access("/tmp", os.W_OK): open("/tmp/left", "w")
            subprocess.Popen(["sleep", "100"], start_new_session=True)
        """
        with ThreadPoolExecutor(4) as pool:
            outputs = {result.get("stdout") or str(result)
                       for result in pool.map(lambda _: self.python(code), range(8))}
        self.assertEqual(outputs, {"['.home', '.tmp', 'out', 'script.py'] [] [] 2\n"})


if __name__ == "__main__":
    unittest.main()
