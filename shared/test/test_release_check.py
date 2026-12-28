"""The parts of scripts/release_check that need neither Docker nor a dump."""

import base64
import hashlib
import json
import os
import struct
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit
from unittest.mock import MagicMock, patch

import httpx

from scripts.release_check.__main__ import model_keys
from scripts.release_check.account_service import AccountService
from scripts.release_check.checks import landed_on_login, reply_text, run_error, sse_events
from scripts.release_check.mate import ROOT, dashboard_pages, server_env
from scripts.release_check.own_agents import (ACCOUNT_AGENT, CODER_AGENT, HELPER_AGENT, OwnAgents, calls,
                                              pdf_with, red_square)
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


class TestOwnAgents(unittest.TestCase):
    def setUp(self):
        self.sql = []
        self.agents = OwnAgents(lambda sql: self.sql.append(sql) or "7", "openai/it's", "openai/gpt-image-1")

    def _with(self, *events):
        self.agents._run = lambda *parts, **_: list(events)
        return self.agents

    @staticmethod
    def _event(author="release_check_root", **part):
        return {"author": author, "content": {"parts": [part]}}

    def test_the_agents_in_the_copy(self):
        self.agents.add()
        _, block, root, helper, coder, account = self.sql
        self.assertIn(self.agents.note, block)
        self.assertIn("'openai/it''s'", root)
        self.assertIn('"image_editing": {"model": "openai/gpt-image-1"}', root)
        self.assertNotIn(self.agents.password, root)
        self.assertIn(self.agents.password, helper)
        # The app key's agent runs no code, and the one that does isn't offered as a model
        self.assertNotIn("code_executor", root)
        self.assertIn(CODER_AGENT, coder)
        self.assertIn('{"code_executor": true}', coder)
        self.assertIn("'llm', false, false, false", coder)
        self.assertIn(ACCOUNT_AGENT, account)
        self.assertIn(f'{{"url": "{self.agents.service.url}/mcp", "auth": {{"type": "oauth"}}}}', account)
        self.assertNotIn("mcpServers", root + helper + coder)

    def test_a_tool_counts_only_when_it_ran_and_its_result_was_told(self):
        ran = self._event(functionResponse={"name": "get_shared_block", "response": {}})
        told = self._event(text=self.agents.note)
        self.assertEqual(self._with(ran, told)._tool(), "")
        self.assertIn("wasn't called", self._with(told)._tool())
        self.assertIn("hasn't the tool's result", self._with(ran, self._event(text="done"))._tool())

    def test_a_hand_off_is_answered_by_the_sub_agent(self):
        handed = self._event(functionCall={"name": "transfer_to_agent", "args": {"agent_name": HELPER_AGENT}})
        self.assertEqual(self._with(handed, self._event(HELPER_AGENT, text=self.agents.password))._hand_off(), "")
        self.assertIn("didn't answer", self._with(handed, self._event(text=self.agents.password))._hand_off())
        self.assertIn("no hand-off", self._with(self._event(text="No"))._hand_off())

    def test_code_counts_by_the_file_it_leaves(self):
        ran = self._event(functionResponse={"name": "execute_python_code", "response": {"files": ["digest.txt"]}})
        self.agents.session, self.agents.http = "s1", MagicMock()
        data = base64.urlsafe_b64encode(hashlib.sha256(b"word").hexdigest().encode()).decode()
        self.agents.http.get.return_value = MagicMock(status_code=200, json=lambda: {"inlineData": {"data": data}})
        with patch("scripts.release_check.own_agents.secrets.token_hex", return_value="word"):
            self.assertEqual(self._with(ran)._code(), "")
        self.assertIn("not the digest", self._with(ran)._code())
        self.assertIn("no code was run", self._with(self._event(text="Done"))._code())
        failed = {"status": "error", "error_message": "The sandbox isn't running."}
        self.assertIn("isn't running", self._with(self._event(functionResponse={
            "name": "execute_python_code", "response": failed}))._code())

    def test_an_account_nobody_was_asked_to_connect(self):
        self.agents.http = httpx.Client(base_url="http://mate.test")
        with patch("scripts.release_check.own_agents.httpx.Client"):
            self.assertIn("wasn't asked", self._with(self._event(text="Nothing today"))._account("admin", "pw"))

    def test_an_edit_s_error_is_told_on_both_runtimes(self):
        failed = {"success": False, "error": "no key"}
        for response in (failed, {"result": json.dumps(failed)}):
            events = [self._event(functionResponse={"name": "edit_image", "response": response})]
            self.assertEqual(calls(events, "functionResponse"), [("edit_image", failed)])
            self.assertEqual(self._with(*events)._edit_image(), "no key")

    def test_the_files_it_sends(self):
        from shared.utils import pdf_text
        self.assertEqual(pdf_text.pdf_text(pdf_with("Number 12")), "Number 12")
        self.assertTrue(red_square().startswith(b"\x89PNG"))


class TestAccountService(unittest.TestCase):
    def setUp(self):
        self.service = AccountService()
        self.service.start()
        self.addCleanup(self.service.stop)
        self.http = httpx.Client(base_url=self.service.url, trust_env=False)
        self.addCleanup(self.http.close)

    def _token(self, verifier: str) -> httpx.Response:
        challenge = base64.urlsafe_b64encode(hashlib.sha256(b"right").digest()).decode().rstrip("=")
        sent = self.http.get("/authorize", params={"redirect_uri": "http://mate.test/back", "state": "s",
                                                   "code_challenge": challenge})
        answer = parse_qs(urlsplit(sent.headers["location"]).query)
        self.assertEqual((answer["state"], answer["iss"]), (["s"], [self.service.url]))
        return self.http.post("/token", data={"code": answer["code"][0], "code_verifier": verifier})

    def test_its_tools_need_a_token_that_still_works(self):
        refused = self.http.post("/mcp", json={})
        self.assertEqual(refused.status_code, 401)
        self.assertIn("/.well-known/oauth-protected-resource", refused.headers["www-authenticate"])
        self.assertEqual(self._token("wrong").status_code, 400)
        token = self._token("right").json()["access_token"]
        signed_in = {"Authorization": f"Bearer {token}"}
        self.assertNotEqual(self.http.post("/mcp", json={}, headers=signed_in).status_code, 401)
        self.http.post("/revoke", data={"token": token})
        self.assertEqual(self.http.post("/mcp", json={}, headers=signed_in).status_code, 401)


if __name__ == "__main__":
    unittest.main()
