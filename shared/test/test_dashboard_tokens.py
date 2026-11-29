#!/usr/bin/env python3
"""
Personal access tokens from the account menu.

Only an admin could create one: the authz middleware refused POST
/dashboard/api/tokens to everyone else, although the API accepts a token of any
user with a role in ALLOWED_API_ROLES (default admin, developer). Users with such
a role now create and revoke their own tokens; the menu offers Personal Tokens
only to them.
"""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from shared.utils.dashboard.dashboard_server import DashboardServer
from shared.test.request_context_helpers import as_caller


class TestDashboardTokens(unittest.TestCase):

    def setUp(self):
        db = MagicMock()
        p = patch("shared.utils.database_client.get_database_client", return_value=db)
        p.start()
        self.addCleanup(p.stop)
        self.app = FastAPI()
        self.app.add_middleware(SessionMiddleware, secret_key="test")
        self.server = DashboardServer(self.app, Path(__file__).resolve().parent.parent.parent)
        self.server.db_client = db
        self.server._get_all_agent_configs = lambda **kwargs: []
        self.server._caller_access = lambda ctx: None
        self.client = TestClient(self.app)

    def _as(self, *, admin: bool = False, roles=("user",)):
        """Patch the caller to be alice with these roles."""
        patches = [
            patch("server.auth.get_dashboard_auth_user", return_value="alice"),
            patch("server.auth.is_admin_user", return_value=admin),
            patch("shared.utils.user_service.get_user_service", return_value=MagicMock()),
            # Her agent roles in the current workspace
            patch("server.request_context.context_for", return_value=MagicMock(workspace_id=1)),
            patch("server.pat_auth.api_roles", return_value=list(roles)),
            patch.dict(os.environ, {"ALLOWED_API_ROLES": "developer"}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        as_caller(self.app, "alice", admin)

    def test_user_without_an_api_role_cannot_create_a_token(self):
        self._as(roles=["user"])
        r = self.client.post("/dashboard/api/tokens", json={"name": "ci"})
        self.assertEqual(r.status_code, 403)
        self.assertIn("API access", r.json()["detail"])
        self.server.db_client.get_session.assert_not_called()

    def test_user_with_an_api_role_creates_a_token(self):
        self._as(roles=["developer"])
        with patch("shared.utils.dashboard.dashboard_server.audit_service.log"):
            r = self.client.post("/dashboard/api/tokens", json={"name": "ci", "expires_in_days": 30})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["token"].startswith("mate_pat_"))
        pat = self.server.db_client.get_session.return_value.add.call_args[0][0]
        self.assertEqual(pat.user_id, "alice")
        self.assertIsNotNone(pat.expires_at)

    def test_invalid_expiry_is_a_400(self):
        self._as(roles=["developer"])
        for value in ["soon", -1, "nan", 1e12]:
            with self.subTest(value=value):
                r = self.client.post("/dashboard/api/tokens", json={"expires_in_days": value})
                self.assertEqual(r.status_code, 400)

    def test_menu_offers_tokens_to_users_with_an_api_role(self):
        self._as(roles=["developer"])
        self.assertIn("Personal Tokens", self.client.get("/dashboard/workroom").text)

    def test_menu_hides_tokens_from_other_users(self):
        self._as(roles=["user"])
        page = self.client.get("/dashboard/workroom").text
        self.assertIn("Logout", page)
        self.assertNotIn("Personal Tokens", page)

    def test_menu_offers_tokens_to_admins(self):
        self._as(admin=True, roles=[])
        self.assertIn("Personal Tokens", self.client.get("/dashboard/workroom").text)



class TestExtendToken(unittest.TestCase):
    """A token's expiry, set again from the account menu: the token stays the same."""

    def setUp(self):
        from datetime import datetime, timedelta, timezone
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from sqlalchemy.pool import StaticPool
        from shared.utils.models import Base, PersonalAccessToken

        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.addCleanup(engine.dispose)
        self.Session = sessionmaker(bind=engine)
        db = MagicMock()
        db.get_session.side_effect = lambda: self.Session()
        p = patch("shared.utils.database_client.get_database_client", return_value=db)
        p.start()
        self.addCleanup(p.stop)
        self.app = FastAPI()
        self.app.add_middleware(SessionMiddleware, secret_key="test")
        self.server = DashboardServer(self.app, Path(__file__).resolve().parent.parent.parent)
        self.server.db_client = db
        self.client = TestClient(self.app)

        past = datetime.now(timezone.utc) - timedelta(days=2)
        session = self.Session()
        tokens = [PersonalAccessToken(token_hash=h, token_prefix="mate_pat_abcd", name=n, user_id=u,
                                      workspace_id=w, expires_at=past)
                  for h, n, u, w in (("a" * 64, "client", "alice", 1), ("b" * 64, "bob's", "bob", 1),
                                     ("c" * 64, "other ws", "alice", 2))]
        session.add_all(tokens)
        session.commit()
        self.ids = {t.name: t.id for t in tokens}
        session.close()
        self.audit = patch("shared.utils.dashboard.dashboard_server.audit_service.log").start()
        self.addCleanup(patch.stopall)

    def _as(self, roles=("developer",)):
        for p in (patch("server.auth.get_dashboard_auth_user", return_value="alice"),
                  patch("server.auth.is_admin_user", return_value=False),
                  patch("shared.utils.user_service.get_user_service", return_value=MagicMock()),
                  patch("server.request_context.context_for", return_value=MagicMock(workspace_id=1)),
                  patch("server.pat_auth.api_roles", return_value=list(roles)),
                  patch.dict(os.environ, {"ALLOWED_API_ROLES": "developer"})):
            p.start()
            self.addCleanup(p.stop)
        as_caller(self.app, "alice", False)

    def _stored(self, name):
        from shared.utils.models import PersonalAccessToken
        session = self.Session()
        try:
            pat = session.get(PersonalAccessToken, self.ids[name])
            return pat.expires_at, pat.token_hash
        finally:
            session.close()

    def test_an_expired_token_is_extended_and_stays_the_same_token(self):
        from datetime import datetime, timedelta
        self._as()
        r = self.client.patch(f"/dashboard/api/tokens/{self.ids['client']}", json={"expires_in_days": 30})
        self.assertEqual(r.status_code, 200, r.text)
        expires_at, token_hash = self._stored("client")
        self.assertAlmostEqual((expires_at - datetime.utcnow()).total_seconds(), timedelta(days=30).total_seconds(),
                               delta=60)
        self.assertEqual(token_hash, "a" * 64)
        self.assertEqual(r.json()["pat"]["name"], "client")
        args, kwargs = self.audit.call_args
        self.assertEqual(args[1], "pat_extend")
        self.assertEqual(set(kwargs["details"]), {"name", "old_expires_at", "expires_at"})
        self.assertNotEqual(kwargs["details"]["old_expires_at"], kwargs["details"]["expires_at"])

    def test_null_means_it_never_expires(self):
        self._as()
        r = self.client.patch(f"/dashboard/api/tokens/{self.ids['client']}", json={"expires_in_days": None})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(self._stored("client")[0])

    def test_only_the_caller_s_own_token_of_this_workspace(self):
        self._as()
        for name in ("bob's", "other ws"):
            with self.subTest(name=name):
                before = self._stored(name)
                r = self.client.patch(f"/dashboard/api/tokens/{self.ids[name]}", json={"expires_in_days": 30})
                self.assertEqual(r.status_code, 404)
                self.assertEqual(self._stored(name), before)

    def test_a_missing_or_invalid_expiry_is_a_400(self):
        self._as()
        before = self._stored("client")
        for body in ({}, {"expires_in_days": "soon"}, {"expires_in_days": 0}, {"expires_in_days": -1},
                     {"expires_in_days": True}, {"expires_in_days": 1e12}):
            with self.subTest(body=body):
                r = self.client.patch(f"/dashboard/api/tokens/{self.ids['client']}", json=body)
                self.assertEqual(r.status_code, 400)
        self.assertEqual(self._stored("client"), before)

    def test_a_token_of_someone_without_a_users_row_gets_one(self):
        """The built-in account has no users row until it chats with an agent; a token
        refers to one."""
        from shared.utils.models import PersonalAccessToken, User
        from shared.utils.user_service import UserService
        self._as()
        service = UserService()
        service.db_client = self.server.db_client
        # The role check stays the test's; the users row is the real service's
        users = MagicMock()
        users.get_or_create_user.side_effect = service.get_or_create_user
        with patch("shared.utils.user_service.get_user_service", return_value=users):
            r = self.client.post("/dashboard/api/tokens", json={"name": "first", "expires_in_days": 30})
        self.assertEqual(r.status_code, 200, r.text)
        session = self.Session()
        try:
            self.assertIsNotNone(session.query(User).filter_by(user_id="alice").first())
            self.assertEqual(session.query(PersonalAccessToken).filter_by(name="first").one().user_id, "alice")
        finally:
            session.close()

    def test_a_user_without_an_api_role_cannot_revive_one(self):
        self._as(roles=["user"])
        before = self._stored("client")
        r = self.client.patch(f"/dashboard/api/tokens/{self.ids['client']}", json={"expires_in_days": 30})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self._stored("client"), before)


if __name__ == "__main__":
    unittest.main()
