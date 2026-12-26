"""MATE of the release commit, on the copy: its files from git, an environment of its own."""

import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
from typing import Dict, List

import httpx

from .postgres import free_port

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
# What the server may take from the shell it is started in. Nothing else of it, and no .env:
# the copy must not reach what production reaches (SMTP, webhooks, tracing, storage).
KEPT_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "VIRTUAL_ENV", "SYSTEMROOT")
NOT_A_PAGE = {"/dashboard/workroom/canvas"}  # the sandboxed frame of the Work Room's canvas


def server_env(database: Dict[str, str], model_keys: Dict[str, str], *, username: str, password: str,
               adk_port: int, url: str) -> Dict[str, str]:
    """The environment of the checked server: the copy's database, model keys and nothing else."""
    from cryptography.fernet import Fernet
    env = {k: v for k, v in os.environ.items() if k in KEPT_ENV}
    env.update(database)
    env.update({
        "PYTHON_DOTENV_DISABLED": "1",
        "ADK_HOST": "127.0.0.1", "ADK_PORT": str(adk_port),
        "AUTH_USERNAME": username, "AUTH_PASSWORD": password,
        "SECRET_KEY": secrets.token_urlsafe(32),
        # Throwaway: keys stored with production's MATE_SECRET_KEY read as empty
        "MATE_SECRET_KEY": Fernet.generate_key().decode(),
        "ALLOWED_ORIGINS": url,
        "ALERTS_ENABLED": "false", "WIZARD_CLEANUP_ENABLED": "false", "CLEANUP_USER_ENABLED": "false",
        "LITELLM_LOCAL_MODEL_COST_MAP": "True", "LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS": "True",
    })
    env.update(model_keys)
    return env


def dashboard_pages(tree: str) -> List[str]:
    """Every dashboard page of the tree, as the browser test finds them."""
    with open(os.path.join(tree, "shared/utils/dashboard/dashboard_server.py"), encoding="utf-8") as f:
        routes = re.findall(r'app\.get\("(/dashboard/[^"]+)", response_class=HTMLResponse', f.read())
    return sorted(set(routes) - NOT_A_PAGE)


class Mate:
    def __init__(self, ref: str, workdir: str) -> None:
        self.ref = ref
        self.workdir = workdir
        self.tree = os.path.join(workdir, "mate")
        self.take_ports()
        self.username = "release-check"
        self.password = secrets.token_urlsafe(24)
        self.log = os.path.join(workdir, "server.log")
        self._process = None

    def take_ports(self) -> None:
        self.port = free_port()
        self.adk_port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"

    def unpack(self) -> str:
        """The files of the ref, committed only. Returns the commit."""
        commit = _git("rev-parse", "--verify", f"{self.ref}^{{commit}}").strip()
        archive = os.path.join(self.workdir, "mate.tar")
        with open(archive, "wb") as f:
            subprocess.run(["git", "archive", "--format=tar", commit], cwd=ROOT, check=True, stdout=f)
        with tarfile.open(archive) as tar:
            tar.extractall(self.tree, filter="data")
        os.remove(archive)
        return commit

    def build_sandbox(self) -> None:
        """The release's sandbox, under the name MATE_SANDBOX=docker starts."""
        built = subprocess.run(["docker", "build", "-q", "-t", "mate-sandbox", os.path.join(self.tree, "sandbox")],
                               capture_output=True, text=True)
        if built.returncode != 0:
            raise RuntimeError("The sandbox's image wasn't built:\n" + built.stderr[-3000:])

    def migrate(self, env: Dict[str, str]) -> float:
        """Applies the release's migrations to the copy. Returns how long they took, in seconds."""
        started = time.monotonic()
        result = subprocess.run([sys.executable, "shared/migrate.py", "run"], cwd=self.tree, env=env,
                                capture_output=True, text=True)
        took = time.monotonic() - started
        with open(os.path.join(self.workdir, "migrate.log"), "w", encoding="utf-8") as f:
            f.write(result.stdout + result.stderr)
        if result.returncode != 0:
            raise RuntimeError("Migrations failed:\n" + (result.stdout + result.stderr)[-3000:])
        return took

    def start(self, env: Dict[str, str]) -> None:
        with open(self.log, "a", encoding="utf-8") as log:  # both runtimes' starts in one file
            # A session of its own: stop() ends the agent server it starts too
            self._process = subprocess.Popen([sys.executable, os.path.join(HERE, "launch.py"), str(self.port)],
                                             cwd=self.tree, env=env, stdout=log, stderr=subprocess.STDOUT,
                                             start_new_session=True)
        deadline = time.time() + 300  # the agent server loads every agent of the copy
        while time.time() < deadline:
            if self._process.poll() is not None:
                break
            try:
                if httpx.get(self.url + "/list-apps", auth=(self.username, self.password), timeout=5).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(1)
        raise RuntimeError("The server did not start:\n" + self.tail())

    def tail(self, chars: int = 3000) -> str:
        try:
            with open(self.log, encoding="utf-8", errors="replace") as f:
                return f.read()[-chars:]
        except OSError:
            return ""

    def restart_on_langgraph(self, env: Dict[str, str]) -> None:
        """The same copy on the other runtime, on new ports: the old ones may still be closing."""
        self.stop()
        self.take_ports()
        self.start({**env, "AGENT_FRAMEWORK": "langgraph", "ADK_PORT": str(self.adk_port), "ALLOWED_ORIGINS": self.url})

    def stop(self) -> None:
        if self._process and self._process.poll() is None:
            try:
                os.killpg(self._process.pid, signal.SIGTERM)
                self._process.wait(timeout=20)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                try:
                    os.killpg(self._process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def new_workdir() -> str:
    return tempfile.mkdtemp(prefix="mate-release-check-")


def remove_workdir(path: str) -> None:
    shutil.rmtree(path, ignore_errors=True)


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout

