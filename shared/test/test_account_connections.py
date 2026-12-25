#!/usr/bin/env python3
"""
Where the tokens of people's own accounts are kept (#672, 1.1):
shared/utils/account_connections.py, by itself and under the MCP SDK's OAuthApp, with an
authorization server of the test's own.
"""

import asyncio
import json
import os
import sys
import unittest
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import httpx2
from cryptography.fernet import Fernet
from mcp.client.oauth import (
    AuthContext, AuthorizationFailedError, AuthorizationRequiredError, OAuthApp, StoreKey,
)
from sqlalchemy import text

from shared.utils import account_connections as connections, database_client
from shared.utils.models import AccountConnection, AgentConfig, Project

SERVER = "https://calendar.example.com/mcp"
ISSUER = "https://login.example.com"
CALLBACK = "https://mate.example.com/auth/mcp/{issuer_hash}/callback"


def _db() -> Any:
    return database_client.get_database_client().get_session()


class _Case(unittest.TestCase):

    def setUp(self) -> None:
        key = patch.dict(os.environ, {"MATE_SECRET_KEY": Fernet.generate_key().decode()})
        key.start()
        self.addCleanup(key.stop)
        with _db() as session:
            project = Project(name="account connections", workspace_id=1)
            session.add(project)
            session.flush()
            agents = [AgentConfig(name=f"ac_{n}", type="llm", project_id=project.id) for n in ("one", "two")]
            session.add_all(agents)
            session.commit()
            self.project_id = project.id
            self.agent, self.other_agent = (a.id for a in agents)
        self.addCleanup(self._remove)
        self.store = connections.DatabaseOAuthStore()

    def _remove(self) -> None:
        with _db() as session:
            session.query(AccountConnection).delete()
            session.query(AgentConfig).filter(AgentConfig.project_id == self.project_id).delete()
            session.query(Project).filter(Project.id == self.project_id).delete()
            session.commit()

    def _key(self, user_id: str = "ana", agent: Optional[int] = None, server: str = SERVER) -> StoreKey:
        return StoreKey(kind="tokens", context=AuthContext(
            server_url=server, user_id=user_id, account=connections.account_of(agent or self.agent)))

    def _set(self, key: StoreKey, expected: Optional[str], value: Optional[str], ttl: Optional[int] = None) -> bool:
        return asyncio.run(self.store.compare_and_set(key, expected, value, ttl))

    def _get(self, key: StoreKey) -> Optional[str]:
        return asyncio.run(self.store.get(key))


class TestStore(_Case):

    def test_compare_and_set(self) -> None:
        key = self._key()
        self.assertIsNone(self._get(key))
        self.assertFalse(self._set(key, "one", "two"))
        self.assertTrue(self._set(key, None, "one"))
        self.assertFalse(self._set(key, None, "two"))
        self.assertFalse(self._set(key, "other", "two"))
        self.assertTrue(self._set(key, "one", "two"))
        self.assertEqual(self._get(key), "two")
        self.assertFalse(self._set(key, "one", None))
        self.assertTrue(self._set(key, "two", None))
        self.assertIsNone(self._get(key))

    def test_a_write_loses_to_one_made_after_it_read(self) -> None:
        """The row changes between the read and the write: also to the same value, or
        deleted and made again."""
        key = self._key()
        self._set(key, None, "one")
        read = connections.DatabaseOAuthStore._row

        def then_changed(session: Any, wanted: StoreKey) -> Any:
            row = read(session, wanted)
            session.rollback()
            with patch.object(connections.DatabaseOAuthStore, "_row", staticmethod(read)):
                self.store._compare_and_set(key, "one", None, None)
                self.store._compare_and_set(key, None, "one", None)
            return row
        for value in ("two", None):
            with patch.object(connections.DatabaseOAuthStore, "_row", staticmethod(then_changed)):
                self.assertFalse(self._set(key, "one", value))
            self.assertEqual(self._get(key), "one")

    def test_what_is_whose(self) -> None:
        """Another person, another agent and another address each have their own."""
        keys = [self._key(), self._key("bob"), self._key(agent=self.other_agent), self._key(server=SERVER + "2")]
        for n, key in enumerate(keys):
            self.assertTrue(self._set(key, None, f"value {n}"))
        self.assertEqual([self._get(key) for key in keys], [f"value {n}" for n in range(4)])
        with _db() as session:
            row = session.query(AccountConnection).filter_by(user_id="ana", agent_config_id=self.agent,
                                                              server_url=SERVER).one()
            self.assertEqual((row.workspace_id, row.kind, row.expires_at), (1, "tokens", None))

    def test_the_value_is_encrypted(self) -> None:
        self._set(self._key(), None, "a secret token")
        with _db() as session:
            stored = session.execute(text("SELECT * FROM account_connections")).one()
        self.assertNotIn("a secret token", str(stored))

    def test_without_a_key_nothing_is_stored(self) -> None:
        with patch.dict(os.environ):
            del os.environ["MATE_SECRET_KEY"]
            with self.assertRaises(connections.ConnectionsUnavailable):
                self._set(self._key(), None, "a secret token")
        with _db() as session:
            self.assertEqual(session.query(AccountConnection).count(), 0)

    def test_a_value_of_another_key_counts_as_none(self) -> None:
        key = self._key()
        self._set(key, None, "one")
        with patch.dict(os.environ, {"MATE_SECRET_KEY": Fernet.generate_key().decode()}):
            self.assertIsNone(self._get(key))
            self.assertTrue(self._set(key, None, "two"))
            self.assertEqual(self._get(key), "two")

    def test_an_expired_value(self) -> None:
        pending = StoreKey(kind="pending_authorization", id="state")
        self.assertTrue(self._set(pending, None, "flow", 600))
        self.assertEqual(self._get(pending), "flow")
        with _db() as session:
            session.query(AccountConnection).update({"expires_at": datetime(2020, 1, 1)})
            session.commit()
        self.assertIsNone(self._get(pending))
        self.assertTrue(self._set(pending, None, "again", 600))
        with _db() as session:
            row = session.query(AccountConnection).one()
            self.assertGreater(row.expires_at, connections._now() + timedelta(seconds=500))
            self.assertIsNone(row.user_id)
            session.query(AccountConnection).update({"expires_at": datetime(2020, 1, 1)})
            session.commit()
        self._set(self._key(), None, "tokens")  # a new row removes what has expired
        with _db() as session:
            self.assertEqual([r.kind for r in session.query(AccountConnection)], ["tokens"])

    def test_a_connection_needs_an_agent_that_exists(self) -> None:
        with self.assertRaises(connections.ConnectionsUnavailable):
            self._set(self._key(agent=999_999), None, "tokens")
        for account in (None, "work", "agent-", f"agent-{self.agent}x"):
            key = StoreKey(kind="tokens", context=AuthContext(server_url=SERVER, user_id="ana", account=account))
            with self.assertRaises(ValueError, msg=account):
                self._set(key, None, "tokens")


class _Login:
    """An authorization server, and the MCP server's metadata that names it."""

    def __init__(self) -> None:
        self.registered: List[Dict[str, Any]] = []
        self.refreshed = 0
        self.users: Dict[str, str] = {}  # code or refresh token -> whose
        self.asked: List[str] = []

    async def __call__(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        self.asked.append(path)
        if request.url.host == "calendar.example.com":
            if "oauth-protected-resource" in path:
                return httpx2.Response(200, json={"resource": SERVER, "authorization_servers": [ISSUER]})
            return httpx2.Response(401)
        if "oauth-authorization-server" in path or "openid-configuration" in path:
            return httpx2.Response(200, json={
                "issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/authorize",
                "token_endpoint": f"{ISSUER}/token", "registration_endpoint": f"{ISSUER}/register",
                "response_types_supported": ["code"], "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["none"],
                "authorization_response_iss_parameter_supported": True})
        if path == "/register":
            self.registered.append(json.loads(request.content))
            return httpx2.Response(201, json={**self.registered[-1], "client_id": f"c{len(self.registered)}",
                                              "token_endpoint_auth_method": "none"})
        if path == "/token":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            if form["grant_type"] == "refresh_token":
                self.refreshed += 1
                await asyncio.sleep(0.05)
            who = self.users.pop(form.get("code") or form.get("refresh_token"), None)
            if who is None:  # each code and refresh token works once
                return httpx2.Response(400, json={"error": "invalid_grant"})
            self.users[f"refresh-{who}-{self.refreshed}"] = who
            return httpx2.Response(200, json={"access_token": f"access-{who}-{self.refreshed}",
                                              "refresh_token": f"refresh-{who}-{self.refreshed}",
                                              "token_type": "Bearer", "expires_in": 3600})
        return httpx2.Response(404)


class TestWithTheSdk(_Case):

    def setUp(self) -> None:
        super().setUp()
        self.login = _Login()

    def _app(self) -> OAuthApp:
        """A new one each time, as in another process."""
        return OAuthApp("MATE", store=connections.DatabaseOAuthStore(), redirect_uri=CALLBACK,
                        http_client_factory=lambda: httpx2.AsyncClient(transport=httpx2.MockTransport(self.login)))

    def _auth(self, user_id: str = "ana", agent: Optional[int] = None) -> Any:
        return self._app().auth(SERVER, user_id=user_id, account=connections.account_of(agent or self.agent))

    async def _callback(self, user_id: str) -> str:
        """Starts a sign-in and answers it as the service does; the address the browser goes to."""
        request = await self._auth(user_id).start_authorization(session_id=f"browser-{user_id}")
        query = {k: v[0] for k, v in parse_qs(urlsplit(request.url).query).items()}
        self.login.users[f"code-{user_id}"] = user_id
        return str(httpx2.URL(query["redirect_uri"], params={
            "code": f"code-{user_id}", "state": query["state"], "iss": ISSUER}))

    async def _connect(self, user_id: str) -> None:
        await self._app().finish_authorization(await self._callback(user_id), user_id=user_id,
                                               session_id=f"browser-{user_id}")

    def test_two_people(self) -> None:
        async def run() -> None:
            await self._connect("ana")
            await self._connect("bob")
            for who in ("ana", "bob"):
                self.assertEqual(await self._auth(who).get_access_token(), f"access-{who}-0")
            with self.assertRaises(AuthorizationRequiredError):
                await self._auth("eve").get_access_token()
            with self.assertRaises(AuthorizationRequiredError):
                await self._auth("ana", self.other_agent).get_access_token()
        asyncio.run(run())

    def test_somebody_else_s_browser_cannot_finish_a_sign_in(self) -> None:
        async def run() -> None:
            for user_id, session_id in (("bob", "browser-ana"), ("ana", "browser-bob")):
                callback = await self._callback("ana")
                with self.assertRaises(AuthorizationFailedError):
                    await self._app().finish_authorization(callback, user_id=user_id, session_id=session_id)
            with self.assertRaises(AuthorizationRequiredError):
                await self._auth("ana").get_access_token()
        asyncio.run(run())

    def test_an_expired_token_is_refreshed_once(self) -> None:
        """Eight calls at once, each with an app of its own: a second use of the refresh token
        would be refused, and some services end the sign-in for it."""
        async def run() -> List[str]:
            await self._connect("ana")
            old = await self._auth().get_access_token()
            return list(await asyncio.gather(*(
                self._auth().get_access_token(rejected_token=old) for _ in range(8))))
        self.assertEqual(set(asyncio.run(run())), {"access-ana-1"})
        self.assertEqual(self.login.refreshed, 1)

    def test_deleting(self) -> None:
        async def run() -> None:
            await self._connect("ana")
            await self._auth().delete_tokens(revoke=False)
            with self.assertRaises(AuthorizationRequiredError):
                await self._auth().get_access_token()
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
