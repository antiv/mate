#!/usr/bin/env python3
"""
The calls MATE's live clients make, against the real app (#277).

Clients reach a MATE installation through three entry points:
- the OpenAI API with a personal access token;
- the widget, with its public key;
- /run_sse through the proxy, with the admin's credentials (Basic auth, or the
  bearer token /auth/token gives for them).

2.0 promises that an installation with one workspace answers these as 1.x does
(documents/design/2.0-plan.md, "1.x clients"). Each test pins what a client depends
on: the status, the shape of the answer, and what reaches the agent server. A test
here that has to change is a breaking change for those clients and goes in the
release notes.
"""

import base64
import hashlib
from datetime import datetime, timedelta, timezone
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

# auth_server sets OTEL_SDK_DISABLED on import; keep that out of other tests.
with patch.dict(os.environ):
    import auth_server
from server import app_tokens, auth
from server.pat_auth import verify_pat_hash
from shared.utils import database_client, rate_limit_service, token_usage_service, user_service
from shared.utils.auth_utils import revoke_token
from shared.utils.models import (
    AgentConfig, ApprovalRequest, Base, Handoff, PersonalAccessToken, PersonMemory, Project, RateLimitConfig,
    ResponseFeedback, TokenUsageLog, User, WidgetApiKey, Workspace, WorkspaceMember,
)
from shared.utils.handoff import open_key as handoff_key
from shared.version import VERSION

PAT = "mate_pat_contract_test_token"
WIDGET_KEY = "wk_contract_test"
AGENT = "bot"
DEVELOPER = "dev@corp.com"

# One final event, as ADK sends it on /run_sse
REPLY = {"invocationId": "inv-1", "author": AGENT, "partial": False,
         "content": {"role": "model", "parts": [{"text": "Hello from the agent"}]}}
REPLY_SSE = f"data: {json.dumps(REPLY)}\n\n".encode()


class _ClientContract(unittest.TestCase):
    """The real auth server on an in-memory database, with a fake agent server."""

    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                               poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.addCleanup(engine.dispose)
        Session = sessionmaker(bind=engine)
        db = MagicMock()
        db.is_connected.return_value = True
        db.get_session.side_effect = lambda: Session()

        session = Session()
        session.add(Project(id=1, name="Default"))
        session.add(AgentConfig(name=AGENT, type="llm", model_name="gemini/gemini-2.5-flash",
                                instruction="Help.", project_id=1, expose_as_model=True,
                                disabled=False))
        session.add(User(user_id=DEVELOPER, roles='["developer"]'))
        session.add(PersonalAccessToken(token_hash=verify_pat_hash(PAT), token_prefix=PAT[:16],
                                        name="client", user_id=DEVELOPER))
        session.add(WidgetApiKey(api_key=WIDGET_KEY, project_id=1, agent_name=AGENT,
                                 allowed_origins=json.dumps(["https://client.example"])))
        session.commit()
        session.close()

        # What reached the agent server, as (method, path, json body or None)
        self.agent_server_saw = []
        transport = httpx.MockTransport(self._agent_server)
        real_client = httpx.AsyncClient
        for patcher in (
            patch.object(database_client, "_database_client", db),
            # Services that keep the database client they were built with
            patch.object(rate_limit_service, "_rate_limit_service", None),
            patch.object(token_usage_service, "_token_usage_service", None),
            patch.object(httpx, "AsyncClient",
                         lambda *a, **kw: real_client(transport=transport, timeout=kw.get("timeout"))),
            patch("shared.utils.audit_service.log"),
            patch.dict(os.environ, {"RATE_LIMIT_ENABLED": "false"}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = TestClient(auth_server.app)

    def _agent_server(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.agent_server_saw.append((request.method, request.url.path, body))
        parts = request.url.path.strip("/").split("/")
        if request.url.path == "/run_sse":
            return httpx.Response(200, content=REPLY_SSE,
                                  headers={"content-type": "text/event-stream"})
        if request.url.path == "/list-apps":
            return httpx.Response(200, json=[AGENT])
        if parts[:1] == ["apps"] and parts[2:3] == ["users"] and parts[4:5] == ["sessions"]:
            session_id = parts[5] if len(parts) > 5 else "s-new"
            if request.method == "GET" and len(parts) > 5:
                return httpx.Response(404, json={"detail": "Session not found"})
            return httpx.Response(200, json={"id": session_id, "appName": parts[1],
                                             "userId": parts[3], "state": {}, "events": []})
        return httpx.Response(404)

    def _runs(self):
        return [body for method, path, body in self.agent_server_saw if path == "/run_sse"]


def _basic(username: str, password: str) -> dict:
    return {"Authorization": "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()}


def _remember(person: str, content: str, workspace_id: int = 1, project_id: int = 1,
              expires_at: datetime = datetime(2027, 6, 3, 10, 0)) -> None:
    """A memory of the agent about a person, as extraction writes it."""
    now = datetime(2026, 12, 5, 10, 0)
    session = database_client.get_database_client().get_session()
    session.add(PersonMemory(workspace_id=workspace_id, project_id=project_id, agent_name=AGENT, person=person,
                             via="user", content=content, created_at=now, updated_at=now,
                             expires_at=expires_at))
    session.commit()
    session.close()


class TestOpenAIApiWithToken(_ClientContract):

    def _headers(self):
        return {"Authorization": f"Bearer {PAT}"}

    def test_models_lists_the_exposed_agent(self):
        resp = self.client.get("/v1/models", headers=self._headers())
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["object"], "list")
        self.assertEqual([m["id"] for m in body["data"]], [AGENT])
        self.assertEqual(body["data"][0]["object"], "model")

    def test_completion(self):
        resp = self.client.post("/v1/chat/completions", headers=self._headers(), json={
            "model": AGENT, "messages": [{"role": "user", "content": "Hi"}]})
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertEqual(body["object"], "chat.completion")
        self.assertEqual(body["model"], AGENT)
        choice = body["choices"][0]
        self.assertEqual(choice["message"], {"role": "assistant", "content": "Hello from the agent"})
        self.assertEqual(choice["finish_reason"], "stop")
        self.assertEqual(set(body["usage"]), {"prompt_tokens", "completion_tokens", "total_tokens"})
        # The agent runs as the token's owner
        run = self._runs()[0]
        self.assertEqual((run["app_name"], run["user_id"]), (AGENT, DEVELOPER))

    def test_streamed_completion(self):
        with self.client.stream("POST", "/v1/chat/completions", headers=self._headers(), json={
                "model": AGENT, "stream": True,
                "messages": [{"role": "user", "content": "Hi"}]}) as resp:
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.headers["content-type"].startswith("text/event-stream"))
            frames = [line[len("data: "):] for line in resp.iter_lines() if line.startswith("data: ")]
        self.assertEqual(frames[-1], "[DONE]")
        chunks = [json.loads(frame) for frame in frames[:-1]]
        self.assertTrue(all(c["object"] == "chat.completion.chunk" for c in chunks))
        text = "".join(c["choices"][0]["delta"].get("content") or "" for c in chunks)
        self.assertEqual(text, "Hello from the agent")
        self.assertEqual(chunks[-1]["choices"][0]["finish_reason"], "stop")

    def test_a_conversation_id_keeps_the_session(self):
        # A client that tracks its own conversations sends the same header each turn
        from server.openai_translate import CONVERSATION_ID_HEADER
        for content in ("Hi", "And again"):
            self.client.post("/v1/chat/completions",
                             headers={**self._headers(), CONVERSATION_ID_HEADER: "conv-42"},
                             json={"model": AGENT, "messages": [{"role": "user", "content": content}]})
        first, second = self._runs()
        self.assertEqual(first["session_id"], second["session_id"])

    def test_an_unknown_token_is_refused(self):
        resp = self.client.get("/v1/models", headers={"Authorization": "Bearer mate_pat_nope"})
        self.assertEqual(resp.status_code, 401)


class TestWidget(_ClientContract):

    def _chat(self, **body):
        return self.client.post("/widget/api/chat", json={"message": "Hi", **body},
                                headers={"X-Widget-Key": WIDGET_KEY,
                                         "Origin": "https://client.example"})

    def test_chat_streams_the_session_then_the_reply(self):
        resp = self._chat(user_id="visitor-7")
        self.assertEqual(resp.status_code, 200, resp.text)
        first, rest = resp.content.split(b"\n\n", 1)
        self.assertEqual(json.loads(first[len(b"data: "):]), {"session_id": "s-new", "debug_mode": False})
        self.assertEqual(rest, REPLY_SSE)
        # The agent runs as the widget visitor, scoped to the key
        run = self._runs()[0]
        self.assertEqual(run["app_name"], AGENT)
        self.assertRegex(run["user_id"], r"^widget_\d+_visitor-7$")

    def test_chat_continues_a_session(self):
        self._chat(session_id="s-existing")
        self.assertEqual(self._runs()[0]["session_id"], "s-existing")

    def test_an_unknown_key_is_refused(self):
        resp = self.client.post("/widget/api/chat", json={"message": "Hi"},
                                headers={"X-Widget-Key": "wk_nope"})
        self.assertEqual(resp.status_code, 401)

    def test_what_the_agent_remembers_about_a_visitor(self):
        from shared.utils.person_memory import person_of_user
        session = database_client.get_database_client().get_session()
        key_id = session.query(WidgetApiKey).filter_by(api_key=WIDGET_KEY).one().id
        session.close()
        _remember(person_of_user(f"widget_{key_id}_visitor-7"), "Prefers short answers.")
        headers = {"X-Widget-Key": WIDGET_KEY, "Origin": "https://client.example"}
        resp = self.client.get("/widget/api/memories?user_id=visitor-7", headers=headers)
        self.assertEqual(resp.status_code, 200, resp.text)
        (memory,) = resp.json()["memories"]
        self.assertEqual((memory["agent"], memory["content"]), (AGENT, "Prefers short answers."))
        self.assertEqual(set(memory), {"id", "agent", "kind", "content", "created_at", "updated_at", "expires_at"})
        resp = self.client.delete(f"/widget/api/memories/{memory['id']}?user_id=visitor-7", headers=headers)
        self.assertEqual(resp.json(), {"deleted": 1})
        resp = self.client.delete("/widget/api/memories?user_id=visitor-7", headers=headers)
        self.assertEqual(resp.json(), {"deleted": 0})


class TestRunSseThroughTheProxy(_ClientContract):

    def _run(self, headers):
        resp = self.client.post("/run_sse", headers=headers, json={
            "app_name": AGENT, "user_id": "end-user-1", "session_id": "s1",
            "new_message": {"role": "user", "parts": [{"text": "Hi"}]}, "streaming": True})
        return resp

    def _check_run(self, headers):
        create = self.client.post(f"/apps/{AGENT}/users/end-user-1/sessions", headers=headers, json={})
        self.assertEqual(create.status_code, 200, create.text)
        self.assertEqual(create.json()["id"], "s-new")

        resp = self._run(headers)
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.content, REPLY_SSE)
        # The admin may run as any user id, the client's own end user here
        run = self._runs()[0]
        self.assertEqual((run["app_name"], run["user_id"]), (AGENT, "end-user-1"))

    def test_with_basic_auth(self):
        self._check_run(_basic(auth.AUTH_USERNAME, auth.AUTH_PASSWORD))

    def test_with_the_bearer_token_from_auth_token(self):
        token_resp = self.client.post("/auth/token", headers=_basic(auth.AUTH_USERNAME, auth.AUTH_PASSWORD))
        self.assertEqual(token_resp.status_code, 200, token_resp.text)
        token = token_resp.json()["access_token"]
        self.addCleanup(revoke_token, token)
        self.client.cookies.clear()  # only the header, as a server-side client sends it
        self._check_run({"Authorization": f"Bearer {token}"})

    def test_list_apps(self):
        resp = self.client.get("/list-apps", headers=_basic(auth.AUTH_USERNAME, auth.AUTH_PASSWORD))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), [AGENT])

    def test_wrong_credentials_are_refused(self):
        resp = self._run(_basic(auth.AUTH_USERNAME, "wrong"))
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(self._runs(), [])


class TestClientInfo(_ClientContract):
    """GET /api/client/info: what a client asks before it signs in (#498, 9.3)."""

    def test_info_needs_no_sign_in(self):
        resp = self.client.get("/api/client/info")
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertEqual(body["server"], "mate")
        self.assertEqual(body["version"], VERSION)
        self.assertEqual(body["contract"], 1)
        self.assertIn("app_sign_in", body["features"])
        self.assertIn("client_tools", body["features"])
        self.assertIn("client_tool_rules", body["features"])
        self.assertIn("memories", body["features"])
        self.assertIn("notifications", body["features"])
        self.assertIn("operator_inbox", body["features"])
        self.assertIn("session_context", body["features"])

    def test_the_version_is_the_newest_release(self):
        # Cutting a release names it in CHANGELOG.md and in shared/version.py
        changelog = os.path.join(os.path.dirname(__file__), "..", "..", "CHANGELOG.md")
        with open(changelog, encoding="utf-8") as f:
            newest = re.search(r"^## \[(\d+\.\d+\.\d+)\]", f.read(), re.MULTILINE).group(1)
        self.assertEqual(VERSION, newest)


MEMBER = "ana@corp.com"
CLIENT_ID = "mate-desktop"
REDIRECT_URI = "http://127.0.0.1:53682/callback"
VERIFIER = "contract-test-verifier-" + "v" * 40
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
SESSION_ID = "s-desk"
SESSIONS_PATH = f"/apps/{AGENT}/users/{MEMBER}/sessions"
# A session as ADK answers it, with one turn
HISTORY = {"id": SESSION_ID, "appName": AGENT, "userId": MEMBER, "state": {},
           "lastUpdateTime": 1764900000.0,
           "events": [{"invocationId": "inv-1", "author": "user",
                       "content": {"role": "user", "parts": [{"text": "What is on my calendar today?"}]}},
                      REPLY]}
ARTIFACT = {"inlineData": {"mimeType": "image/png", "data": "aGVsbG8="}}


class _DesktopClient(_ClientContract):
    """A member of the workspace who signed MATE Workroom in, with an agent server that
    keeps one session of theirs."""

    def setUp(self):
        super().setUp()
        db = database_client.get_database_client()
        session = db.get_session()
        session.add(User(user_id=MEMBER, roles='["user"]'))
        session.flush()
        # A member, whose agent role decides the agent's approval requests
        session.query(WorkspaceMember).filter_by(user_id=MEMBER).update(
            {"role": "member", "agent_roles": '["user", "approver"]'})
        session.query(AgentConfig).filter_by(name=AGENT).update({
            "description": "Answers questions", "allowed_for_roles": '["user"]',
            "tool_config": json.dumps({"require_confirmation": {
                "tools": ["send_invoice"], "approver_role": "approver"}})})
        # A scheduled run of the agent waiting on a decision
        session.add(ApprovalRequest(agent_name=AGENT, app_name=AGENT, user_id="trigger_runner",
                                    session_id="s-trigger", confirmation_call_id="call-1",
                                    tool_name="send_invoice", tool_args=json.dumps({"amount": 120}),
                                    source="trigger", approver_role="approver",
                                    project_id=1, workspace_id=1))
        # The agent server's sessions, which the command palette reads
        session.execute(text(
            "CREATE TABLE sessions (app_name TEXT, user_id TEXT, id TEXT, state TEXT, "
            "create_time DATETIME, update_time DATETIME)"))
        session.execute(text("INSERT INTO sessions VALUES (:a, :u, :s, :st, NULL, '2026-12-05 10:00:00')"),
                        {"a": AGENT, "u": MEMBER, "s": SESSION_ID, "st": json.dumps({"_title": "Today"})})
        session.commit()
        engine = session.get_bind()
        session.close()
        for patcher in (patch.object(auth_server.dashboard_server, "db_client", db),
                        # Services that keep the database client they were built with
                        patch.object(user_service, "_user_service", None),
                        patch.object(auth_server.dashboard_server, "_adk_session_engine",
                                     return_value=engine),
                        patch("shared.utils.approval_resume.resume_in_background"),
                        patch.dict(os.environ)):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("TITLE_GEN_MODEL", None)
        self.tokens = self._sign_in()

    def _agent_server(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.agent_server_saw.append((request.method, request.url.path, body))
        path, method = request.url.path, request.method
        if path == "/run_sse":
            return httpx.Response(200, content=REPLY_SSE, headers={"content-type": "text/event-stream"})
        if path == "/list-apps":
            return httpx.Response(200, json=[AGENT])
        if path == SESSIONS_PATH and method == "POST":
            return httpx.Response(200, json={**HISTORY, "id": "s-new", "events": []})
        if path == SESSIONS_PATH and method == "GET":
            # ADK lists sessions without their events
            return httpx.Response(200, json=[{**HISTORY, "events": []}])
        if path == f"{SESSIONS_PATH}/{SESSION_ID}":
            if method == "GET":
                return httpx.Response(200, json=HISTORY)
            if method == "PATCH":
                return httpx.Response(200, json=HISTORY)
            if method == "DELETE":
                return httpx.Response(204)
        if path == f"{SESSIONS_PATH}/{SESSION_ID}/artifacts/chart.png/versions/0":
            return httpx.Response(200, json=ARTIFACT)
        return httpx.Response(404)

    def _sign_in(self) -> dict:
        # The browser's part (sign in, Allow) is test_app_sign_in.py's
        code = app_tokens.create_code(MEMBER, CLIENT_ID, "Ana's laptop", REDIRECT_URI, CHALLENGE)
        resp = self.client.post("/auth/app/token", data={
            "grant_type": "authorization_code", "code": code, "client_id": CLIENT_ID,
            "redirect_uri": REDIRECT_URI, "code_verifier": VERIFIER})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.client.cookies.clear()
        return resp.json()

    def _headers(self, workspace: str = "1") -> dict:
        return {"Authorization": f"Bearer {self.tokens['access_token']}", "X-MATE-Workspace": workspace}

    def _run(self, **body):
        """POST /run_sse as the person, in their session; body adds or replaces fields."""
        return self.client.post("/run_sse", headers=self._headers(), json={
            "app_name": AGENT, "user_id": MEMBER, "session_id": SESSION_ID,
            "new_message": {"role": "user", "parts": [{"text": "Hi"}]}, "streaming": True, **body})


class TestDesktopClient(_DesktopClient):
    """
    MATE Workroom (#498, 9.3): the routes of docs/dev/client-contract.md, as a member of
    the workspace who signed the app in. Each test pins what the app depends on.
    """

    # Signing in

    def test_the_tokens(self):
        self.assertEqual(set(self.tokens), {"access_token", "token_type", "expires_in", "refresh_token"})
        self.assertEqual(self.tokens["token_type"], "Bearer")
        self.assertEqual(self.tokens["expires_in"], 3600)
        self.assertTrue(self.tokens["access_token"].startswith("mate_at_"))
        self.assertTrue(self.tokens["refresh_token"].startswith("mate_rt_"))

    def test_a_refresh_gives_both_tokens_anew(self):
        resp = self.client.post("/auth/app/token", data={
            "grant_type": "refresh_token", "refresh_token": self.tokens["refresh_token"],
            "client_id": CLIENT_ID})
        self.assertEqual(resp.status_code, 200, resp.text)
        renewed = resp.json()
        self.assertEqual(set(renewed), set(self.tokens))
        self.assertNotEqual(renewed["refresh_token"], self.tokens["refresh_token"])
        self.tokens = renewed
        self.assertEqual(self.client.get("/api/client/me", headers=self._headers()).status_code, 200)

    def test_signing_out(self):
        resp = self.client.post("/auth/app/revoke", data={"token": self.tokens["refresh_token"]})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self.client.get("/api/client/me", headers=self._headers()).status_code, 401)

    # Who and where

    def test_me(self):
        resp = self.client.get("/api/client/me", headers=self._headers())
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json(), {"user_id": MEMBER, "workspace_id": 1, "workspace_role": "member",
                                       "is_admin": False, "is_platform_admin": False})

    def test_me_needs_a_sign_in(self):
        self.assertEqual(self.client.get("/api/client/me").status_code, 401)

    def test_workspaces(self):
        resp = self.client.get("/dashboard/api/workspaces", headers=self._headers())
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json(), {"current": 1,
                                       "workspaces": [{"id": 1, "name": "Default", "role": "member"}]})

    def test_a_workspace_that_is_not_theirs(self):
        resp = self.client.get("/api/client/me", headers=self._headers(workspace="99"))
        self.assertEqual(resp.status_code, 404)

    # Agents

    def test_list_apps(self):
        resp = self.client.get("/list-apps", headers=self._headers())
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json(), [AGENT])

    def test_agents_and_recent_sessions(self):
        resp = self.client.get("/dashboard/api/palette", headers=self._headers())
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        agent = body["agents"][0]
        self.assertEqual((agent["name"], agent["description"]), (AGENT, "Answers questions"))
        recent = body["sessions"][0]
        self.assertEqual((recent["agent"], recent["title"]), (AGENT, "Today"))
        self.assertIn("updated_at", recent)
        self.assertTrue(recent["url"].endswith(f"session={SESSION_ID}"))

    # Sessions and history

    def test_sessions(self):
        created = self.client.post(SESSIONS_PATH, headers=self._headers(), json={})
        self.assertEqual(created.status_code, 200, created.text)
        self.assertEqual(created.json()["id"], "s-new")

        listed = self.client.get(SESSIONS_PATH, headers=self._headers())
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual([s["id"] for s in listed.json()], [SESSION_ID])

        history = self.client.get(f"{SESSIONS_PATH}/{SESSION_ID}", headers=self._headers())
        self.assertEqual(history.status_code, 200, history.text)
        self.assertEqual(history.json()["events"], HISTORY["events"])

        deleted = self.client.delete(f"{SESSIONS_PATH}/{SESSION_ID}", headers=self._headers())
        self.assertEqual(deleted.status_code, 204)

    def test_another_persons_sessions_are_refused(self):
        resp = self.client.get(f"/apps/{AGENT}/users/someone-else/sessions", headers=self._headers())
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(self.agent_server_saw, [])

    def test_a_run_with_an_attachment(self):
        message = {"role": "user", "parts": [
            {"text": "What is in this picture?"},
            {"inline_data": {"mime_type": "image/png", "data": "aGVsbG8="}}]}
        resp = self.client.post("/run_sse", headers=self._headers(), json={
            "app_name": AGENT, "user_id": MEMBER, "session_id": SESSION_ID,
            "new_message": message, "streaming": True})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.content, REPLY_SSE)
        run = self._runs()[0]
        self.assertEqual((run["app_name"], run["user_id"], run["session_id"]), (AGENT, MEMBER, SESSION_ID))
        self.assertEqual(run["new_message"], message)

    def test_a_run_as_another_person_is_refused(self):
        resp = self.client.post("/run_sse", headers=self._headers(), json={
            "app_name": AGENT, "user_id": "someone-else", "session_id": SESSION_ID,
            "new_message": {"role": "user", "parts": [{"text": "Hi"}]}})
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(self._runs(), [])

    def test_a_title(self):
        resp = self.client.post("/dashboard/api/workroom/title", headers=self._headers(), json={
            "agent": AGENT, "user_id": MEMBER, "session_id": SESSION_ID})
        self.assertEqual(resp.status_code, 200, resp.text)
        # Without TITLE_GEN_MODEL, the first words of the first message
        self.assertEqual(resp.json(), {"title": "What is on my calendar today?"})
        patched = [body for method, path, body in self.agent_server_saw if method == "PATCH"]
        self.assertEqual(patched, [{"stateDelta": {"_title": "What is on my calendar today?"}}])

    def test_an_artifact(self):
        resp = self.client.get(f"/api/widget/artifacts/{AGENT}/{MEMBER}/{SESSION_ID}/chart.png/0",
                               headers=self._headers())
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json(), ARTIFACT)

    # Approvals

    def test_the_approvals_waiting_on_the_person(self):
        resp = self.client.get("/dashboard/api/approvals?status=pending&inbox=true",
                               headers=self._headers())
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertTrue(body["can_decide"])
        self.assertEqual(body["total"], 1)
        request = body["requests"][0]
        self.assertEqual((request["agent_name"], request["tool_name"], request["status"]),
                         (AGENT, "send_invoice", "pending"))
        self.assertEqual(request["tool_args"], {"amount": 120})

        decided = self.client.post(f"/dashboard/api/approvals/{request['id']}/decide",
                                   headers=self._headers(), json={"decision": "approve"})
        self.assertEqual(decided.status_code, 200, decided.text)
        self.assertEqual(decided.json()["status"], "approved")

    def test_an_answer_in_the_chat(self):
        # ADK's confirmation card is answered with a function response on /run_sse
        answer = {"role": "user", "parts": [{"function_response": {
            "id": "call-9", "name": "adk_request_confirmation", "response": {"confirmed": True}}}]}
        resp = self.client.post("/run_sse", headers=self._headers(), json={
            "app_name": AGENT, "user_id": MEMBER, "session_id": SESSION_ID,
            "new_message": answer, "streaming": True})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(self._runs()[0]["new_message"], answer)

    def test_what_the_inbox_decided_on_a_chat(self):
        resp = self.client.get(f"/dashboard/api/approvals/chat?app_name={AGENT}&session_id={SESSION_ID}"
                               "&calls=call-9", headers=self._headers())
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json(), {"requests": [], "events": None})

    # Client tools

    def test_client_tools(self):
        session = database_client.get_database_client().get_session()
        session.query(AgentConfig).filter_by(name=AGENT).update(
            {"tool_config": json.dumps({"client_tools": True})})
        session.commit()
        session.close()
        read_file = {"name": "read_file", "description": "Read a file the person allowed",
                     "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
                                    "required": ["path"]}}
        asked = self._run(client_tools=[read_file])
        self.assertEqual(asked.status_code, 200, asked.text)
        self.assertEqual(self._runs()[0]["custom_metadata"]["mate_client_tools"], [read_file])

        # The agent called read_file: the result, with the tools declared again
        answer = {"role": "user", "parts": [{"function_response": {
            "id": "call-7", "name": "read_file", "response": {"content": "Dear Ana"}}}]}
        answered = self._run(client_tools=[read_file], new_message=answer)
        self.assertEqual(answered.status_code, 200, answered.text)
        resumed = self._runs()[1]
        self.assertEqual(resumed["new_message"], answer)
        self.assertEqual(resumed["custom_metadata"]["mate_client_tools"], [read_file])

    def test_client_tools_on_an_agent_that_takes_none(self):
        resp = self._run(client_tools=[{"name": "read_file"}])
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(self._runs(), [])

    # Notifications

    def test_notifications(self):
        first = self.client.get("/api/client/notifications", headers=self._headers())
        self.assertEqual(first.status_code, 200, first.text)
        body = first.json()
        self.assertEqual(set(body), {"next_since", "approvals", "decisions", "sessions", "handoffs"})
        # Not an operator of any agent
        self.assertEqual(body["handoffs"], [])
        (waiting,) = body["approvals"]
        self.assertEqual((waiting["agent_name"], waiting["tool_name"]), (AGENT, "send_invoice"))
        self.assertEqual(set(waiting), {"id", "agent_name", "tool_name", "requested_at", "expires_at"})
        # Without since, only what waits now
        self.assertEqual((body["decisions"], body["sessions"]), ([], []))

        # A request of the person's own run, decided by someone else
        session = database_client.get_database_client().get_session()
        session.add(ApprovalRequest(agent_name=AGENT, app_name=AGENT, user_id=MEMBER, session_id=SESSION_ID,
                                    confirmation_call_id="call-2", tool_name="send_invoice", status="approved",
                                    decided_by="boss@corp.com", decided_at=datetime(2026, 12, 5, 10, 30),
                                    resume_status="resumed", project_id=1, workspace_id=1))
        session.commit()
        session.close()
        later = self.client.get("/api/client/notifications?since=2026-12-05T09:00:00Z", headers=self._headers())
        self.assertEqual(later.status_code, 200, later.text)
        body = later.json()
        (decision,) = body["decisions"]
        self.assertEqual((decision["session_id"], decision["status"], decision["decided_by"]),
                         (SESSION_ID, "approved", "boss@corp.com"))
        self.assertEqual(set(decision), {"id", "agent_name", "tool_name", "session_id", "status",
                                         "decided_by", "decided_at", "resume_status"})
        (changed,) = body["sessions"]
        self.assertEqual((changed["id"], changed["agent"], changed["title"]), (SESSION_ID, AGENT, "Today"))
        self.assertIn("updated_at", changed)

    def test_what_the_agents_remember_about_the_person(self):
        from shared.utils.person_memory import person_of_user
        _remember(person_of_user(MEMBER), "Works from Belgrade.")
        _remember(person_of_user("someone-else"), "Not theirs.")
        resp = self.client.get("/api/client/memories", headers=self._headers())
        self.assertEqual(resp.status_code, 200, resp.text)
        (memory,) = resp.json()["memories"]
        self.assertEqual((memory["agent"], memory["content"]), (AGENT, "Works from Belgrade."))
        self.assertEqual(set(memory), {"id", "agent", "kind", "content", "created_at", "updated_at", "expires_at"})
        self.assertEqual(self.client.get(f"/api/client/memories?agent={AGENT}", headers=self._headers()).json(),
                         resp.json())
        self.assertEqual(self.client.get("/api/client/memories?agent=nope", headers=self._headers()).status_code, 404)
        resp = self.client.delete(f"/api/client/memories/{memory['id']}", headers=self._headers())
        self.assertEqual(resp.json(), {"deleted": 1})
        _remember(person_of_user(MEMBER), "Has a dog.")
        resp = self.client.delete("/api/client/memories", headers=self._headers())
        self.assertEqual(resp.json(), {"deleted": 1})
        self.assertEqual(self.client.get("/api/client/memories", headers=self._headers()).json(), {"memories": []})

    def test_memories_need_a_sign_in(self):
        self.assertEqual(self.client.get("/api/client/memories").status_code, 401)

    def test_what_an_agents_calls_hold_before_the_conversation(self):
        from shared.utils.person_memory import person_of_user
        session = database_client.get_database_client().get_session()
        session.query(AgentConfig).filter_by(name=AGENT).update(
            {"instruction": "x" * 400, "tool_config": json.dumps({"memory": {"enabled": True}})})
        session.commit()
        session.close()
        # The route leaves out what has expired by now
        _remember(person_of_user(MEMBER), "Works from Belgrade.", expires_at=datetime.utcnow() + timedelta(days=30))
        measured = {"server_tool_catalog_tokens": 120, "server_mcp_tokens": 30, "skills_tokens": 5}
        asked = []

        def agent_server(url, timeout):
            asked.append(url)
            return httpx.Response(200, json=measured, request=httpx.Request("GET", url))

        with patch("server.client_context.httpx.get", side_effect=agent_server), \
                patch.dict(os.environ, {"CONTEXT_COMPACTION_ENABLED": "true", "CONTEXT_COMPACTION_INTERVAL": "4",
                                        "CONTEXT_COMPACTION_OVERLAP_SIZE": "2", "AGENT_FRAMEWORK": "adk"}):
            os.environ.pop("CONTEXT_COMPACTION_SUMMARIZER_MODEL", None)
            resp = self.client.get(f"/api/client/context?agent={AGENT}", headers=self._headers())
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertEqual(set(body), {"agent", "model", "context_window", "compaction", "cache", "setup_breakdown"})
        self.assertEqual((body["agent"], body["model"]), (AGENT, "gemini/gemini-2.5-flash"))
        self.assertEqual(body["context_window"], 1048576)
        self.assertEqual(body["compaction"], {"enabled": True, "mode": "invocations", "interval": 4,
                                              "overlap_size": 2, "token_threshold": None,
                                              "summarizer_model": "gemini/gemini-2.5-flash"})
        self.assertEqual(set(body["cache"]), {"enabled", "min_tokens", "ttl_seconds", "cache_intervals"})
        breakdown = body["setup_breakdown"]
        self.assertEqual(breakdown["system_prompt_tokens"], 100)
        self.assertEqual({k: breakdown[k] for k in measured}, measured)
        self.assertGreater(breakdown["memories_tokens"], 0)
        self.assertTrue(asked[0].endswith(f"/api/agent-setup/{AGENT}"))

    def test_context_on_the_langgraph_runtime(self):
        measured = {"server_tool_catalog_tokens": 7, "server_mcp_tokens": 0, "skills_tokens": 0}

        def agent_server(url, timeout):
            return httpx.Response(200, json=measured, request=httpx.Request("GET", url))

        with patch("server.client_context.httpx.get", side_effect=agent_server), \
                patch.dict(os.environ, {"AGENT_FRAMEWORK": "langgraph", "CONTEXT_COMPACTION_ENABLED": "true"}):
            body = self.client.get(f"/api/client/context?agent={AGENT}", headers=self._headers()).json()
        # It neither compacts nor caches, and measures the tools as ADK does
        self.assertFalse(body["compaction"]["enabled"])
        self.assertFalse(body["cache"]["enabled"])
        self.assertEqual({k: body["setup_breakdown"][k] for k in measured}, measured)

    def test_context_without_the_agent_servers_measure(self):
        with patch("server.client_context.httpx.get", side_effect=httpx.ConnectError("down")):
            resp = self.client.get(f"/api/client/context?agent={AGENT}", headers=self._headers())
        self.assertEqual(resp.status_code, 200, resp.text)
        breakdown = resp.json()["setup_breakdown"]
        self.assertIsNone(breakdown["server_tool_catalog_tokens"])
        self.assertEqual(breakdown["memories_tokens"], 0)

    def test_context_of_an_agent_they_may_not_chat_with(self):
        self.assertEqual(self.client.get("/api/client/context?agent=nope", headers=self._headers()).status_code, 404)
        self.assertEqual(self.client.get(f"/api/client/context?agent={AGENT}", headers=self._headers("99")).status_code,
                         404)
        # A sub-agent is not one they chat with
        session = database_client.get_database_client().get_session()
        session.query(AgentConfig).filter_by(name=AGENT).update({"parent_agents": '["root"]'})
        session.commit()
        session.close()
        self.assertEqual(self.client.get(f"/api/client/context?agent={AGENT}", headers=self._headers()).status_code, 404)

    def test_context_needs_a_sign_in(self):
        self.assertEqual(self.client.get(f"/api/client/context?agent={AGENT}").status_code, 401)


VISITOR = "widget_1_visitor"
VISITOR_SESSION = "s-visitor"
VISITOR_PATH = f"/apps/{AGENT}/users/{VISITOR}/sessions/{VISITOR_SESSION}"
VISITOR_EVENTS = [{"id": "e-1", "author": "user", "timestamp": 1764900000.0,
                   "content": {"role": "user", "parts": [{"text": "I want a person"}]}}]


class TestOperatorClient(_DesktopClient):
    """MATE Workroom as the operator's client (#587, 4): the member's agent role is one
    the agent hands conversations to."""

    def setUp(self):
        super().setUp()
        session = database_client.get_database_client().get_session()
        row = session.query(AgentConfig).filter_by(name=AGENT).first()
        config = json.loads(row.tool_config)
        config["handoff"] = {"operators": ["approver"], "team_name": "Support team"}
        row.tool_config = json.dumps(config)
        handoff = Handoff(agent_name=AGENT, app_name=AGENT, user_id=VISITOR, session_id=VISITOR_SESSION,
                          open_session=handoff_key(AGENT, VISITOR, VISITOR_SESSION), channel="widget", reason="tool",
                          workspace_id=1, project_id=1, started_at=datetime(2026, 12, 5, 10, 0),
                          expires_at=datetime(2026, 12, 5, 10, 15))
        session.add(handoff)
        session.commit()
        self.handoff_id = handoff.id
        session.close()
        patcher = patch("shared.utils.handoff.write_event", return_value=True)
        self.written = patcher.start()
        self.addCleanup(patcher.stop)

    def _agent_server(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == VISITOR_PATH and request.method == "GET":
            self.agent_server_saw.append((request.method, path, None))
            return httpx.Response(200, json={"id": VISITOR_SESSION, "appName": AGENT, "userId": VISITOR,
                                             "state": {}, "events": VISITOR_EVENTS})
        if path == f"/api/operator-event/{AGENT}/{VISITOR}/{VISITOR_SESSION}":
            self.agent_server_saw.append((request.method, path, json.loads(request.content)))
            return httpx.Response(200, json={"ok": True})
        return super()._agent_server(request)

    def test_the_inbox(self):
        listed = self.client.get("/dashboard/api/handoffs", headers=self._headers())
        self.assertEqual(listed.status_code, 200, listed.text)
        body = listed.json()
        self.assertTrue(body["can_operate"])
        (waiting,) = body["handoffs"]
        self.assertEqual((waiting["id"], waiting["status"], waiting["agent_name"], waiting["channel"]),
                         (self.handoff_id, "waiting", AGENT, "widget"))
        for key in ("reason", "summary", "operator", "new_messages", "started_at", "expires_at"):
            self.assertIn(key, waiting)

        one = self.client.get(f"/dashboard/api/handoffs/{self.handoff_id}", headers=self._headers())
        self.assertEqual(one.status_code, 200, one.text)
        self.assertEqual(one.json()["events"], VISITOR_EVENTS)

        # An answer before taking it
        early = self.client.post(f"/dashboard/api/handoffs/{self.handoff_id}/answer",
                                 headers=self._headers(), json={"text": "Hello"})
        self.assertEqual(early.status_code, 409)

        taken = self.client.post(f"/dashboard/api/handoffs/{self.handoff_id}/take", headers=self._headers())
        self.assertEqual(taken.status_code, 200, taken.text)
        self.assertEqual((taken.json()["handoff"]["status"], taken.json()["handoff"]["operator"]),
                         ("taken", MEMBER))

        answer = self.client.post(f"/dashboard/api/handoffs/{self.handoff_id}/answer",
                                  headers=self._headers(), json={"text": "Hello, I'm here"})
        self.assertEqual(answer.status_code, 200, answer.text)
        event = answer.json()["event"]
        self.assertEqual(event["author"], "operator")
        self.assertEqual(event["customMetadata"]["mate_operator"], "Support team")
        (written,) = [b for m, p, b in self.agent_server_saw if p.startswith("/api/operator-event/")]
        self.assertEqual(written["event"]["content"]["parts"][0]["text"], "Hello, I'm here")

        back = self.client.post(f"/dashboard/api/handoffs/{self.handoff_id}/hand-back", headers=self._headers())
        self.assertEqual(back.status_code, 200, back.text)
        self.assertEqual(back.json()["handoff"]["status"], "closed")
        self.assertEqual(self.client.get("/dashboard/api/handoffs", headers=self._headers()).json()["handoffs"], [])

    def test_a_hand_over_of_another_workspace(self):
        resp = self.client.get(f"/dashboard/api/handoffs/{self.handoff_id}", headers=self._headers("2"))
        self.assertIn(resp.status_code, (403, 404))

    def test_the_notifications_list_what_waits(self):
        body = self.client.get("/api/client/notifications", headers=self._headers()).json()
        (waiting,) = body["handoffs"]
        self.assertEqual(set(waiting), {"id", "agent_name", "status", "channel", "new_messages",
                                        "started_at", "expires_at", "taken_at"})
        self.assertEqual((waiting["id"], waiting["status"]), (self.handoff_id, "waiting"))
        # Taken by the person, it stays; by someone else, it goes
        self.client.post(f"/dashboard/api/handoffs/{self.handoff_id}/take", headers=self._headers())
        (taken,) = self.client.get("/api/client/notifications", headers=self._headers()).json()["handoffs"]
        self.assertEqual(taken["status"], "taken")
        session = database_client.get_database_client().get_session()
        session.query(Handoff).filter_by(id=self.handoff_id).update({"operator": "someone@corp.com"})
        session.commit()
        session.close()
        self.assertEqual(self.client.get("/api/client/notifications", headers=self._headers()).json()["handoffs"], [])

    def test_the_stream(self):
        from server import client_notifications
        with patch.object(client_notifications, "STREAM_SECONDS", 0.2), \
                patch.object(client_notifications, "CHECK_SECONDS", 0.05):
            resp = self.client.get("/api/client/notifications/stream", headers=self._headers())
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertTrue(resp.headers["content-type"].startswith("text/event-stream"))
        events = [block.split("\n") for block in resp.text.strip().split("\n\n")]
        first, last = events[0], events[-1]
        self.assertEqual(first[0], "event: notifications")
        body = json.loads(first[1][len("data: "):])
        self.assertEqual(set(body), {"next_since", "approvals", "decisions", "sessions", "handoffs"})
        self.assertEqual(body["handoffs"][0]["id"], self.handoff_id)
        # Nothing changed, so nothing more until the end
        self.assertEqual(last[0], "event: end")
        self.assertIn("next_since", json.loads(last[1][len("data: "):]))
        self.assertEqual(len(events), 2)
        # The ended stream gave its place back
        self.assertEqual(client_notifications._streams, {})

    def test_a_person_holds_at_most_max_streams(self):
        from server import client_notifications
        with patch.object(client_notifications, "MAX_STREAMS", 0):
            resp = self.client.get("/api/client/notifications/stream", headers=self._headers())
        self.assertEqual(resp.status_code, 429, resp.text)
        self.assertIn("/api/client/notifications", resp.json()["detail"])

    def test_the_stream_needs_sign_in(self):
        self.assertEqual(self.client.get("/api/client/notifications/stream").status_code, 401)
        self.assertEqual(self.client.get("/api/client/notifications/stream?since=soon",
                                         headers=self._headers()).status_code, 400)


class TestDesktopClientSettings(_DesktopClient):
    """
    The rest of what MATE Workroom calls (#554): ratings, the person's usage, their
    connected apps and the search over their history. These are dashboard routes a
    member may call (server/dashboard_authz.py), so each is called here as a member
    with an app token, with another person's and another workspace's rows beside theirs.
    """

    def setUp(self):
        super().setUp()
        session = database_client.get_database_client().get_session()
        session.add(Workspace(id=2, name="Other", slug="other"))
        session.add(Project(id=2, name="Other", workspace_id=2))
        # The agent server's events, which a rating and the search read
        session.execute(text(
            "CREATE TABLE events (id TEXT, app_name TEXT, user_id TEXT, session_id TEXT, "
            "invocation_id TEXT, event_data TEXT, timestamp DATETIME)"))
        for user_id, session_id, words in ((MEMBER, SESSION_ID, "What is on my calendar today?"),
                                           ("someone-else", "s-theirs", "My calendar is private")):
            session.execute(text("INSERT INTO events VALUES (:e, :a, :u, :s, 'inv-1', :d, "
                                 "'2026-12-05 10:00:00')"),
                            {"e": f"e-{session_id}", "a": AGENT, "u": user_id, "s": session_id,
                             "d": json.dumps({"author": "user", "content": {
                                 "role": "user", "parts": [{"text": words}]}})})
        session.commit()
        session.close()

    # Ratings

    def test_a_rating(self):
        resp = self.client.post("/dashboard/api/feedback", headers=self._headers(), json={
            "session_id": SESSION_ID, "message_id": "inv-1", "rating": "up",
            "agent_name": AGENT, "user_id": MEMBER})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json(), {"feedback": {"message_id": "inv-1", "rating": "up"}})

        ratings = self.client.get(f"/dashboard/api/feedback?session_id={SESSION_ID}",
                                  headers=self._headers())
        self.assertEqual(ratings.status_code, 200, ratings.text)
        self.assertEqual(ratings.json(), {"ratings": {"inv-1": "up"}})

    def test_a_rating_on_another_persons_session_is_refused(self):
        resp = self.client.post("/dashboard/api/feedback", headers=self._headers(), json={
            "session_id": "s-theirs", "message_id": "inv-1", "rating": "down",
            "agent_name": AGENT, "user_id": "someone-else"})
        self.assertEqual(resp.status_code, 404)

    def test_another_workspaces_ratings_are_not_listed(self):
        session = database_client.get_database_client().get_session()
        session.add(ResponseFeedback(session_id=SESSION_ID, message_id="inv-2", agent_name="their_bot",
                                     project_id=2, rating="down"))
        session.commit()
        session.close()
        ratings = self.client.get(f"/dashboard/api/feedback?session_id={SESSION_ID}",
                                  headers=self._headers())
        self.assertEqual(ratings.status_code, 200, ratings.text)
        self.assertEqual(ratings.json(), {"ratings": {}})

    # The person's usage

    def test_my_usage(self):
        now = datetime.now()
        session = database_client.get_database_client().get_session()
        for user_id, workspace_id, tokens in ((MEMBER, 1, 120), ("someone-else", 1, 7), (MEMBER, 2, 9)):
            session.add(TokenUsageLog(request_id=f"r-{user_id}-{workspace_id}", session_id=SESSION_ID,
                                      user_id=user_id, agent_name=AGENT, model_name="gemini/gemini-2.5-flash",
                                      prompt_tokens=tokens, response_tokens=30, thoughts_tokens=0,
                                      cost_usd=0.001, status="SUCCESS", timestamp=now,
                                      project_id=workspace_id, workspace_id=workspace_id))
        session.commit()
        session.close()

        resp = self.client.get("/dashboard/api/usage/logs?hours=24&limit=200&page=1",
                               headers=self._headers())
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        (log,) = body["logs"]
        self.assertEqual((log["user_id"], log["prompt_tokens"]), (MEMBER, 120))
        for field in ("id", "agent_name", "model_name", "prompt_tokens", "response_tokens",
                      "thoughts_tokens", "cost_usd", "status", "timestamp"):
            self.assertIn(field, log)
        self.assertEqual((body["total_records"], body["current_page"], body["total_pages"]), (1, 1, 1))

        one_agent = self.client.get(f"/dashboard/api/usage/logs?hours=24&agent_name={AGENT}",
                                    headers=self._headers())
        self.assertEqual(one_agent.status_code, 200, one_agent.text)
        self.assertEqual([log["prompt_tokens"] for log in one_agent.json()["logs"]], [120])

    # Connected apps

    def test_connected_apps(self):
        resp = self.client.get("/dashboard/api/apps", headers=self._headers())
        self.assertEqual(resp.status_code, 200, resp.text)
        (app,) = resp.json()["apps"]
        self.assertEqual((app["client_id"], app["device_name"]), (CLIENT_ID, "Ana's laptop"))
        for field in ("id", "created_at", "last_used_at"):
            self.assertIn(field, app)

        # Another person's app is not found
        other = self.client.delete(f"/dashboard/api/apps/{app['id'] + 1}", headers=self._headers())
        self.assertEqual(other.status_code, 404)

        signed_out = self.client.delete(f"/dashboard/api/apps/{app['id']}", headers=self._headers())
        self.assertEqual(signed_out.status_code, 200, signed_out.text)
        self.assertEqual(self.client.get("/api/client/me", headers=self._headers()).status_code, 401)

    # Searching the person's history

    def test_search(self):
        resp = self.client.get(f"/dashboard/api/workroom/sessions/search?agent={AGENT}&q=calendar",
                               headers=self._headers())
        self.assertEqual(resp.status_code, 200, resp.text)
        (found,) = resp.json()["sessions"]
        self.assertEqual(found["id"], SESSION_ID)
        self.assertIn("calendar", found["snippet"])
        self.assertIn("updated_at", found)

    def test_search_in_an_agent_of_another_workspace(self):
        session = database_client.get_database_client().get_session()
        session.add(AgentConfig(name="their_bot", type="llm", model_name="gemini/gemini-2.5-flash",
                                instruction="Help.", project_id=2, disabled=False))
        session.commit()
        session.close()
        resp = self.client.get("/dashboard/api/workroom/sessions/search?agent=their_bot&q=calendar",
                               headers=self._headers())
        self.assertEqual(resp.status_code, 404)

    # Their conversations with one agent

    def test_a_page_of_conversations(self):
        resp = self.client.get(f"/dashboard/api/workroom/sessions?agent={AGENT}&q=today&offset=0&limit=20",
                               headers=self._headers())
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json(), {"total": 1, "sessions": [
            {"id": SESSION_ID, "title": "Today", "updated_at": "2026-12-05T10:00:00+00:00"}]})

    def test_a_conversation_in_parts(self):
        def read(**params):
            return self.client.get("/dashboard/api/workroom/sessions/events", headers=self._headers(),
                                   params={"agent": AGENT, "session": SESSION_ID, **params})
        session = database_client.get_database_client().get_session()
        session.execute(text("INSERT INTO events VALUES ('e-2', :a, :u, :s, 'inv-2', :d, '2026-12-05 11:00:00')"),
                        {"a": AGENT, "u": MEMBER, "s": SESSION_ID, "d": json.dumps({
                            "author": AGENT, "content": {"role": "model", "parts": [{"text": "Nothing."}]}})})
        session.commit()
        session.close()
        resp = read(limit=1)
        self.assertEqual(resp.status_code, 200, resp.text)
        latest = resp.json()
        (event,) = latest["events"]
        self.assertEqual((event["id"], event["invocationId"], event["author"], event["content"]["parts"]),
                         ("e-2", "inv-2", AGENT, [{"text": "Nothing."}]))
        earlier = read(limit=1, before=latest["before"]).json()
        self.assertEqual([e["id"] for e in earlier["events"]], [f"e-{SESSION_ID}"])
        self.assertIsNone(earlier["before"])
        self.assertEqual(read(session="s-theirs").status_code, 404)


SKILL_MD = "---\nname: refunds\ndescription: How refunds work\n---\n\nAsk for the invoice."


class TestAdminClient(_DesktopClient):
    """
    What MATE Workroom calls for an owner or admin of the workspace (#672, 3.6): the
    agents, their memory blocks, the projects, the skills and the limits. A member
    gets 403 from each.
    """

    def setUp(self):
        super().setUp()
        self._role("admin")
        session = database_client.get_database_client().get_session()
        session.add(Workspace(id=2, name="Other", slug="other"))
        session.add(Project(id=2, name="Theirs", workspace_id=2))
        session.add(AgentConfig(id=50, name="their_bot", type="llm", instruction="Help.", project_id=2))
        session.commit()
        session.close()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        dashboard = auth_server.dashboard_server
        shutil.copytree(dashboard.project_root / "shared" / "template_agent",
                        Path(folder.name) / "shared" / "template_agent")
        patcher = patch.object(dashboard, "project_root", Path(folder.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _role(self, role: str) -> None:
        session = database_client.get_database_client().get_session()
        session.query(WorkspaceMember).filter_by(user_id=MEMBER).update({"role": role})
        session.commit()
        session.close()

    def _agent_server(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/api/reload-agent/"):
            self.agent_server_saw.append((request.method, request.url.path, None))
            return httpx.Response(200, json={"success": True, "message": "Reloaded"})
        return super()._agent_server(request)

    def _call(self, method: str, path: str, status: int = 200, **kwargs):
        resp = self.client.request(method, f"/dashboard/api/{path}", headers=self._headers(), **kwargs)
        self.assertEqual(resp.status_code, status, resp.text)
        return resp.json()

    def _agent(self, name: str = AGENT) -> dict:
        (config,) = [c for c in self._call("GET", "agents")["configs"] if c["name"] == name]
        return config

    def test_a_member_may_not(self):
        self._role("member")
        for method, path in (("GET", "agents"), ("POST", "agents"), ("PUT", "agents/1"), ("DELETE", "agents/1"),
                             ("POST", "agents/generate"), ("POST", f"agents/{AGENT}/create-folder"),
                             ("POST", f"agents/{AGENT}/reinitialize"), ("GET", f"agents/{AGENT}/memory-blocks"),
                             ("GET", "projects"), ("GET", "skills"), ("GET", "skills/catalog"), ("POST", "skills"),
                             ("GET", "rate-limits"), ("GET", "rate-limits/usage")):
            with self.subTest(f"{method} {path}"):
                self._call(method, path, 403)

    # Agents

    def test_projects(self):
        (project,) = self._call("GET", "projects")["projects"]
        self.assertEqual((project["id"], project["name"]), (1, "Default"))
        self.assertIn("description", project)

    def test_agents_are_the_workspaces(self):
        (config,) = self._call("GET", "agents")["configs"]
        self.assertEqual((config["name"], config["type"], config["project_id"], config["parent_agents"]),
                         (AGENT, "llm", 1, []))

    def test_an_agent_sent_back_as_it_was_read_stays_as_it_was(self):
        """The form has no partial update. A new column belongs in it, and here, or among
        what the server keeps by itself; else an older app would clear it."""
        # Every field the form takes, as the app sends them
        kept = {"id", "created_at", "updated_at", "conversation_retention_confirmed"}
        stored = {
            "name": AGENT, "type": "llm", "project_id": 1, "model_name": "gemini/gemini-3.5-flash-lite",
            "model_base_url": "https://models.example/v1", "model_api_key": "sk-secret",
            "fallback_model": "openai/gpt-5-mini", "ai_disclosure": "This is an AI.", "ai_disclosure_waiver": None,
            "description": "Answers questions", "instruction": "Help.", "parent_agents": "[]",
            "allowed_for_roles": '["user"]', "tool_config": json.dumps({"client_tools": True}),
            "mcp_servers_config": json.dumps({"mcpServers": {"crm": {
                "url": "https://crm.example/mcp", "headers": {"Authorization": "Bearer secret"}}}}),
            "planner_config": '{"thinking_budget": 10}', "generate_content_config": '{"temperature": 0.2}',
            "input_schema": '{"type": "object"}', "output_schema": '{"type": "object"}', "include_contents": "none",
            "guardrail_config": '{"guardrails": []}', "max_iterations": 3, "disabled": True, "hardcoded": True,
            "expose_as_model": True, "debug_mode": True}
        self.assertEqual({c.name for c in AgentConfig.__table__.columns} - kept, set(stored))
        session = database_client.get_database_client().get_session()
        row = session.query(AgentConfig).filter_by(name=AGENT).one()
        for field, value in stored.items():
            setattr(row, field, value)
        session.commit()
        session.close()

        read = self._agent()
        self.assertNotIn("secret", json.dumps(read))
        form = {}
        for field in stored:
            value = read[field]
            if value is not None:
                form[field] = value if isinstance(value, str) else json.dumps(value)
        saved = self._call("PUT", f"agents/{read['id']}", data=form)
        self.assertTrue(saved["success"], saved)
        self.assertEqual({k: v for k, v in self._agent().items() if k != "updated_at"},
                         {k: v for k, v in read.items() if k != "updated_at"})
        session = database_client.get_database_client().get_session()
        row = session.query(AgentConfig).filter_by(name=AGENT).one()
        self.assertEqual(row.model_api_key, "sk-secret")
        self.assertIn("Bearer secret", row.mcp_servers_config)
        session.close()
        self.assertIn(("POST", f"/api/reload-agent/{AGENT}", None), self.agent_server_saw)

    def test_making_and_deleting_an_agent(self):
        form = {"name": "clerk", "type": "llm", "project_id": "1", "description": "Files things",
                "instruction": "File it.", "parent_agents": "[]", "tool_config": '{"client_tools": true}',
                "disabled": "false", "hardcoded": "false", "expose_as_model": "false", "debug_mode": "false"}
        self.assertTrue(self._call("POST", "agents", data=form)["success"])
        config = self._agent("clerk")
        self.assertEqual((config["description"], config["instruction"]), ("Files things", "File it."))
        self.assertIs(self._call("POST", "agents/clerk/reinitialize")["success"], True)
        self.assertIs(self._call("POST", "agents/clerk/create-folder")["success"], True)
        # Again, which isn't an error
        self.assertIs(self._call("POST", "agents/clerk/create-folder")["skipped"], True)
        for missing in ("description", "instruction"):
            self._call("POST", "agents", 400, data={**form, "name": "other", missing: ""})
        self._call("POST", "agents", 404, data={**form, "name": "other", "project_id": "2"})
        deleted = self._call("DELETE", f"agents/{config['id']}?delete_folder=true")
        self.assertIs(deleted["success"], True)
        self.assertEqual([c["name"] for c in self._call("GET", "agents")["configs"]], [AGENT])
        self._call("DELETE", "agents/50", 404)

    def test_a_drafted_agent(self):
        draft = {"name": "clerk", "type": "llm", "description": "Files things", "instruction": "File it.",
                 "model_name": "", "skills": [], "tool_config": {}, "generator_model": "m", "left_out": []}
        with patch("shared.utils.agent_generator.generate", return_value=draft):
            answer = self._call("POST", "agents/generate", json={"prompt": "Files things", "project_id": 1})
        self.assertEqual({k: answer[k] for k in draft if k != "left_out"},
                         {k: v for k, v in draft.items() if k != "left_out"})
        self.assertIsInstance(answer["notes"], list)
        self._call("POST", "agents/generate", 400, json={})

    # Memory blocks

    def test_memory_blocks(self):
        path = f"agents/{AGENT}/memory-blocks"
        # An agent without them answers 200 too
        refused = self._call("GET", path)
        self.assertIs(refused["success"], False)
        self.assertIsInstance(refused["error"], str)
        session = database_client.get_database_client().get_session()
        session.query(AgentConfig).filter_by(name=AGENT).update({"tool_config": '{"memory_blocks": true}'})
        session.commit()
        session.close()
        self.assertIs(self._call("POST", path, data={
            "label": "hours", "value": "9 to 5", "description": "When we work", "character_limit": "100",
            "read_only": "true", "preserve_on_migration": "false"})["success"], True)
        (block,) = self._call("GET", f"{path}?label_search=hour&value_search=9")["blocks"]
        self.assertEqual((block["label"], block["value"], block["description"]), ("hours", "9 to 5", "When we work"))
        self.assertEqual((block["metadata"]["limit"], block["metadata"]["read_only"]), (100, True))
        for field in ("block_id", "created_at", "updated_at"):
            self.assertIn(field, block)
        one = f"{path}/{block['block_id']}"
        self.assertIs(self._call("PUT", one, data={
            "value": "8 to 4", "read_only": "false", "preserve_on_migration": "false"})["success"], True)
        (block,) = self._call("GET", path)["blocks"]
        self.assertEqual((block["value"], block["description"]), ("8 to 4", "When we work"))
        self.assertFalse((block["metadata"] or {}).get("read_only"))
        self.assertIs(self._call("DELETE", one)["success"], True)
        self.assertEqual(self._call("GET", path)["blocks"], [])
        self._call("GET", "agents/their_bot/memory-blocks", 404)

    # Skills

    def test_skills(self):
        made = self._call("POST", "skills", json={"skill_md": SKILL_MD, "files": {"references/a.md": "A"}})["skill"]
        self.assertEqual((made["name"], made["description"], made["version"], made["skill_md"], made["files"]),
                         ("refunds", "How refunds work", 1, SKILL_MD, {"references/a.md": "A"}))
        (listed,) = self._call("GET", "skills")["skills"]
        self.assertNotIn("skill_md", listed)
        for field in ("id", "name", "description", "version", "updated_at"):
            self.assertIn(field, listed)
        self.assertEqual(self._call("GET", f"skills/{made['id']}")["skill"], made)
        changed = self._call("PUT", f"skills/{made['id']}", json={"skill_md": SKILL_MD + " Then pay.", "files": {}})
        self.assertEqual((changed["skill"]["version"], changed["skill"]["files"]), (2, {}))
        self.assertEqual(changed["agents"], [])
        self._call("POST", "skills", 400, json={"skill_md": "no frontmatter", "files": {}})

        session = database_client.get_database_client().get_session()
        agent = session.query(AgentConfig).filter_by(name=AGENT)
        agent.update({"tool_config": '{"skills": ["refunds"]}'})
        session.commit()
        self._call("DELETE", f"skills/{made['id']}", 409)  # an agent has it
        agent.update({"tool_config": None})
        session.commit()
        session.close()
        self._call("DELETE", f"skills/{made['id']}")
        self._call("GET", f"skills/{made['id']}", 404)

    def test_the_skill_catalog(self):
        item = self._call("GET", "skills/catalog")["skills"][0]
        for field in ("name", "description", "skill_md", "files"):
            self.assertTrue(field in item, field)
        self.assertIs(item["in_workspace"], False)

    def test_a_drafted_skill(self):
        draft = {"skill_md": SKILL_MD, "files": {}, "model": "m", "left_out": []}
        with patch("shared.utils.skill_generator.generate", return_value=draft):
            answer = self._call("POST", "skills/generate", json={"request": "How refunds work"})
        self.assertEqual((answer["model"], answer["check"]["skill_md"], answer["check"]["errors"]),
                         ("m", SKILL_MD, []))
        self.assertIsInstance(answer["check"]["notes"], list)
        self._call("POST", "skills/generate", 400, json={})

    # Limits

    def test_a_persons_limits(self):
        session = database_client.get_database_client().get_session()
        session.add(RateLimitConfig(scope="user", scope_id=MEMBER, workspace_id=1, tokens_per_day=1000))
        session.add(TokenUsageLog(request_id="r-1", session_id=SESSION_ID, user_id=MEMBER, agent_name=AGENT,
                                  model_name="gemini/gemini-3.5-flash-lite", prompt_tokens=120, response_tokens=30,
                                  cost_usd=0.001, status="SUCCESS", timestamp=datetime.now(timezone.utc),
                                  project_id=1, workspace_id=1))
        session.commit()
        session.close()
        (config,) = self._call("GET", "rate-limits?scope=user")["configs"]
        self.assertEqual((config["scope"], config["scope_id"], config["tokens_per_day"]), ("user", MEMBER, 1000))
        for field in ("requests_per_minute", "tokens_per_hour", "tokens_per_month", "max_tokens_per_request",
                      "usd_per_day", "usd_per_month", "action_on_limit"):
            self.assertIn(field, config)
        usage = self._call("GET", f"rate-limits/usage?user_id={MEMBER}")
        self.assertEqual((usage["tokens_last_day"], usage["usd_last_day"]), (150, 0.001))
        for field in ("requests_last_min", "tokens_last_hour", "tokens_last_month", "usd_last_month"):
            self.assertIn(field, usage)


if __name__ == "__main__":
    unittest.main()
