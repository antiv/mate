"""
Test package for MATE.

The tests run on a database of their own, never on the one .env configures.
Importing shared.utils builds the agent manager, which connects to the configured
database and applies every pending migration to it; and tests that do not patch
the database client write audit entries, responses and users into it. So, before
any test module is imported:

- .env is not loaded (PYTHON_DOTENV_DISABLED), as in CI, where there is none: a
  developer's settings (rate limits, MATE_ENV, provider keys) do not change what
  the tests see;
- the database is a SQLite file in a temporary directory, removed at exit;
- importing auth_server starts no scheduler (TRIGGER_RUNNER_ENABLED). Its jobs would
  run every minute in a thread of their own, on the database client a test has
  patched in at that moment: on a test's single-connection SQLite (StaticPool), a
  job closing its session rolls back what the test was writing.

A test that makes an agent's folder makes it in a temporary project root
(patch dashboard_server.project_root). One that wrote into the repository's
agents/ would leave a folder there, and a later run would find the name taken. So
discover runs AgentsFolderUntouched last, which fails on a folder that appeared in
agents/ during the run.

This module only runs when the tests are loaded as the shared.test package:
python -m unittest discover -s shared/test -t . -p "test_*.py"
"""

import atexit
import os
import shutil
import tempfile
import unittest

_tmp = tempfile.mkdtemp(prefix="mate-test-")
atexit.register(shutil.rmtree, _tmp, ignore_errors=True)

os.environ["PYTHON_DOTENV_DISABLED"] = "1"
os.environ["DB_TYPE"] = "sqlite"
os.environ["DB_PATH"] = os.path.join(_tmp, "mate.db")
os.environ["TRIGGER_RUNNER_ENABLED"] = "false"

_AGENTS = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "agents")


def _agent_folders() -> set:
    return set(os.listdir(_AGENTS)) if os.path.isdir(_AGENTS) else set()


_AGENTS_BEFORE = _agent_folders()


def load_tests(loader: unittest.TestLoader, standard_tests: unittest.TestSuite,
               pattern: str) -> unittest.TestSuite:
    """The package's tests as discover finds them, then AgentsFolderUntouched. It is made
    here rather than at module level, where the loader would also run it first."""

    class AgentsFolderUntouched(unittest.TestCase):
        """Runs after every other test: none of them left a folder in agents/."""

        def test_no_test_left_a_folder_in_agents(self):
            left = sorted(_agent_folders() - _AGENTS_BEFORE)
            self.assertFalse(left, "A test wrote into the repository's agents/; patch "
                                   f"dashboard_server.project_root with a temporary folder. Left: {left}")

    standard_tests.addTests(loader.discover(start_dir=os.path.dirname(__file__), pattern=pattern))
    standard_tests.addTest(AgentsFolderUntouched("test_no_test_left_a_folder_in_agents"))
    return standard_tests
