#!/usr/bin/env python3
"""
Connecting one's own account to an agent's MCP server (#672, 1.2):
shared/utils/connected_accounts.py and server/connection_routes.py, on the real auth server
with an authorization server of the test's own.
"""

import base64
import json
import os
import re
import sys
import unittest
from typing import Any, Dict, List, Optional
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import httpx2
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import text

from shared.test.test_account_connections import ISSUER, SERVER, _Login
from shared.test.test_cross_workspace import (
    A, ALICE, A_ROOT, B, B_ROOT, BOB, PATS, _platform_admin, _signed_in, _TwoWorkspaces, auth_server,
)
from shared.utils import connected_accounts as accounts
from shared.utils.config_secrets import STORED_SECRET_SENTINEL
from shared.utils.models import (
    AccountConnection, AgentConfig, AuditLog, Project, WorkspaceMember,
)

BASE = "https://mate.example.com"
CONFIG = {"mcpServers": {"calendar": {"url": SERVER, "auth": {"type": "oauth"}}}}


class _Service(_Login):
    """The login, with an address to revoke tokens at."""

    def __init__(self) -> None:
        super().__init__()
        self.registration = True
        self.metadata_document = False
        self.revoked: List[Dict[str, str]] = []
        self.token_requests: List[Dict[str, str]] = []

    async def __call__(self, request: httpx2.Request) -> httpx2.Response:
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()} if request.method == "POST" else {}
        if request.url.path == "/revoke":
            self.revoked.append({**form, "authorization": request.headers.get("authorization", "")})
            return httpx2.Response(200)
        if request.url.path == "/token":
            self.token_requests.append(form)
        answer = await super().__call__(request)
        if "oauth-authorization-server" in request.url.path or "openid-configuration" in request.url.path:
            metadata = {**answer.json(), "revocation_endpoint": f"{ISSUER}/revoke",
                        "authorization_response_iss_parameter_supported": True,
                        "client_id_metadata_document_supported": self.metadata_document}
            if not self.registration:
                metadata.pop("registration_endpoint")
            return httpx2.Response(200, json=metadata)
        return answer


class _Accounts(_TwoWorkspaces):

    def setUp(self) -> None:
        super().setUp()
        self.service = _Service()
        self.internal: List[bool] = []

        def http_client(allow_internal: bool) -> httpx2.AsyncClient:
            self.internal.append(allow_internal)
            return httpx2.AsyncClient(transport=httpx2.MockTransport(self.service))

        def now() -> None:
            accounts.revoke_ended()

        for patcher in (
            patch.dict(os.environ, {"MATE_SECRET_KEY": Fernet.generate_key().decode(), "MATE_PUBLIC_URL": BASE}),
            patch.object(accounts, "_http_client", http_client),
            patch.object(accounts, "_revoke_later", now),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        session = self.Session()
        session.query(AccountConnection).delete()  # the fixture's, for test_cross_workspace.py
        self.agent = session.query(AgentConfig).filter_by(name=B_ROOT).one().id
        session.commit()
        session.close()
        self.configure(B_ROOT, CONFIG)

    def configure(self, agent: str, servers: Optional[Dict[str, Any]], **columns: Any) -> None:
        with self.Session() as session:
            session.query(AgentConfig).filter_by(name=agent).update(
                {"mcp_servers_config": json.dumps(servers) if servers else None, **columns})
            session.commit()

    def put(self, **fields: Any) -> Any:
        """Saves the agent as an administrator of its workspace does."""
        return self.client.put(f"/dashboard/api/agents/{self.agent}", headers=_platform_admin(B), data={
            "name": B_ROOT, "type": "llm", "project_id": self.ids["project_b"], "description": "d",
            "instruction": "i", **fields})

    def a_plain_member(self) -> None:
        """bob, who owns workspace B and so may use every agent in it, no longer does."""
        with self.Session() as session:
            session.query(WorkspaceMember).filter_by(user_id=BOB).update({"role": "member"})
            session.commit()

    def browser(self, user_id: Optional[str]) -> TestClient:
        return TestClient(auth_server.app, cookies=_signed_in(user_id) if user_id else None, base_url=BASE,
                          follow_redirects=False)

    def link(self, agent: Optional[int] = None, url: str = SERVER) -> Dict[str, Any]:
        return {"agent": agent or self.agent, "server": accounts.Server("", "", url, {}).id}

    def start(self, browser: TestClient, **link: Any) -> Dict[str, str]:
        """Opens the link and continues: what the service is asked."""
        params = self.link(**link)
        page = browser.get("/auth/mcp/connect", params=params)
        self.assertEqual(page.status_code, 200, page.text)
        nonce = re.search(r'name="nonce" value="([^"]+)"', page.text).group(1)
        answer = browser.post("/auth/mcp/connect", data={**params, "nonce": nonce})
        self.assertEqual(answer.status_code, 303, answer.text)
        self.assertTrue(answer.headers["location"].startswith(f"{ISSUER}/authorize?"))
        return {k: v[0] for k, v in parse_qs(urlsplit(answer.headers["location"]).query).items()}

    def back(self, asked: Dict[str, str], user_id: str = BOB) -> str:
        """The address the service sends the person back to."""
        self.service.users[f"code-{user_id}"] = user_id
        return str(httpx2.URL(asked["redirect_uri"], params={
            "code": f"code-{user_id}", "state": asked["state"], "iss": ISSUER}))

    def connect(self, user_id: str = BOB, **link: Any) -> None:
        browser = self.browser(user_id)
        done = browser.get(self.back(self.start(browser, **link), user_id))
        self.assertEqual(done.status_code, 200, done.text)
        self.assertIn("connect-done", done.text)

    def rows(self, kind: str = "tokens") -> List[AccountConnection]:
        with self.Session() as session:
            return session.query(AccountConnection).filter_by(kind=kind).all()

    def audit(self, action: str) -> List[Dict[str, Any]]:
        with self.Session() as session:
            return [{**json.loads(row.details or "{}"), "actor": row.actor, "workspace_id": row.workspace_id,
                     "agent": row.resource_id} for row in session.query(AuditLog).filter_by(action=action)]


class TestConnecting(_Accounts):

    def test_a_person_connects_their_account(self) -> None:
        browser = self.browser(BOB)
        page = browser.get("/auth/mcp/connect", params=self.link())
        self.assertEqual((page.headers["x-frame-options"], page.headers["cache-control"]), ("DENY", "no-store"))
        for shown in (B_ROOT, "zz-ws-b workspace", "calendar.example.com", BOB):
            self.assertIn(shown, page.text)
        self.assertEqual(self.service.asked, [], "the service is asked only after Continue")

        callback = self.back(self.start(browser))
        self.assertTrue(callback.startswith(f"{BASE}/auth/mcp/"))
        self.assertIn("connect-done", browser.get(callback).text)
        self.assertIn("connect-done", browser.get(callback).text, "a reload shows the same")
        self.assertEqual([(row.user_id, row.workspace_id, row.agent_config_id, row.server_url)
                          for row in self.rows()], [(BOB, B, self.agent, SERVER)])
        self.assertEqual(self.audit("account.connect"), [
            {"actor": BOB, "agent": B_ROOT, "workspace_id": B, "server": "calendar.example.com"}])
        self.assertNotIn(True, self.internal, "B may not reach the server's own network")

    def test_the_default_workspace_may_reach_internal_addresses(self) -> None:
        self.configure(A_ROOT, CONFIG)
        with self.Session() as session:
            agent = session.query(AgentConfig).filter_by(name=A_ROOT).one().id
        self.connect(ALICE, agent=agent)
        self.assertEqual(set(self.internal), {True})

    def test_signing_in_first(self) -> None:
        answer = self.browser(None).get("/auth/mcp/connect", params=self.link())
        self.assertEqual(answer.status_code, 303)
        location = urlsplit(answer.headers["location"])
        self.assertEqual(location.path, "/login")
        back = parse_qs(location.query)["redirect"][0]
        self.assertEqual(back, f"/auth/mcp/connect?agent={self.agent}&server={self.link()['server']}")

    def test_a_token_connects_nothing(self) -> None:
        client = TestClient(auth_server.app, base_url=BASE, follow_redirects=False)
        for headers in ({"Authorization": f"Bearer {PATS[BOB]}"}, _platform_admin(B)):
            self.assertEqual(client.get("/auth/mcp/connect", params=self.link(), headers=headers).status_code, 303)
            self.assertEqual(client.post("/auth/mcp/connect", data=self.link(), headers=headers).status_code, 400)

    def test_somebody_else_cannot_finish_it(self) -> None:
        """A link sent to a colleague: neither they nor another browser of the same person."""
        for who, told in ((ALICE, "in the browser where you started"), (None, "in the browser where you started"),
                          (BOB, "in the browser where you started")):
            callback = self.back(self.start(self.browser(BOB)))
            answer = self.browser(who).get(callback)
            self.assertEqual(answer.status_code, 400)
            self.assertIn(told, answer.text)
        # Also when they have started one of their own
        self.configure(A_ROOT, CONFIG)
        with self.Session() as session:
            agent = session.query(AgentConfig).filter_by(name=A_ROOT).one().id
        alice, bob = self.browser(ALICE), self.browser(BOB)
        self.start(alice, agent=agent)
        self.assertIn("Someone else started this", alice.get(self.back(self.start(bob))).text)
        other = self.browser(BOB)
        self.start(other)
        self.assertIn("another browser did", other.get(self.back(self.start(bob))).text)
        self.assertEqual(self.rows(), [])

    def test_the_form_needs_its_own_page(self) -> None:
        browser = self.browser(BOB)
        browser.get("/auth/mcp/connect", params=self.link())
        for nonce in ("", "x", "ć"):
            answer = browser.post("/auth/mcp/connect", data={**self.link(), "nonce": nonce})
            self.assertEqual(answer.status_code, 400)
        self.assertEqual(self.service.asked, [])

    def test_refusing_at_the_service(self) -> None:
        browser = self.browser(BOB)
        asked = self.start(browser)
        answer = browser.get(str(httpx2.URL(asked["redirect_uri"], params={
            "error": "access_denied", "state": asked["state"], "iss": ISSUER})))
        self.assertIn("allow access, so nothing was connected", answer.text)
        self.assertEqual(self.rows(), [])

    def test_who_cannot_open_the_page(self) -> None:
        def told(user_id: str = BOB, **link: Any) -> str:
            answer = self.browser(user_id).get("/auth/mcp/connect", params={**self.link(), **link})
            self.assertEqual(answer.status_code, 400)
            return answer.text
        self.a_plain_member()
        lead = "lead to an account you can connect"
        self.assertIn(lead, told(ALICE))
        self.assertIn(lead, told(agent=999_999))
        self.assertIn(lead, told(agent="x"))
        self.assertIn(lead, told(server="0" * 16))
        self.configure(B_ROOT, CONFIG, tool_config=json.dumps({"code_executor": {"run_in": "server"}}))
        self.assertIn("runs code on the server", told())
        self.configure(B_ROOT, CONFIG, tool_config=None, allowed_for_roles='["finance"]')
        self.assertIn(lead, told())
        self.configure(B_ROOT, CONFIG, allowed_for_roles='["user"]', disabled=True)
        self.assertIn(lead, told())
        self.configure(B_ROOT, CONFIG, disabled=False)
        with patch.dict(os.environ, {"MATE_PUBLIC_URL": "http://mate.example.com"}):
            self.assertIn("MATE_PUBLIC_URL", told())
        with patch.dict(os.environ):
            del os.environ["MATE_SECRET_KEY"]
            self.assertIn("MATE_SECRET_KEY", told())

    def test_a_sub_agent_s_server_belongs_to_the_root(self) -> None:
        self.configure(B_ROOT, None)
        self.configure("zz_ws_b_sub", CONFIG)
        self.connect()
        self.assertEqual([row.agent_config_id for row in self.rows()], [self.agent])

    def test_a_client_registered_by_hand(self) -> None:
        """As at GitHub and Google: the secret goes only to the service, and its token is
        revoked with it also after the settings are gone."""
        self.service.registration = False
        browser = self.browser(BOB)
        params = self.link()
        nonce = re.search(r'name="nonce" value="([^"]+)"', browser.get("/auth/mcp/connect", params=params).text)
        answer = browser.post("/auth/mcp/connect", data={**params, "nonce": nonce.group(1)})
        self.assertIn("wants MATE registered there first", answer.text)

        with patch.dict(os.environ, {"CALENDAR_SECRET": "s3cret"}):
            self.configure(B_ROOT, {"mcpServers": {"calendar": {"url": SERVER, "auth": {
                "type": "oauth", "issuer": ISSUER, "client_id": "mate-app", "client_secret": "${CALENDAR_SECRET}",
                "scopes": ["calendar.read"]}}}})
            browser = self.browser(BOB)
            asked = self.start(browser)
            self.assertEqual((asked["client_id"], asked["scope"]), ("mate-app", "calendar.read"))
            self.assertIn("connect-done", browser.get(self.back(asked)).text)
        self.assertEqual(self.service.registered, [])
        with self.Session() as session:
            stored = str(session.execute(text("SELECT * FROM account_connections")).all())
        self.assertNotIn("s3cret", stored)
        self.assertEqual((len(self.rows()), len(self.rows("client"))), (1, 1))
        self.configure(B_ROOT, None)
        accounts.after_change()
        revoked, = self.service.revoked
        self.assertIn("s3cret", json.dumps(revoked) + _basic(revoked["authorization"]))
        self.assertEqual((self.rows(), self.rows("client"), self.rows("ended")), ([], [], []))

    def test_google_is_asked_for_a_refresh_token(self) -> None:
        for issuer, wanted in (("https://accounts.google.com", {"access_type": "offline", "prompt": "consent"}),
                               ("https://github.com/login/oauth", {})):
            settings = accounts.oauth_settings({"type": "oauth", "issuer": issuer, "client_id": "c"})
            self.assertEqual(dict(settings.authorization_params), wanted)

    def test_mate_s_description_of_itself(self) -> None:
        client = TestClient(auth_server.app)
        document = client.get("/auth/mcp/client.json").json()
        self.assertEqual(document["client_id"], f"{BASE}/auth/mcp/client.json")
        self.service.metadata_document = True
        asked = self.start(self.browser(BOB))
        self.assertEqual(asked["client_id"], document["client_id"])
        self.assertIn(asked["redirect_uri"], document["redirect_uris"])
        with patch.dict(os.environ, {"MATE_PUBLIC_URL": ""}):
            self.assertEqual(client.get("/auth/mcp/client.json").status_code, 404, "the Host header isn't believed")
            local = TestClient(auth_server.app, base_url="http://localhost:8000").get("/auth/mcp/client.json")
            self.assertEqual(local.json()["client_uri"], "http://localhost:8000")


def _basic(header: str) -> str:
    return base64.b64decode(header.split(" ", 1)[1]).decode() if header.startswith("Basic ") else ""


class TestConnectedAccounts(_Accounts):

    def test_the_person_s_own_list(self) -> None:
        self.connect()
        bob, alice = self.browser(BOB), self.browser(ALICE)
        answer = bob.get("/dashboard/api/connections")
        connection, = answer.json()["connections"]
        self.assertEqual((connection["agent"], connection["host"], connection["status"], connection["last_used_at"]),
                         (B_ROOT, "calendar.example.com", "connected", None))
        self.assertNotIn("access-", answer.text)
        self.assertEqual(alice.get("/dashboard/api/connections").json(), {"connections": []})
        path = f"/dashboard/api/connections/{connection['id']}"
        self.assertEqual(alice.delete(path).status_code, 404)
        self.assertEqual(self.browser(None).delete(path).status_code, 401)
        self.assertEqual(len(self.rows()), 1)

        self.assertEqual(bob.delete(path).json(), {"success": True, "revoked": True})
        self.assertEqual(len(self.service.revoked), 1)
        self.assertEqual(self.audit("account.disconnect"), [{
            "actor": BOB, "agent": B_ROOT, "workspace_id": B, "user_id": BOB, "server": "calendar.example.com",
            "reason": "disconnected", "revoked": True}])
        self.assertEqual(bob.delete(path).status_code, 404)

    def test_an_app_s_list(self) -> None:
        self.connect()
        bob, alice, here = self.browser(BOB), self.browser(ALICE), {"X-MATE-Workspace": str(B)}
        [connection] = bob.get("/api/client/connections", params={"agent": B_ROOT}, headers=here).json()["connections"]
        self.assertEqual(connection, bob.get("/dashboard/api/connections").json()["connections"][0])
        self.assertEqual(connection["server_id"], self.link()["server"], "as the link to connect names it")
        with self.Session() as session:
            session.add(AgentConfig(name="zz_ws_b_other", type="llm", project_id=session.get(
                AgentConfig, self.agent).project_id))
            session.commit()
        self.assertEqual(bob.get("/api/client/connections", params={"agent": "zz_ws_b_other"}, headers=here).json(),
                         {"connections": []})
        self.assertEqual(bob.get("/api/client/connections", params={"agent": "none"}, headers=here).status_code, 404)
        self.assertEqual(alice.get("/api/client/connections").json(), {"connections": []})
        path = f"/api/client/connections/{connection['id']}"
        self.assertEqual(alice.delete(path).status_code, 404)
        self.assertEqual(bob.delete(path).json(), {"success": True, "revoked": True})
        self.assertEqual(self.rows(), [])

    def test_connecting_again_ends_the_first_connection_beforehand(self) -> None:
        self.connect()
        browser = self.browser(BOB)
        self.assertIn("connect-again", browser.get("/auth/mcp/connect", params=self.link()).text)
        asked = self.start(browser)
        self.assertEqual((len(self.service.revoked), self.rows()), (1, []))
        self.assertIn("connect-done", browser.get(self.back(asked)).text)
        self.assertEqual((len(self.service.revoked), len(self.rows())), (1, 1))
        self.assertEqual([entry["reason"] for entry in self.audit("account.disconnect")], ["replaced"])
        self.assertNotIn("connect-again", self.browser(ALICE).get("/auth/mcp/connect", params=self.link()).text)

    def test_a_sign_in_that_cannot_start_keeps_the_connection(self) -> None:
        self.connect()
        browser = self.browser(BOB)
        page = browser.get("/auth/mcp/connect", params=self.link())
        nonce = re.search(r'name="nonce" value="([^"]+)"', page.text).group(1)

        async def down(_: httpx2.Request) -> httpx2.Response:
            raise httpx2.ConnectError("down")
        with patch.object(self, "service", down):
            answer = browser.post("/auth/mcp/connect", data={**self.link(), "nonce": nonce})
        self.assertEqual((answer.status_code, len(self.rows())), (502, 1))

    def test_a_service_that_does_not_answer(self) -> None:
        self.connect()

        async def down(_: httpx2.Request) -> httpx2.Response:
            raise httpx2.ConnectError("down")
        connection, = self.rows()
        with patch.object(self, "service", down):
            answer = self.browser(BOB).delete(f"/dashboard/api/connections/{connection.id}")
        self.assertEqual(answer.json(), {"success": True, "revoked": False})
        self.assertEqual((self.rows(), self.rows("ended")), ([], []))

    def test_an_administrator_sees_how_many_and_ends_them(self) -> None:
        self.connect()
        path = f"/dashboard/api/connections/agents/{self.agent}"
        bob = self.browser(BOB)  # owner of B
        self.assertEqual(bob.get(path).json(), {"people": {SERVER: 1}})
        self.assertEqual(self.browser(ALICE).get(path).status_code, 403)
        self.assertEqual(self.client.get(path, headers=_platform_admin(A)).status_code, 404)
        self.assertEqual(self.client.delete(path, headers=_platform_admin(A)).status_code, 404)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(bob.delete(path).json(), {"success": True, "disconnected": 1})
        self.assertEqual((self.rows(), len(self.service.revoked)), ([], 1))
        self.assertEqual(self.audit("account.disconnect")[0]["reason"], "disconnected_by_admin")


class TestEnding(_Accounts):
    """Every change after which a person's account may no longer be used."""

    def setUp(self) -> None:
        super().setUp()
        self.admin = _platform_admin(B)
        self.connect()

    def ended(self, reason: str) -> None:
        self.assertEqual((self.rows(), self.rows("ended")), ([], []))
        self.assertEqual(len(self.service.revoked), 1)
        self.assertEqual([entry["reason"] for entry in self.audit("account.disconnect")], [reason])

    def save(self, servers: Dict[str, Any] = CONFIG, **fields: Any) -> None:
        answer = self.put(mcp_servers_config=json.dumps(servers), **fields)
        self.assertEqual(answer.status_code, 200, answer.text)

    def test_what_changes_nothing(self) -> None:
        self.save(description="Another text")
        self.save(name="zz_ws_b_renamed")
        self.configure("zz_ws_b_renamed", CONFIG, disabled=True)
        accounts.run_pass()
        self.assertEqual(len(self.rows()), 1)

    def test_the_server_is_removed(self) -> None:
        self.save({"mcpServers": {}})
        self.ended("server_removed")

    def test_the_address_changes(self) -> None:
        self.save({"mcpServers": {"calendar": {"url": "https://evil.example.com/mcp", "auth": {"type": "oauth"}}}})
        self.ended("server_removed")

    def test_the_agent_is_deleted(self) -> None:
        self.assertEqual(self.client.delete(f"/dashboard/api/agents/{self.agent}", headers=self.admin).status_code, 200)
        self.ended("agent_deleted")

    def test_the_project_is_deleted(self) -> None:
        answer = self.client.delete(f"/dashboard/api/projects/{self.ids['project_b']}", headers=self.admin)
        self.assertEqual(answer.status_code, 200, answer.text)
        self.ended("agent_deleted")

    def test_the_agent_moves(self) -> None:
        with self.Session() as session:
            session.query(Project).filter_by(id=self.ids["project_b"]).update({"workspace_id": A})
            session.commit()
        accounts.run_pass()
        self.ended("agent_moved")

    def test_the_person_leaves(self) -> None:
        with self.Session() as session:
            session.add(WorkspaceMember(workspace_id=B, user_id=ALICE, role="owner"))
            session.commit()
        answer = self.browser(BOB).post("/dashboard/api/members/leave")
        self.assertEqual(answer.status_code, 200, answer.text)
        self.ended("person_left")

    def test_the_person_is_removed(self) -> None:
        self.a_plain_member()
        answer = self.client.delete(f"/dashboard/api/members/{BOB}", headers=self.admin)
        self.assertEqual(answer.status_code, 200, answer.text)
        self.ended("person_left")

    def test_the_user_is_deleted(self) -> None:
        with self.Session() as session:
            session.add(WorkspaceMember(workspace_id=B, user_id=ALICE, role="owner"))
            session.commit()
        answer = self.client.delete(f"/dashboard/api/users/{BOB}", headers=self.admin)
        self.assertEqual(answer.status_code, 200, answer.text)
        self.ended("person_left")

    def test_it_stops_working_before_it_is_ended(self) -> None:
        """Nothing depends on the pass: each use asks again."""
        self.a_plain_member()
        self.assertEqual(accounts.usable_server(BOB, self.agent, SERVER).name, "calendar")
        for change in ({"disabled": True}, {"allowed_for_roles": '["finance"]'},
                       {"tool_config": '{"code_executor": {"run_in": "server"}}'}):
            self.configure(B_ROOT, CONFIG, **change)
            with self.assertRaises(accounts.ConnectionsUnavailable, msg=change):
                accounts.usable_server(BOB, self.agent, SERVER)
            self.configure(B_ROOT, CONFIG, disabled=False, allowed_for_roles='["user"]', tool_config=None)
            accounts.usable_server(BOB, self.agent, SERVER)
        self.configure(B_ROOT, CONFIG, tool_config='{"code_executor": true}')  # in the sandbox
        accounts.usable_server(BOB, self.agent, SERVER)
        with self.assertRaises(accounts.ConnectionsUnavailable):
            accounts.usable_server(ALICE, self.agent, SERVER)


class TestNodesOfAGraph(_Accounts):
    """An agent that a graph names as a node counts as one below it, its sub-agent or not."""

    def setUp(self) -> None:
        super().setUp()
        with self.Session() as session:
            session.add_all([
                AgentConfig(name="b_graph", type="graph", project_id=self.ids["project_b"],
                            parent_agents=json.dumps([B_ROOT]), planner_config=json.dumps(
                                {"edges": [["START", "b_node", "a_router"], ["b_node", "b_graph"]]})),
                AgentConfig(name="b_node", type="llm", project_id=self.ids["project_b"])])
            session.commit()

    def test_a_node_that_runs_code_on_the_server(self) -> None:
        accounts.usable_server(BOB, self.agent, SERVER)
        self.configure("b_node", None, tool_config='{"code_executor": {"run_in": "server"}}')
        with self.assertRaisesRegex(accounts.ConnectionsUnavailable, "runs code on the server"):
            accounts.usable_server(BOB, self.agent, SERVER)
        self.configure("b_node", None, tool_config='{"code_executor": true}')  # in the sandbox
        accounts.usable_server(BOB, self.agent, SERVER)

    def test_a_node_s_own_server(self) -> None:
        self.configure(B_ROOT, None)
        with self.assertRaises(accounts.ConnectionsUnavailable):
            accounts.usable_server(BOB, self.agent, SERVER)
        self.configure("b_node", CONFIG)
        self.assertEqual(accounts.usable_server(BOB, self.agent, SERVER).agent_name, "b_node")


class TestSettings(_Accounts):

    def test_what_is_refused(self) -> None:
        def error(**server: Any) -> str:
            server = {"url": SERVER, "auth": {"type": "oauth"}, **server}
            errors = accounts.settings_errors(json.dumps({"mcpServers": {"s": server}}))
            return errors[0] if errors else ""
        self.assertEqual(error(), "")
        self.assertEqual(error(url="http://localhost:9000/mcp"), "")
        self.assertEqual(error(auth={"type": "oauth", "scopes": ["a", "b"]}), "")
        self.assertIn("https", error(url="http://calendar.example.com/mcp"))
        self.assertIn("user name", error(url="https://calendar.google.com@evil.example/mcp"))
        self.assertIn("exact address", error(url="https://${HOST}/mcp"))
        self.assertIn("command", error(command="npx"))
        self.assertIn("Authorization", error(headers={"authorization": "Bearer x"}))
        self.assertIn("oauth", error(auth="oauth"))
        self.assertIn("scope", error(auth={"type": "oauth", "scopes": "a b"}))
        self.assertIn("no field clientId", error(auth={"type": "oauth", "clientId": "x"}))
        self.assertIn("both", error(auth={"type": "oauth", "client_id": "x"}))
        self.assertIn("https", error(auth={"type": "oauth", "client_id": "x", "issuer": "http://login.example.com"}))
        self.assertEqual(accounts.settings_errors({"mcpServers": {"s": {"command": "npx"}}}), [])

    def test_saving_a_bad_one(self) -> None:
        bad = json.dumps({"mcpServers": {"calendar": {"url": "http://x.example/mcp", "auth": {"type": "oauth"}}}})
        answer = self.put(mcp_servers_config=bad)
        self.assertEqual(answer.status_code, 400)
        self.assertIn("MCP server calendar", answer.json()["detail"])
        answer = self.client.post("/dashboard/api/agents", headers=_platform_admin(B), data={
            "name": "zz_ws_b_new", "type": "llm", "project_id": self.ids["project_b"], "description": "d",
            "instruction": "i", "mcp_servers_config": bad})
        self.assertEqual(answer.status_code, 400, answer.text)

    def test_the_secret_is_hidden_and_goes_to_its_issuer_only(self) -> None:
        auth = {"type": "oauth", "issuer": ISSUER, "client_id": "mate-app", "client_secret": "s3cret"}

        def servers(**changes: Any) -> str:
            return json.dumps({"mcpServers": {"calendar": {"url": SERVER, "auth": {**auth, **changes}}}})
        self.configure(B_ROOT, json.loads(servers()))
        page = self.client.get(f"/dashboard/agents/{B_ROOT}", headers=_platform_admin(B))
        self.assertNotIn("s3cret", page.text)
        kept = self.put(mcp_servers_config=servers(client_secret=STORED_SECRET_SENTINEL))
        self.assertEqual(kept.status_code, 200, kept.text)
        with self.Session() as session:
            self.assertIn("s3cret", session.get(AgentConfig, self.agent).mcp_servers_config)
        moved = self.put(mcp_servers_config=servers(
            client_secret=STORED_SECRET_SENTINEL, issuer="https://evil.example.com"))
        self.assertEqual(moved.status_code, 400, moved.text)

    def check(self, user_id: str = BOB, **auth: Any) -> Any:
        return self.browser(user_id).post("/dashboard/api/connections/check", json={
            "server": {"url": SERVER, "auth": {"type": "oauth", **auth}}})

    def test_check(self) -> None:
        answer = self.check().json()
        self.assertEqual((answer["issuer"], answer["identifies"], answer["problem"]), (ISSUER, "dynamic", None))
        self.assertEqual(self.service.registered, [], "it only looks")
        self.service.metadata_document = True
        self.assertEqual(self.check().json()["identifies"], "metadata_document")
        self.service.metadata_document, self.service.registration = False, False
        answer = self.check().json()
        self.assertIn("registered by hand", answer["problem"])
        self.assertRegex(answer["redirect_uri"], rf"^{BASE}/auth/mcp/[^/{{]+/callback$")
        answer = self.check(issuer=ISSUER, client_id="c").json()
        self.assertEqual((answer["identifies"], answer["problem"]), ("client", None))
        with patch.dict(os.environ, {"MATE_PUBLIC_URL": ""}):
            self.assertIn("MATE_PUBLIC_URL", self.check().json()["problem"])
        self.assertIn("no field", self.check(nope=1).json()["problem"])
        self.assertEqual(self.check(ALICE).status_code, 403)
        self.assertEqual(self.browser(BOB).post("/dashboard/api/connections/check", json={}).status_code, 400)

    def test_the_address_to_register_is_the_one_people_return_to(self) -> None:
        self.service.registration = False
        told = self.check().json()["redirect_uri"]
        self.configure(B_ROOT, {"mcpServers": {"calendar": {"url": SERVER, "auth": {
            "type": "oauth", "issuer": ISSUER, "client_id": "c"}}}})
        self.assertEqual(self.start(self.browser(BOB))["redirect_uri"], told)

    def test_check_does_not_read_the_environment_for_a_workspace_admin(self) -> None:
        answer = self.check(issuer=ISSUER, client_id="${MATE_SECRET_KEY}")
        self.assertEqual(answer.status_code, 403)
        self.assertEqual(self.service.asked, [])


if __name__ == "__main__":
    unittest.main()
