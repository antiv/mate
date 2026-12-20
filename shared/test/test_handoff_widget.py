#!/usr/bin/env python3
"""
The widget while a conversation is with the team (#587, step 3): GET /widget/api/handoff
tells a visitor whether their conversation still is, and gives the operators' answers
and the notices since the last one drawn. Nobody else's conversation.
"""

import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient

from shared.test.test_cross_workspace import A, A_ROOT, _TwoWorkspaces
from shared.utils import handoff
from shared.utils.models import Handoff

EVENTS = [
    {"author": "user", "timestamp": 1.0, "content": {"parts": [{"text": "a human please"}]}},
    {"author": A_ROOT, "timestamp": 2.0, "customMetadata": {"mate_handoff": True},
     "content": {"parts": [{"text": "Passed on"}]}},
    {"author": "operator", "timestamp": 3.0, "customMetadata": {"mate_operator": "Help desk"},
     "content": {"parts": [{"text": "Hi, Ana here"}]}},
    {"author": A_ROOT, "timestamp": 4.0, "customMetadata": {"mate_handoff": "back"},
     "content": {"parts": [{"text": "Back"}]}},
]


class TestForThePerson(unittest.TestCase):

    def test_the_answers_and_the_notices_after_since(self):
        self.assertEqual([e["timestamp"] for e in handoff.for_the_person(EVENTS)], [3.0, 4.0])
        self.assertEqual([e["timestamp"] for e in handoff.for_the_person(EVENTS, since=3.0)], [4.0])


class TestRoute(_TwoWorkspaces):

    def setUp(self) -> None:
        super().setUp()
        self.visitor = f"widget_{self.ids['widget_key_a']}_visitor"
        session = self.Session()
        session.add(Handoff(status=handoff.WAITING, workspace_id=A, agent_name=A_ROOT, app_name=A_ROOT,
                            user_id=self.visitor, session_id="sw", open_session=handoff.open_key(A_ROOT, self.visitor, "sw"),
                            reason="tool",
                            started_at=datetime.now(timezone.utc).replace(tzinfo=None)))
        session.commit()
        session.close()
        import auth_server
        self.client = TestClient(auth_server.app)

    def _ask(self, user_id="visitor", session_id="sw", key="wk_a", since=0.0, events=EVENTS):
        with patch("shared.utils.approval_chat._session_events", AsyncMock(return_value=events)) as read:
            response = self.client.get("/widget/api/handoff",
                                       params={"user_id": user_id, "session_id": session_id, "since": since},
                                       headers={"X-Widget-Key": key} if key else {})
        return response, read

    def test_the_visitor_s_own_conversation(self):
        response, read = self._ask(since=2.5)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["open"], True)
        self.assertEqual([e["timestamp"] for e in response.json()["events"]], [3.0, 4.0])
        read.assert_awaited_once_with(A_ROOT, self.visitor, "sw")

    def test_another_visitor_or_no_key(self):
        response, read = self._ask(user_id="someone")
        self.assertFalse(response.json()["open"])
        read.assert_awaited_once_with(A_ROOT, f"widget_{self.ids['widget_key_a']}_someone", "sw")
        self.assertEqual(self._ask(key=None)[0].status_code, 401)

    def test_a_session_the_agent_server_doesn_t_give(self):
        with patch("shared.utils.approval_chat._session_events",
                   AsyncMock(side_effect=httpx.HTTPStatusError("404", request=None, response=None))):
            response = self.client.get("/widget/api/handoff", params={"user_id": "visitor", "session_id": "sw"},
                                       headers={"X-Widget-Key": "wk_a"})
        self.assertEqual(response.json(), {"open": True, "events": []})


if __name__ == "__main__":
    unittest.main()
