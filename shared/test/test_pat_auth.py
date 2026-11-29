#!/usr/bin/env python3
"""
Unit tests for Personal Access Token authentication (server.pat_auth).
"""

import base64
import hashlib
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from fastapi import HTTPException

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shared.utils.models import User
from server.pat_auth import (
    DEFAULT_ALLOWED_ROLES,
    get_allowed_roles,
    dashboard_user_may_hold_token,
    get_pat_user,
    roles_allow_api,
    verify_pat_hash,
)


class TestVerifyPatHash(unittest.TestCase):

    def test_hash_matches_sha256(self):
        self.assertEqual(
            verify_pat_hash("mate_secret"),
            hashlib.sha256(b"mate_secret").hexdigest(),
        )

    def test_hash_is_deterministic(self):
        self.assertEqual(verify_pat_hash("abc"), verify_pat_hash("abc"))

    def test_different_tokens_hash_differently(self):
        self.assertNotEqual(verify_pat_hash("abc"), verify_pat_hash("abd"))


class TestGetAllowedRoles(unittest.TestCase):

    def test_default_when_env_unset(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(get_allowed_roles(), DEFAULT_ALLOWED_ROLES)

    def test_env_override_replaces_default(self):
        with patch.dict(os.environ, {"ALLOWED_API_ROLES": "analyst,auditor"}, clear=False):
            self.assertEqual(get_allowed_roles(), {"analyst", "auditor"})

    def test_env_values_are_stripped_and_lowercased(self):
        with patch.dict(os.environ, {"ALLOWED_API_ROLES": " Analyst , AUDITOR "}, clear=False):
            self.assertEqual(get_allowed_roles(), {"analyst", "auditor"})

    def test_empty_entries_are_discarded(self):
        with patch.dict(os.environ, {"ALLOWED_API_ROLES": "analyst,,  ,auditor"}, clear=False):
            self.assertEqual(get_allowed_roles(), {"analyst", "auditor"})

    def test_blank_env_falls_back_to_default(self):
        with patch.dict(os.environ, {"ALLOWED_API_ROLES": ""}, clear=False):
            self.assertEqual(get_allowed_roles(), DEFAULT_ALLOWED_ROLES)


def _request(auth_header: str = "") -> MagicMock:
    """Build a mock Request carrying an Authorization header and empty session."""
    request = MagicMock()
    request.headers = {"Authorization": auth_header} if auth_header else {}
    request.session = {}
    return request


class TestGetPatUser(unittest.TestCase):
    """Covers the authentication boundary: bad tokens must never authenticate."""

    def setUp(self):
        self.session = MagicMock()
        db = MagicMock()
        db.get_session.return_value = self.session
        self._db_patch = patch("server.pat_auth.get_database_client", return_value=db)
        self._db_patch.start()
        self.addCleanup(self._db_patch.stop)
        # The user's platform roles only: no agent roles in the request's workspace
        roles = patch("server.pat_auth.api_roles", side_effect=lambda user, workspace_id: user.get_roles())
        roles.start()
        self.addCleanup(roles.stop)

    def _call(self, request):
        return get_pat_user(request)

    def _set_token_record(self, record):
        """Point the PersonalAccessToken query at `record`."""
        self.session.query.return_value.filter_by.return_value.first.return_value = record

    def test_missing_credentials_returns_401(self):
        self._set_token_record(None)
        with self.assertRaises(HTTPException) as ctx:
            self._call(_request())
        self.assertEqual(ctx.exception.status_code, 401)

    def test_unknown_bearer_token_returns_401(self):
        self._set_token_record(None)
        with self.assertRaises(HTTPException) as ctx:
            self._call(_request("Bearer not-a-real-token"))
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertIn("Invalid", ctx.exception.detail)

    def test_expired_token_returns_401(self):
        record = MagicMock()
        record.expires_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=30)
        self._set_token_record(record)
        with self.assertRaises(HTTPException) as ctx:
            self._call(_request("Bearer expired-token"))
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertIn("expired", ctx.exception.detail.lower())

    def test_unexpired_token_authenticates_and_records_use(self):
        user = MagicMock()
        user.user_id = "alice"
        user.get_roles.return_value = ["admin"]
        record = MagicMock()
        record.expires_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1)
        record.user = user
        self._set_token_record(record)

        result = self._call(_request("Bearer good-token"))

        self.assertIs(result, user)
        self.assertIsNotNone(record.last_used_at)
        self.session.commit.assert_called()

    def test_token_without_expiry_is_accepted(self):
        user = MagicMock()
        user.user_id = "alice"
        user.get_roles.return_value = ["admin"]
        record = MagicMock()
        record.expires_at = None
        record.user = user
        self._set_token_record(record)

        self.assertIs(self._call(_request("Bearer never-expires")), user)

    def test_valid_token_with_disallowed_role_returns_403(self):
        user = MagicMock()
        user.user_id = "bob"
        user.get_roles.return_value = ["pending"]
        user.has_role.return_value = False
        record = MagicMock()
        record.expires_at = None
        record.user = user
        self._set_token_record(record)

        with patch("server.auth.AUTH_USERNAME", "admin"):
            with self.assertRaises(HTTPException) as ctx:
                self._call(_request("Bearer valid-but-unauthorized"))
        self.assertEqual(ctx.exception.status_code, 403)

    def test_database_unavailable_returns_503(self):
        db = MagicMock()
        db.get_session.return_value = None
        with patch("server.pat_auth.get_database_client", return_value=db):
            with self.assertRaises(HTTPException) as ctx:
                self._call(_request("Bearer anything"))
        self.assertEqual(ctx.exception.status_code, 503)

    def test_basic_auth_with_wrong_password_returns_401(self):
        self._set_token_record(None)
        header = "Basic " + base64.b64encode(b"admin:wrong-password").decode()
        with patch("server.auth.AUTH_USERNAME", "admin"), \
             patch("server.auth.AUTH_PASSWORD", "right-password"), \
             patch("server.pat_auth.is_basic_auth_logged_out", return_value=False):
            with self.assertRaises(HTTPException) as ctx:
                self._call(_request(header))
        self.assertEqual(ctx.exception.status_code, 401)

    def test_basic_auth_of_credentials_configured_after_import_is_accepted(self):
        # configure_auth() runs at startup, possibly after this module was imported
        from server import auth
        self.addCleanup(auth.configure_auth, auth.AUTH_USERNAME, auth.AUTH_PASSWORD)
        auth.configure_auth("late-admin", "late-password")
        self._set_token_record(None)
        header = "Basic " + base64.b64encode(b"late-admin:late-password").decode()
        with patch("server.pat_auth.is_basic_auth_logged_out", return_value=False):
            user = self._call(_request(header))
        self.assertEqual(user.user_id, "late-admin")

    def test_session_is_closed_even_when_auth_fails(self):
        self._set_token_record(None)
        with self.assertRaises(HTTPException):
            self._call(_request("Bearer bad"))
        self.session.close.assert_called_once()


class TestCredentialsSetAfterImport(unittest.TestCase):
    """configure_auth() runs at startup, possibly after server.pat_auth was imported. A copy
    of the credentials taken at import stayed empty: the built-in account wasn't a
    platform administrator to the API, and its Basic auth was refused."""

    def setUp(self):
        from server import auth
        self.addCleanup(auth.configure_auth, auth.AUTH_USERNAME, auth.AUTH_PASSWORD)
        auth.configure_auth("late-admin", "late-password")

    def test_the_built_in_account_configured_later_is_known(self):
        from server.pat_auth import is_platform_admin
        self.assertTrue(is_platform_admin(User(user_id="late-admin", roles="[]")))
        self.assertTrue(roles_allow_api("late-admin", []))


class TestRolesAllowApi(unittest.TestCase):

    def test_admin_role_is_allowed(self):
        self.assertTrue(roles_allow_api("alice", ["admin"]))

    def test_allowed_role_is_allowed(self):
        with patch.dict(os.environ, {"ALLOWED_API_ROLES": "developer"}):
            self.assertTrue(roles_allow_api("alice", ["user", "developer"]))

    def test_other_roles_are_refused(self):
        with patch.dict(os.environ, {"ALLOWED_API_ROLES": "developer"}):
            self.assertFalse(roles_allow_api("alice", ["user"]))


class TestDashboardUserMayHoldToken(unittest.TestCase):
    """The account menu offers a token only to users the API would accept."""

    def _may(self, user_id, admin, roles):
        """roles: the user's platform roles and agent roles in the current workspace."""
        with patch("server.auth.get_dashboard_auth_user", return_value=user_id), \
                patch("server.auth.is_admin_user", return_value=admin), \
                patch("shared.utils.user_service.get_user_service", return_value=MagicMock()), \
                patch("server.request_context.context_for", return_value=MagicMock(workspace_id=1)), \
                patch("server.pat_auth.api_roles", return_value=roles), \
                patch.dict(os.environ, {"ALLOWED_API_ROLES": "developer"}):
            return dashboard_user_may_hold_token(MagicMock())

    def test_admin_may(self):
        self.assertTrue(self._may("admin", True, []))

    def test_user_with_an_allowed_role_may(self):
        self.assertTrue(self._may("dev@example.com", False, ["developer"]))

    def test_user_without_one_may_not(self):
        self.assertFalse(self._may("someone@example.com", False, ["user"]))

    def test_signed_out_may_not(self):
        self.assertFalse(self._may(None, True, ["admin"]))

    def test_roles_that_cannot_be_read_refuse(self):
        service = MagicMock()
        service.get_user_by_id.side_effect = RuntimeError("database down")
        with patch("server.auth.get_dashboard_auth_user", return_value="dev@example.com"), \
                patch("server.auth.is_admin_user", return_value=False), \
                patch("shared.utils.user_service.get_user_service", return_value=service):
            self.assertFalse(dashboard_user_may_hold_token(MagicMock()))


if __name__ == "__main__":
    unittest.main()
