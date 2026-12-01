#!/usr/bin/env python3
"""
Tests that the documented migration CLI actually runs.

`shared/migrate.py` imported its dependency relatively (`from .utils...`) while
being invoked as a script, so `python shared/migrate.py run` — the form
documented in CLAUDE.md, README.md and CONTRIBUTING.md — died on ImportError
before reaching any command. The `sys.path.append(parent)` already at the top of
the file shows script invocation was the intent all along.

Invoked with no arguments the CLI prints usage and exits before constructing
MigrationSystem, so these tests never touch a database.
"""

import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

REPO_ROOT = Path(__file__).resolve().parents[2]


class TestMigrateCLIIsRunnable(unittest.TestCase):

    def _run(self, args):
        return subprocess.run(
            [sys.executable] + args,
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=60,
        )

    def test_documented_script_invocation_reaches_the_cli(self):
        # The form in CLAUDE.md / README.md / CONTRIBUTING.md.
        result = self._run(["shared/migrate.py"])
        self.assertNotIn("ImportError", result.stderr)
        self.assertNotIn("attempted relative import", result.stderr)
        self.assertIn("Usage: python migrate.py", result.stdout)

    def test_module_invocation_still_works(self):
        # The workaround people reach for; it must not regress.
        result = self._run(["-m", "shared.migrate"])
        self.assertNotIn("ImportError", result.stderr)
        self.assertIn("Usage: python migrate.py", result.stdout)

    def test_the_commands_the_docs_promise_are_all_recognised(self):
        usage = self._run(["shared/migrate.py"]).stdout
        for command in ("run", "status", "create"):
            self.assertIn(command, usage)

    def test_rollback_explains_there_is_none(self):
        # It used to report a failure for every migration, since none had a rollback
        # file (#156). It now says what to do instead.
        result = self._run(["shared/migrate.py", "rollback", "001"])
        self.assertEqual(result.returncode, 1)
        self.assertIn("There is no rollback", result.stdout)
        self.assertIn("new one that reverses it", result.stdout)


class TestStatusOnlyReads(unittest.TestCase):
    """`status` applied every pending migration: importing shared.utils made the agent
    manager, whose database client migrates on connect."""

    def _run(self, command: str, db_path: str) -> subprocess.CompletedProcess:
        env = {**os.environ, "DB_TYPE": "sqlite", "DB_PATH": db_path}
        return subprocess.run([sys.executable, "shared/migrate.py", command], cwd=REPO_ROOT,
                              env=env, capture_output=True, text=True, timeout=120)

    def test_status_lists_pending_migrations_and_leaves_them(self) -> None:
        import sqlite3
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "status.db")
            before = self._run("status", db_path)
            self.assertEqual(before.returncode, 0, before.stderr[-2000:])
            self.assertIn("Applied migrations: 0", before.stdout)
            self.assertNotIn("Pending migrations: 0", before.stdout)
            if os.path.exists(db_path):
                with sqlite3.connect(db_path) as conn:
                    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                self.assertNotIn("agents_config", tables)

            self.assertEqual(self._run("run", db_path).returncode, 0)
            after = self._run("status", db_path)
            self.assertIn("Pending migrations: 0", after.stdout)


if __name__ == "__main__":
    unittest.main()
