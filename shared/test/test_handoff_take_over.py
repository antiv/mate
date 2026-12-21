#!/usr/bin/env python3
"""
An operator takes a conversation over by hand (#587, step 1.1): handoff.take_over and
POST /dashboard/api/handoffs/take-over, the Take over button of Session Tracking.

A conversation the agent still holds becomes a hand-over with reason operator, taken at
once by the caller; one already handed over is taken as Take does. The agent stops
answering it. Only an owner or admin of the agent's workspace, never in their own
conversation, and only a conversation the agent server holds.
"""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi.testclient import TestClient

from shared.test.test_cross_workspace import A, A_ROOT, ALICE, B, B_ROOT, _platform_admin, _signed_in
from shared.test.test_handoff_inbox import _Inbox
from shared.utils import handoff
from shared.utils.models import AuditLog, Handoff

URL = "/dashboard/api/handoffs/take-over"


def _session_found(status: int = 200) -> Any:
    found = MagicMock(status_code=status)
    return patch.object(httpx.AsyncClient, "get", AsyncMock(return_value=found))


class TestTakeOver(_Inbox):

    def _take_over(self, client: TestClient, agent: str = A_ROOT, user: str = "carol",
                   session_id: str = "s-new", status: int = 200) -> Any:
        with _session_found(status) as get:
            response = client.post(URL, json={"app_name": agent, "user_id": user, "session_id": session_id})
        return response, get

    def _open(self, agent: str, user: str, session_id: str) -> Handoff:
        session = self.Session()
        try:
            return session.query(Handoff).filter(
                Handoff.open_session == handoff.open_key(agent, user, session_id)).one()
        finally:
            session.close()

    def test_a_conversation_the_agent_holds_is_taken_at_once(self) -> None:
        response, get = self._take_over(self.admin)
        self.assertEqual(response.status_code, 200, response.text)
        found = response.json()["handoff"]
        self.assertEqual((found["status"], found["reason"], found["operator"], found["started_by"]),
                         (handoff.TAKEN, handoff.REASON_OPERATOR, "admin", "admin"))
        self.assertIsNone(found["expires_at"])
        self.assertEqual(found["workspace_id"], A)
        # The agent server was asked for the session, each part escaped
        self.assertTrue(get.call_args[0][0].endswith(f"apps/{A_ROOT}/users/carol/sessions/s-new"))
        row = self._open(A_ROOT, "carol", "s-new")
        # No notification or summary: the operator is the team
        self.assertIsNotNone(row.prepared_at)
        session = self.Session()
        try:
            actions = [r.action for r in session.query(AuditLog).filter(
                AuditLog.resource_id == A_ROOT, AuditLog.actor == "admin")]
        finally:
            session.close()
        self.assertIn("handoff.start", actions)
        self.assertIn("handoff.take", actions)

    def test_the_agent_stops_answering_until_it_is_handed_back(self) -> None:
        self._take_over(self.admin)
        notice = handoff.gate(agent_name=A_ROOT, app_name=A_ROOT, user_id="carol", session_id="s-new",
                              person="carol", text="hello?", has_tool=False)
        self.assertIsNotNone(notice)
        self.assertEqual(self._open(A_ROOT, "carol", "s-new").new_messages, 1)
        found = self._open(A_ROOT, "carol", "s-new")
        with patch.object(handoff, "tell", return_value=True):
            status, _ = handoff.hand_back(found.id, "admin", (), is_admin=True)
        self.assertEqual(status, 200)
        self.assertIsNone(handoff.gate(agent_name=A_ROOT, app_name=A_ROOT, user_id="carol",
                                       session_id="s-new", person="carol", text="hi", has_tool=False))

    def test_a_handed_over_conversation_is_taken_as_take_does(self) -> None:
        response, _ = self._take_over(self.admin, user="someone", session_id=f"s-{A_ROOT}-someone")
        self.assertEqual(response.status_code, 200, response.text)
        found = response.json()["handoff"]
        self.assertEqual((found["id"], found["status"], found["reason"]),
                         (self.ids["of_a"], handoff.TAKEN, "tool"))
        # Held by another operator: refused
        status, _ = handoff.take_over(app_name=A_ROOT, user_id="someone", session_id=f"s-{A_ROOT}-someone",
                                      operator="dana", workspace_id=A)
        self.assertEqual(status, 409)

    def test_refused(self) -> None:
        # Another workspace's agent
        response, get = self._take_over(self.admin, agent=B_ROOT)
        self.assertEqual(response.status_code, 404)
        # A session the agent server doesn't hold
        response, _ = self._take_over(self.admin, status=404)
        self.assertEqual(response.status_code, 404)
        # The caller's own conversation
        response, _ = self._take_over(self.admin, user="admin")
        self.assertEqual(response.status_code, 400)
        # A body without the conversation
        with _session_found():
            self.assertEqual(self.admin.post(URL, json={"app_name": A_ROOT}).status_code, 400)
        # A member, even an operator of the agent: Session Tracking is the admins'
        response, get = self._take_over(self.alice)
        self.assertEqual(response.status_code, 403)
        get.assert_not_called()
        session = self.Session()
        try:
            self.assertEqual(session.query(Handoff).filter(Handoff.reason == handoff.REASON_OPERATOR).count(), 0)
        finally:
            session.close()

    def test_the_agent_server_unreachable(self) -> None:
        with patch.object(httpx.AsyncClient, "get", AsyncMock(side_effect=httpx.ConnectError("down"))):
            response = self.admin.post(URL, json={"app_name": A_ROOT, "user_id": "carol", "session_id": "x"})
        self.assertEqual(response.status_code, 502)


if __name__ == "__main__":
    import unittest
    unittest.main()
