#!/usr/bin/env python3
"""
A chat learns what the inbox decided on its cards, and gets the reply without a reload
(shared/utils/approval_chat.py): the Work Room for the caller's own sessions, the widget
for its key's agent and visitor, and nobody else's requests.
"""

import asyncio
import unittest
from typing import Any, Dict, List
from unittest.mock import patch

import httpx

from shared.test.test_cross_workspace import A_ROOT, ALICE, B_ROOT, BOB, _signed_in, _TwoWorkspaces
from shared.utils import approval_chat
from shared.utils.models import ApprovalRequest

ANSWER = "adk_request_confirmation"


def _answer(call_id: str, camel: bool = True) -> Dict[str, Any]:
    key = "functionResponse" if camel else "function_response"
    return {"author": "user", "content": {"parts": [{key: {"id": call_id, "name": ANSWER,
                                                             "response": {"confirmed": True}}}]}}


def _said(text: str, author: str = A_ROOT) -> Dict[str, Any]:
    return {"author": author, "content": {"parts": [{"text": text}]}}


class TestEvents(unittest.TestCase):

    def test_the_events_after_the_answer_without_the_user_s(self) -> None:
        events = [_said("asks"), _answer("c1"), {"author": A_ROOT, "content": {"parts": [
            {"functionResponse": {"name": "create_shared_block", "response": {"ok": True}}}]}},
            _said("done"), _said("again?", "user"), _said("later")]
        after = approval_chat.events_after(events, {"c1"})
        self.assertEqual([e["author"] for e in after], [A_ROOT, A_ROOT, A_ROOT])
        self.assertEqual(after[-1]["content"]["parts"][0]["text"], "later")
        # The first of the calls answered counts, in either spelling
        self.assertEqual(approval_chat.events_after([_answer("c2", camel=False), _said("x")], {"c1", "c2"}),
                         [_said("x")])
        self.assertEqual(approval_chat.events_after(events, {"other"}), [])

    def test_a_poll_names_a_few_calls(self) -> None:
        self.assertEqual(approval_chat.parse_calls(" a, b,,a "), ["a", "b"])
        self.assertEqual(len(approval_chat.parse_calls(",".join(str(i) for i in range(50)))),
                         approval_chat.MAX_CALLS)
        self.assertEqual(approval_chat.parse_calls(None), [])


class TestChatView(_TwoWorkspaces):

    def setUp(self) -> None:
        super().setUp()
        self._request("c1", user_id=ALICE, app_name=A_ROOT, session_id="s1")
        self._request("cb", user_id=BOB, app_name=B_ROOT, session_id="sb")
        self.fetched: List[str] = []

        async def fake_get(client: Any, url: str, **kwargs: Any) -> httpx.Response:
            self.fetched.append(httpx.URL(url).raw_path.decode())
            return httpx.Response(200, json={"events": [_said("asks"), _answer("c1"), _said("done")]},
                                  request=httpx.Request("GET", url))
        getter = patch("httpx.AsyncClient.get", new=fake_get)
        getter.start()
        self.addCleanup(getter.stop)

    def _request(self, call_id: str, **fields: Any) -> None:
        session = self.Session()
        session.add(ApprovalRequest(confirmation_call_id=call_id, agent_name=fields["app_name"],
                                    tool_name="create_shared_block", source="chat", approver="inbox", **fields))
        session.commit()
        session.close()

    def _set(self, call_id: str, **fields: Any) -> None:
        session = self.Session()
        session.query(ApprovalRequest).filter_by(confirmation_call_id=call_id).update(fields)
        session.commit()
        session.close()

    def _view(self, user_id: str = ALICE, session_id: str = "s1", calls: str = "c1") -> Dict[str, Any]:
        return asyncio.run(approval_chat.chat_view(A_ROOT, user_id, session_id, approval_chat.parse_calls(calls)))

    def test_the_reply_comes_once_the_run_has_resumed(self) -> None:
        self.assertEqual(self._view(), {"requests": [{"id": "c1", "status": "pending", "resuming": False,
                                                      "failed": False}], "events": None})
        self._set("c1", status="approved", resume_status="resuming")
        view = self._view()
        self.assertEqual((view["requests"][0]["status"], view["events"]), ("approved", None))
        self.assertEqual(self.fetched, [])
        self._set("c1", resume_status="ok")
        self.assertEqual(self._view()["events"], [_said("done")])
        self.assertEqual(self.fetched, [f"/apps/{A_ROOT}/users/alice%40a.example/sessions/s1"])

    def test_a_failed_resume_is_said(self) -> None:
        self._set("c1", status="rejected", resume_status="error")
        view = self._view()
        self.assertTrue(view["requests"][0]["failed"])

    def test_only_the_caller_s_own_request_is_told(self) -> None:
        for user_id, session_id, calls in ((BOB, "s1", "c1"), (ALICE, "sb", "cb"), (ALICE, "s1", "cb")):
            self.assertEqual(self._view(user_id, session_id, calls), {"requests": [], "events": None})

    def test_the_work_room_asks_for_the_caller_s_sessions(self) -> None:
        from fastapi.testclient import TestClient

        import auth_server
        client = TestClient(auth_server.app, cookies=_signed_in(ALICE))
        response = client.get("/dashboard/api/approvals/chat",
                              params={"app_name": A_ROOT, "session_id": "s1", "calls": "c1"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["requests"][0]["status"], "pending")
        # Another user's card in the same agent is not told, nor another workspace's agent found
        self._request("cx", user_id="someone@a.example", app_name=A_ROOT, session_id="sx")
        response = client.get("/dashboard/api/approvals/chat",
                              params={"app_name": A_ROOT, "session_id": "sx", "calls": "cx"})
        self.assertEqual(response.json(), {"requests": [], "events": None})
        response = client.get("/dashboard/api/approvals/chat",
                              params={"app_name": B_ROOT, "session_id": "sb", "calls": "cb"})
        self.assertEqual(response.status_code, 404, response.text)

    def test_the_widget_asks_for_its_visitor_s_session(self) -> None:
        from fastapi.testclient import TestClient

        import auth_server
        self._request("cw", user_id=f"widget_{self.ids['widget_key_a']}_visitor", app_name=A_ROOT, session_id="sw")
        client = TestClient(auth_server.app)
        asked = {"session_id": "sw", "calls": "cw,c1"}
        response = client.get("/widget/api/approvals", params={**asked, "user_id": "visitor"},
                              headers={"X-Widget-Key": "wk_a"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([r["id"] for r in response.json()["requests"]], ["cw"])
        # Another visitor, or no key
        other = client.get("/widget/api/approvals", params={**asked, "user_id": "someone"},
                           headers={"X-Widget-Key": "wk_a"})
        self.assertEqual(other.json()["requests"], [])
        self.assertEqual(client.get("/widget/api/approvals", params=asked).status_code, 401)


if __name__ == "__main__":
    unittest.main()
