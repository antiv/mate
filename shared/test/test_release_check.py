"""The parts of scripts/release_check that need neither Docker nor a dump."""

import os
import struct
import tempfile
import unittest
from unittest.mock import patch

from scripts.release_check.__main__ import model_keys
from scripts.release_check.checks import landed_on_login, reply_text, run_error, sse_events
from scripts.release_check.mate import ROOT, dashboard_pages, server_env
from scripts.release_check.postgres import dump_versions


def _int(value: int) -> bytes:
    return bytes([0]) + struct.pack("<i", value)


def _string(value: str) -> bytes:
    return _int(len(value)) + value.encode()


def _header(minor: int, server: str, pg_dump: str) -> bytes:
    compression = b"\x01" if minor >= 15 else _int(-1)
    return (b"PGDMP" + bytes([1, minor, 0, 4, 8, 1]) + compression + b"".join(_int(n) for n in range(7))
            + _string("postgres") + _string(server) + _string(pg_dump) + b"\0" * 64)


class TestDumpVersions(unittest.TestCase):
    def _versions(self, header: bytes):
        with tempfile.NamedTemporaryFile(suffix=".dump", delete=False) as f:
            f.write(header)
        self.addCleanup(os.remove, f.name)
        return dump_versions(f.name)

    def test_a_dump_of_pg_dump_16_or_newer(self):
        # Archive 1.15 and later store the compression as a byte
        self.assertEqual(self._versions(_header(16, "15.8", "18.4")), ("15.8", "18.4"))

    def test_an_older_dump(self):
        self.assertEqual(self._versions(_header(14, "14.11", "15.6")), ("14.11", "15.6"))

    def test_a_plain_sql_dump_is_refused(self):
        with self.assertRaises(ValueError):
            self._versions(b"--\n-- PostgreSQL database dump\n")


class TestServerEnv(unittest.TestCase):
    def _env(self, **keys):
        return server_env({"DB_TYPE": "postgresql", "DB_PORT": "5433"}, keys, username="release-check",
                          password="pw", adk_port=8101, url="http://127.0.0.1:8100")

    def test_nothing_of_the_shell_but_its_basics(self):
        with patch.dict(os.environ, {"SMTP_HOST": "smtp.example.com", "LANGSMITH_TRACING": "true",
                                     "OPENROUTER_API_KEY": "sk-shell", "PATH": "/usr/bin"}):
            env = self._env()
        self.assertEqual(env["PATH"], "/usr/bin")
        for name in ("SMTP_HOST", "LANGSMITH_TRACING", "OPENROUTER_API_KEY"):
            self.assertNotIn(name, env)
        self.assertEqual(env["PYTHON_DOTENV_DISABLED"], "1")
        self.assertEqual(env["ALERTS_ENABLED"], "false")

    def test_only_the_model_keys_named(self):
        env = self._env(OPENROUTER_API_KEY="sk-named")
        self.assertEqual(env["OPENROUTER_API_KEY"], "sk-named")

    def test_a_secret_key_of_its_own_each_time(self):
        from cryptography.fernet import Fernet
        first, second = self._env()["MATE_SECRET_KEY"], self._env()["MATE_SECRET_KEY"]
        self.assertNotEqual(first, second)
        Fernet(first.encode())  # a valid key

    def test_model_keys_are_named_not_given(self):
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "sk-x"}):
            self.assertEqual(model_keys(["OPENROUTER_API_KEY"]), {"OPENROUTER_API_KEY": "sk-x"})
            with self.assertRaises(SystemExit):
                model_keys(["sk-or-v1-a-key-pasted-by-mistake"])
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(SystemExit):
            model_keys(["OPENROUTER_API_KEY"])


class TestChecks(unittest.TestCase):
    def test_the_pages_are_the_browser_tests(self):
        from shared.test.browser.test_dashboard_in_browser import PAGES
        self.assertEqual(dashboard_pages(ROOT), sorted(PAGES))

    def test_landing_on_login(self):
        self.assertTrue(landed_on_login("http://127.0.0.1:8100/login?next=/dashboard/usage"))
        self.assertTrue(landed_on_login("http://127.0.0.1:8100/login/"))
        self.assertFalse(landed_on_login("http://127.0.0.1:8100/dashboard/login-settings"))

    def test_an_adk_stream(self):
        body = ('data: {"partial": true, "content": {"parts": [{"text": "Hel"}]}}\n\n'
                'data: {"content": {"parts": [{"text": "Hello"}, {"functionCall": {}}]}}\n\n'
                "data: not json\n\ndata: [DONE]\n\n")
        events = sse_events(body)
        self.assertEqual(len(events), 2)
        self.assertEqual(reply_text(events), "Hello")
        self.assertEqual(run_error(events), "")
        self.assertEqual(run_error([{"error": "No key for openrouter"}]), "No key for openrouter")


if __name__ == "__main__":
    unittest.main()
