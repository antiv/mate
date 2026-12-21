#!/usr/bin/env python3
"""
Signing in from an app (#498, 9.1), on the real auth server: the browser
page, the code with PKCE, the tokens and their refresh, and the token on the dashboard
API, the agent proxy and the OpenAI API, as its person, in the workspace the request
names (shared/test/test_cross_workspace.py's two workspaces).
"""

import base64
import hashlib
import os
import re
import secrets
import unittest
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi.testclient import TestClient

from shared.test.test_cross_workspace import (
    A, A_ROOT, ALICE, B, B_ROOT, BOB, _platform_admin, _signed_in, _TwoWorkspaces, auth_server,
)
from server import app_tokens, auth
from server.request_context import WORKSPACE_HEADER
from shared.utils.models import AppAuthorizationCode, AppToken, AuditLog, User

REDIRECT = "http://127.0.0.1:53682/callback"


def _pkce() -> Dict[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return {"verifier": verifier, "challenge": challenge}


def _authorize_query(pkce: Dict[str, str], **overrides: str) -> Dict[str, str]:
    return {"response_type": "code", "client_id": "mate-desktop", "redirect_uri": REDIRECT,
            "code_challenge": pkce["challenge"], "code_challenge_method": "S256",
            "state": "s-1", "device_name": "Ana's MacBook", **overrides}


class _AppSignIn(_TwoWorkspaces):

    def setUp(self):
        super().setUp()
        self.reached: List[str] = []

        def agent_server(request: httpx.Request) -> httpx.Response:
            self.reached.append(request.url.path)
            if request.url.path == "/list-apps":
                return httpx.Response(200, json=[A_ROOT, B_ROOT])
            return httpx.Response(200, json={"ok": True})

        # The fixture's app of bob's, for test_cross_workspace.py: these tests sign in their own
        session = self.Session()
        session.query(AppToken).delete()
        session.commit()
        session.close()

        transport = httpx.MockTransport(agent_server)
        real_client = httpx.AsyncClient
        patcher = patch.object(httpx, "AsyncClient",
                               lambda *a, **kw: real_client(transport=transport, timeout=kw.get("timeout")))
        patcher.start()
        self.addCleanup(patcher.stop)

    def browser(self, user_id: Optional[str]) -> TestClient:
        return TestClient(auth_server.app, cookies=_signed_in(user_id) if user_id else None)

    def allow(self, user_id: str, pkce: Dict[str, str], decision: str = "allow", **overrides: str) -> Dict:
        """The person allows (or denies) the app in the browser: the redirect's query."""
        browser = self.browser(user_id)
        page = browser.get("/auth/app/authorize", params=_authorize_query(pkce, **overrides))
        self.assertEqual(page.status_code, 200, page.text)
        self.assertEqual(page.headers["x-frame-options"], "DENY")
        nonce = re.search(r'name="nonce" value="([^"]+)"', page.text).group(1)
        answer = browser.post("/auth/app/authorize", data={"nonce": nonce, "decision": decision},
                              follow_redirects=False)
        self.assertEqual(answer.status_code, 303, answer.text)
        location = urlsplit(answer.headers["location"])
        self.assertEqual(f"{location.scheme}://{location.netloc}{location.path}", REDIRECT)
        return {k: v[0] for k, v in parse_qs(location.query).items()}

    def exchange(self, code: str, pkce: Dict[str, str], **overrides: str):
        return self.client.post("/auth/app/token", data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
            "client_id": "mate-desktop", "code_verifier": pkce["verifier"], **overrides})

    def sign_in(self, user_id: str) -> Dict[str, str]:
        pkce = _pkce()
        response = self.exchange(self.allow(user_id, pkce)["code"], pkce)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def refresh(self, refresh_token: str, client_id: str = "mate-desktop"):
        return self.client.post("/auth/app/token", json={
            "grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": client_id})

    def rows(self, model) -> list:
        session = self.Session()
        try:
            return session.query(model).all()
        finally:
            session.close()


class TestTheBrowserPage(_AppSignIn):

    def test_signed_out_goes_to_the_login_page_and_comes_back_to_the_request(self):
        pkce = _pkce()
        browser = self.browser(None)
        response = browser.get("/auth/app/authorize", params=_authorize_query(pkce), follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/login?redirect=%2Fauth%2Fapp%2Fauthorize")
        # Signed in with the form now, the request is still in the session
        self.assertEqual(browser.post("/auth/token", headers=_platform_admin()).status_code, 200)
        page = browser.get("/auth/app/authorize")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Ana&#39;s MacBook", page.text)
        self.assertIn(auth.AUTH_USERNAME, page.text)

    def test_a_redirect_that_is_not_loopback_is_never_followed(self):
        for uri in ("https://evil.example/cb", "http://localhost:5000/cb", "http://127.0.0.1/cb",
                    "http://user@127.0.0.1:5000/cb", "http://127.0.0.1:5000/cb#x",
                    "http://127.0.0.1.evil.example:5000/cb", "http://[::2]:5000/cb"):
            with self.subTest(uri):
                response = self.browser(ALICE).get("/auth/app/authorize", follow_redirects=False,
                                                   params=_authorize_query(_pkce(), redirect_uri=uri))
                self.assertEqual(response.status_code, 400)
                self.assertNotIn("location", response.headers)
        self.assertTrue(app_tokens.valid_redirect("http://[::1]:5000/cb?x=1"))

    def test_other_wrong_requests(self):
        for overrides in ({"code_challenge_method": "plain"}, {"code_challenge": "short"},
                          {"response_type": "token"}, {"client_id": "Mate Desktop"},
                          {"state": "x" * 501}):
            with self.subTest(overrides):
                response = self.browser(ALICE).get("/auth/app/authorize",
                                                   params=_authorize_query(_pkce(), **overrides))
                self.assertEqual(response.status_code, 400)

    def test_deny(self):
        answer = self.allow(ALICE, _pkce(), decision="deny")
        self.assertEqual(answer, {"error": "access_denied", "state": "s-1"})
        self.assertEqual(self.rows(AppAuthorizationCode), [])

    def test_the_answer_needs_the_pages_nonce(self):
        browser = self.browser(ALICE)
        browser.get("/auth/app/authorize", params=_authorize_query(_pkce()))
        response = browser.post("/auth/app/authorize", data={"nonce": "guess", "decision": "allow"},
                                follow_redirects=False)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.rows(AppAuthorizationCode), [])

    def test_a_pending_user_is_sent_back_refused(self):
        session = self.Session()
        session.add(User(user_id="new@x.example", roles='["pending"]'))
        session.commit()
        session.close()
        response = self.browser("new@x.example").get("/auth/app/authorize", follow_redirects=False,
                                                      params=_authorize_query(_pkce()))
        self.assertEqual(response.status_code, 303)
        self.assertIn("error=access_denied", response.headers["location"])

    def test_a_token_cannot_allow_an_app(self):
        tokens = self.sign_in(ALICE)
        response = self.client.get("/auth/app/authorize", params=_authorize_query(_pkce()),
                                   headers={"Authorization": f"Bearer {tokens['access_token']}"},
                                   follow_redirects=False)
        self.assertEqual(response.headers["location"], "/login?redirect=%2Fauth%2Fapp%2Fauthorize")



class TestPhoneApps(_AppSignIn):
    """A phone app is sent back on its own scheme or a claimed https address
    (#587, 3.3; antiv/mate_workroom#5)."""

    SCHEME = "rs.antonijevic.mate.desktop:/oauth/callback"

    def test_which_addresses(self):
        with patch.dict(os.environ, {"APP_REDIRECT_URLS": "https://app.example/cb, https://links.example/mate/",
                                     "APP_REDIRECT_SCHEMES": "rs.antonijevic.mate.desktop"}):
            for uri in (self.SCHEME, "rs.antonijevic.mate.desktop:///cb", "RS.Antonijevic.Mate.Desktop:/cb?x=1",
                        "https://app.example/cb", "https://links.example/mate/auth"):
                self.assertTrue(app_tokens.valid_redirect(uri), uri)
            for uri in ("rs.antonijevic.mate.desktop://evil.example/cb", "rs.antonijevic.mate.desktop:cb",
                        "rs.antonijevic.mate.desktop:/cb#x", "com.other.app:/cb", "javascript:/alert(1)",
                        "https://app.example/cb2", "https://app.example/cb/x", "https://links.example/mate",
                        "https://links.example/matex/a", "https://user@links.example/mate/a",
                        "https://app.example.evil.example/cb", "http://app.example/cb", "data:/x"):
                self.assertFalse(app_tokens.valid_redirect(uri), uri)
        # Unset, no scheme is allowed
        with patch.dict(os.environ, {}):
            os.environ.pop("APP_REDIRECT_SCHEMES", None)
            self.assertEqual(app_tokens.redirect_schemes(), [])
            self.assertFalse(app_tokens.valid_redirect(self.SCHEME))
        # A scheme that is no reverse domain is ignored
        with patch.dict(os.environ, {"APP_REDIRECT_SCHEMES": "com.example.app, myapp, javascript"}):
            self.assertEqual(app_tokens.redirect_schemes(), ["com.example.app"])
            self.assertTrue(app_tokens.valid_redirect("com.example.app:/cb"))
            self.assertFalse(app_tokens.valid_redirect(self.SCHEME))
            self.assertFalse(app_tokens.valid_redirect("myapp:/cb"))
        with patch.dict(os.environ, {"APP_REDIRECT_SCHEMES": ""}):
            self.assertFalse(app_tokens.valid_redirect(self.SCHEME))
            self.assertTrue(app_tokens.valid_redirect(REDIRECT))

    def test_a_phone_app_signs_in_on_its_scheme(self):
        patcher = patch.dict(os.environ, {"APP_REDIRECT_SCHEMES": "rs.antonijevic.mate.desktop"})
        patcher.start()
        self.addCleanup(patcher.stop)
        pkce = _pkce()
        browser = self.browser(ALICE)
        page = browser.get("/auth/app/authorize", params=_authorize_query(
            pkce, redirect_uri=self.SCHEME, client_id="mate-mobile"))
        self.assertEqual(page.status_code, 200, page.text)
        nonce = re.search(r'name="nonce" value="([^"]+)"', page.text).group(1)
        answer = browser.post("/auth/app/authorize", data={"nonce": nonce, "decision": "allow"},
                              follow_redirects=False)
        self.assertEqual(answer.status_code, 303, answer.text)
        location = answer.headers["location"]
        self.assertTrue(location.startswith(self.SCHEME + "?code="), location)
        code = parse_qs(urlsplit(location).query)["code"][0]
        response = self.exchange(code, pkce, redirect_uri=self.SCHEME, client_id="mate-mobile")
        self.assertEqual(response.status_code, 200, response.text)


class TestTheCode(_AppSignIn):

    def test_tokens_for_a_code_once(self):
        pkce = _pkce()
        code = self.allow(ALICE, pkce)["code"]
        response = self.exchange(code, pkce)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        tokens = response.json()
        self.assertEqual(set(tokens), {"access_token", "token_type", "expires_in", "refresh_token"})
        self.assertTrue(tokens["access_token"].startswith("mate_at_"))
        self.assertEqual(tokens["expires_in"], app_tokens.ACCESS_SECONDS)
        # Only hashes are kept
        row, = self.rows(AppToken)
        self.assertEqual((row.user_id, row.device_name), (ALICE, "Ana's MacBook"))
        self.assertNotIn(tokens["access_token"], (row.access_hash, row.refresh_hash))
        # Used once
        again = self.exchange(code, pkce)
        self.assertEqual((again.status_code, again.json()["error"]), (400, "invalid_grant"))
        # Audited
        audit, = [a for a in self.rows(AuditLog) if a.action == "app.sign_in"]
        self.assertEqual((audit.actor, audit.resource_type, audit.resource_id), (ALICE, "app", str(row.id)))

    def test_the_code_needs_its_verifier_client_and_redirect(self):
        for overrides in ({"code_verifier": _pkce()["verifier"]}, {"client_id": "other-app"},
                          {"redirect_uri": "http://127.0.0.1:1/callback"}, {"code_verifier": "short"}):
            with self.subTest(overrides):
                pkce = _pkce()
                code = self.allow(ALICE, pkce)["code"]
                response = self.exchange(code, pkce, **overrides)
                self.assertEqual(response.status_code, 400)
                # A wrong try uses the code up
                self.assertEqual(self.exchange(code, pkce).status_code, 400)
        self.assertEqual(self.rows(AppToken), [])

    def test_an_expired_code(self):
        pkce = _pkce()
        code = self.allow(ALICE, pkce)["code"]
        session = self.Session()
        session.query(AppAuthorizationCode).update(
            {"expires_at": datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)})
        session.commit()
        session.close()
        self.assertEqual(self.exchange(code, pkce).status_code, 400)

    def test_wrong_grants(self):
        self.assertEqual(self.client.post("/auth/app/token", data={"grant_type": "password"}).json()["error"],
                         "unsupported_grant_type")
        self.assertEqual(self.client.post("/auth/app/token", content=b"[1]",
                                          headers={"content-type": "application/json"}).status_code, 400)


class TestTheRefresh(_AppSignIn):

    def test_a_refresh_replaces_both_tokens(self):
        first = self.sign_in(ALICE)
        response = self.refresh(first["refresh_token"])
        self.assertEqual(response.status_code, 200, response.text)
        second = response.json()
        self.assertNotEqual(second["access_token"], first["access_token"])
        bearer = lambda t: {"Authorization": f"Bearer {t['access_token']}"}
        self.assertEqual(self.client.get("/v1/models", headers=bearer(first)).status_code, 401)
        self.assertEqual(self.client.get("/v1/models", headers=bearer(second)).status_code, 200)
        self.assertEqual(self.refresh(second["refresh_token"], client_id="other-app").status_code, 400)

    def _age_refresh(self, seconds: int = 60) -> None:
        """As if the last refresh was seconds ago, past REUSE_GRACE_SECONDS."""
        session = self.Session()
        session.query(AppToken).update(
            {"refreshed_at": datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=seconds)})
        session.commit()
        session.close()

    def _signed_out_for_reuse(self) -> bool:
        return not self.rows(AppToken) and any(
            a.action == "app.revoke" and a.details and "reused" in str(a.details) for a in self.rows(AuditLog))

    def test_a_replaced_refresh_token_used_again_signs_the_app_out(self):
        first = self.sign_in(ALICE)
        second = self.refresh(first["refresh_token"]).json()
        self._age_refresh()
        self.assertEqual(self.refresh(first["refresh_token"]).status_code, 400)
        self.assertTrue(self._signed_out_for_reuse())
        self.assertEqual(self.refresh(second["refresh_token"]).status_code, 400)

    def test_any_earlier_refresh_token_signs_the_app_out(self):
        # A copy refreshed twice: the app's own token is two replacements old
        first = self.sign_in(ALICE)
        second = self.refresh(first["refresh_token"]).json()
        third = self.refresh(second["refresh_token"]).json()
        self.assertEqual(self.refresh(first["refresh_token"]).status_code, 400)
        self.assertTrue(self._signed_out_for_reuse())
        self.assertEqual(self.refresh(third["refresh_token"]).status_code, 400)

    def test_the_same_app_refreshing_twice_at_once(self):
        first = self.sign_in(ALICE)
        second = self.refresh(first["refresh_token"]).json()
        # The other request, a moment later: refused, and the app stays signed in
        self.assertEqual(self.refresh(first["refresh_token"]).status_code, 400)
        self.assertEqual(len(self.rows(AppToken)), 1)
        self.assertEqual(self.refresh(second["refresh_token"]).status_code, 200)

    def test_every_refresh_token_of_a_sign_in_names_it(self):
        first = self.sign_in(ALICE)
        second = self.refresh(first["refresh_token"]).json()
        family = first["refresh_token"][len("mate_rt_"):].split(".")[0]
        self.assertTrue(second["refresh_token"].startswith(f"mate_rt_{family}."))
        self.assertNotEqual(family, self.sign_in(ALICE)["refresh_token"][len("mate_rt_"):].split(".")[0])

    def test_a_refresh_token_without_a_sign_in(self):
        self.sign_in(ALICE)
        for token in ("mate_rt_nofamily", "mate_rt_unknown.secret", "mate_rt_.x", "x"):
            self.assertEqual(self.refresh(token).status_code, 400, token)
        self.assertEqual(len(self.rows(AppToken)), 1)

    def test_signing_out_with_the_other_routes(self):
        # DELETE /auth/token and /auth/logout with an app's token sign the app out
        for method, path in (("DELETE", "/auth/token"), ("POST", "/auth/logout")):
            tokens = self.sign_in(ALICE)
            bearer = {"Authorization": f"Bearer {tokens['access_token']}"}
            with patch("server.auth_routes.logout_basic_auth") as logout_basic:
                self.assertEqual(self.client.request(method, path, headers=bearer).status_code, 200)
            self.assertEqual(self.rows(AppToken), [], path)
            self.assertEqual(self.client.get("/v1/models", headers=bearer).status_code, 401)
            # Never the built-in account's sign-in
            logout_basic.assert_not_called()

    def test_an_expired_access_token(self):
        tokens = self.sign_in(ALICE)
        session = self.Session()
        session.query(AppToken).update(
            {"access_expires_at": datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)})
        session.commit()
        session.close()
        self.assertEqual(self.client.get("/v1/models", headers={
            "Authorization": f"Bearer {tokens['access_token']}"}).status_code, 401)
        self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 200)

    def test_revoke(self):
        tokens = self.sign_in(ALICE)
        self.assertEqual(self.client.post("/auth/app/revoke", data={"token": tokens["refresh_token"]}).status_code,
                         200)
        self.assertEqual(self.rows(AppToken), [])
        self.assertEqual(self.client.get("/v1/models", headers={
            "Authorization": f"Bearer {tokens['access_token']}"}).status_code, 401)
        self.assertTrue(any(a.action == "app.revoke" for a in self.rows(AuditLog)))
        # Not a token: no error
        self.assertEqual(self.client.post("/auth/app/revoke", data={"token": "x"}).status_code, 200)


class TestTheTokenIsItsPerson(_AppSignIn):

    def bearer(self, user_id: str, workspace_id: Optional[int] = None) -> Dict[str, str]:
        headers = {"Authorization": f"Bearer {self.sign_in(user_id)['access_token']}"}
        if workspace_id is not None:
            headers[WORKSPACE_HEADER] = str(workspace_id)
        return headers

    def test_a_member_is_no_admin(self):
        alice = self.bearer(ALICE)
        self.assertEqual(self.client.get("/dashboard/api/workspaces", headers=alice).status_code, 200)
        self.assertEqual(self.client.get("/dashboard/api/agents", headers=alice).status_code, 403)
        # The proxy pins a member to their own user id
        run = {"app_name": A_ROOT, "user_id": BOB, "session_id": "s",
               "new_message": {"role": "user", "parts": [{"text": "hi"}]}}
        self.assertEqual(self.client.post("/run_sse", json=run, headers=alice).status_code, 403)
        self.assertEqual(self.client.post("/run_sse", json={**run, "user_id": ALICE}, headers=alice).status_code,
                         200)
        self.assertEqual(self.client.get("/list-apps", headers=alice).json(), [A_ROOT])

    def test_the_workspace_comes_from_the_header(self):
        bob = self.bearer(BOB)
        # bob's only workspace is B: his default, and A is not his
        self.assertEqual(self.client.get("/list-apps", headers=bob).json(), [B_ROOT])
        self.assertEqual(self.client.get("/list-apps", headers={**bob, WORKSPACE_HEADER: str(A)}).status_code,
                         404)
        self.assertEqual(self.client.get("/v1/models", headers={**bob, WORKSPACE_HEADER: str(A)}).status_code,
                         404)
        models = self.client.get("/v1/models", headers=bob).json()["data"]
        self.assertEqual([m["id"] for m in models], [B_ROOT])
        run = {"app_name": A_ROOT, "user_id": BOB, "session_id": "s",
               "new_message": {"role": "user", "parts": [{"text": "hi"}]}}
        self.assertEqual(self.client.post("/run_sse", json=run, headers=bob).status_code, 403)
        self.assertNotIn("/run_sse", self.reached)

    def test_an_admin_is_an_admin(self):
        session = self.Session()
        session.add(User(user_id="root@x.example", roles='["admin"]'))
        session.commit()
        session.close()
        admin = self.bearer("root@x.example", B)
        self.assertEqual(self.client.get("/dashboard/api/agents", headers=admin).status_code, 200)
        self.assertIn(B_ROOT, self.client.get("/list-apps", headers=admin).json())

    def test_a_user_who_turns_pending_or_is_deleted_is_refused(self):
        headers = self.bearer(ALICE)
        session = self.Session()
        session.query(User).filter_by(user_id=ALICE).update({"roles": '["pending"]'})
        session.commit()
        session.close()
        self.assertEqual(self.client.get("/v1/models", headers=headers).status_code, 401)
        self.assertEqual(self.client.get("/dashboard/api/workspaces", headers=headers).status_code, 401)
        self.assertEqual(self.client.get("/list-apps", headers=headers).status_code, 401)

        bob = self.bearer(BOB)
        self.assertEqual(self.client.delete(f"/dashboard/api/users/{BOB}",
                                            headers=_platform_admin(B)).status_code, 200)
        self.assertEqual([r.user_id for r in self.rows(AppToken)], [ALICE])
        self.assertEqual(self.client.get("/v1/models", headers=bob).status_code, 401)

    def test_a_wrong_token(self):
        headers = {"Authorization": "Bearer mate_at_nothing"}
        self.assertEqual(self.client.get("/v1/models", headers=headers).status_code, 401)
        self.assertEqual(self.client.get("/list-apps", headers=headers).status_code, 401)
        self.assertEqual(self.client.get("/dashboard/api/workspaces", headers=headers).status_code, 401)


class TestConnectedApps(_AppSignIn):

    def test_the_person_lists_and_signs_out_their_own_apps(self):
        laptop = self.sign_in(ALICE)
        self.sign_in(ALICE)
        bobs = self.sign_in(BOB)
        alice = self.browser(ALICE)
        listed = alice.get("/dashboard/api/apps")
        self.assertEqual(listed.status_code, 200, listed.text)
        apps = listed.json()["apps"]
        self.assertEqual(len(apps), 2)
        self.assertEqual(set(apps[0]), {"id", "client_id", "device_name", "created_at", "last_used_at"})
        self.assertEqual(apps[0]["device_name"], "Ana's MacBook")
        self.assertTrue(apps[0]["last_used_at"].endswith("+00:00"))
        bob_app = next(r.id for r in self.rows(AppToken) if r.user_id == BOB)
        # Not hers to sign out, whoever asks
        self.assertEqual(alice.delete(f"/dashboard/api/apps/{bob_app}").status_code, 404)
        self.assertEqual(self.client.delete(f"/dashboard/api/apps/{bob_app}",
                                            headers=_platform_admin(B)).status_code, 404)
        self.assertEqual(self.client.get("/v1/models", headers={
            "Authorization": f"Bearer {bobs['access_token']}"}).status_code, 200)
        # Her own
        own = next(a["id"] for a in apps if a["id"] == min(x["id"] for x in apps))
        self.assertEqual(alice.delete(f"/dashboard/api/apps/{own}").status_code, 200)
        self.assertEqual(len(alice.get("/dashboard/api/apps").json()["apps"]), 1)
        self.assertEqual(self.client.get("/v1/models", headers={
            "Authorization": f"Bearer {laptop['access_token']}"}).status_code, 401)
        revoked, = [a for a in self.rows(AuditLog) if a.action == "app.revoke"]
        self.assertEqual((revoked.actor, revoked.resource_id), (ALICE, str(own)))
        self.assertIn("connected apps", str(revoked.details))

    def test_signed_out_is_401(self):
        self.assertEqual(self.browser(None).get("/dashboard/api/apps").status_code, 401)


if __name__ == "__main__":
    unittest.main()
