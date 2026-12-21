#!/usr/bin/env python3
"""
GET /api/client/notifications (#498, 9.4): server/client_notifications.py, on the real
auth server, for a member who signed MATE Workroom in.
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from shared.test.test_client_contract import AGENT, MEMBER, SESSION_ID, _DesktopClient
from shared.utils import database_client
from shared.utils.models import AgentConfig, ApprovalRequest, Workspace, WorkspaceMember

URL = "/api/client/notifications"
SINCE = "2026-12-05T09:00:00Z"


class TestClientNotifications(_DesktopClient):

    def _db(self):
        return database_client.get_database_client().get_session()

    def _get(self, since=None, **headers):
        url = URL + (f"?since={since}" if since else "")
        return self.client.get(url, headers={**self._headers(), **headers})

    def _request(self, **columns):
        values = {"agent_name": AGENT, "app_name": AGENT, "user_id": MEMBER, "session_id": SESSION_ID,
                  "tool_name": "send_invoice", "project_id": 1, "workspace_id": 1, **columns}
        values.setdefault("confirmation_call_id", f"call-{values['tool_name']}")
        session = self._db()
        session.add(ApprovalRequest(**values))
        session.commit()
        session.close()

    def _decisions(self, since=SINCE):
        return [(d["tool_name"], d["status"]) for d in self._get(since).json()["decisions"]]

    # Asking

    def test_a_sign_in_is_needed(self):
        self.assertEqual(self.client.get(URL).status_code, 401)

    def test_since_must_be_a_time(self):
        for since in ("yesterday", "2026-13-01", "1764900000"):
            self.assertEqual(self._get(since).status_code, 400, since)

    def test_a_workspace_that_is_not_theirs(self):
        self.assertEqual(self._get(**{"X-MATE-Workspace": "99"}).status_code, 404)

    def test_next_since(self):
        before = datetime.now(timezone.utc)
        next_since = datetime.fromisoformat(self._get().json()["next_since"])
        # A few seconds back, so a row written meanwhile is not missed
        self.assertLess(next_since, before)
        self.assertGreater(next_since, before - timedelta(seconds=30))
        self.assertEqual(self._get(next_since.isoformat().replace("+00:00", "Z")).status_code, 200)

    # Approvals waiting on the person

    def test_a_member_whose_roles_decide_nothing(self):
        session = self._db()
        session.query(WorkspaceMember).filter_by(user_id=MEMBER).update({"agent_roles": '["user"]'})
        session.commit()
        session.close()
        self.assertEqual(self._get().json()["approvals"], [])

    def test_an_owner_sees_every_waiting_request(self):
        session = self._db()
        session.query(WorkspaceMember).filter_by(user_id=MEMBER).update({"role": "owner", "agent_roles": '["user"]'})
        session.commit()
        session.close()
        self._request(user_id="someone", tool_name="refund", source="trigger")
        self.assertEqual(sorted(a["tool_name"] for a in self._get().json()["approvals"]),
                         ["refund", "send_invoice"])

    def test_only_waiting_requests_the_inbox_answers(self):
        # Decided; and one the person's own chat answers
        self._request(user_id="someone", tool_name="decided", status="approved", source="trigger",
                      approver_role="approver", decided_at=datetime(2026, 12, 5, 10))
        self._request(tool_name="own_chat", source="chat", approver_role="approver")
        self.assertEqual([a["tool_name"] for a in self._get().json()["approvals"]], ["send_invoice"])

    def test_another_workspaces_requests(self):
        session = self._db()
        session.add(Workspace(id=2, name="Other", slug="other"))
        session.flush()
        session.add(WorkspaceMember(workspace_id=2, user_id=MEMBER, role="owner"))
        session.commit()
        session.close()
        self._request(user_id="someone", tool_name="elsewhere", source="trigger", workspace_id=2)
        self.assertNotIn("elsewhere", [a["tool_name"] for a in self._get().json()["approvals"]])
        self.assertEqual([a["tool_name"] for a in self._get(**{"X-MATE-Workspace": "2"}).json()["approvals"]],
                         ["elsewhere"])

    # Decisions on the person's own runs

    def test_decisions_after_since(self):
        self._request(tool_name="before", status="rejected", decided_at=datetime(2026, 12, 5, 8))
        self._request(tool_name="after", status="approved", decided_at=datetime(2026, 12, 5, 10))
        self._request(tool_name="waiting")
        self._request(tool_name="not_theirs", user_id="someone", status="approved",
                      decided_at=datetime(2026, 12, 5, 10))
        self.assertEqual(self._decisions(), [("after", "approved")])
        self.assertEqual(self._decisions(since=None), [])

    def test_since_with_an_offset(self):
        self._request(tool_name="at_ten", status="approved", decided_at=datetime(2026, 12, 5, 10))
        # 11:30 in UTC+2 is 09:30 UTC
        self.assertEqual(self._decisions("2026-12-05T11:30:00%2B02:00"), [("at_ten", "approved")])
        self.assertEqual(self._decisions("2026-12-05T12:30:00%2B02:00"), [])
        # Without a zone, UTC
        self.assertEqual(self._decisions("2026-12-05T09:30:00"), [("at_ten", "approved")])

    def test_another_workspaces_decisions(self):
        self._request(tool_name="elsewhere", status="approved", decided_at=datetime(2026, 12, 5, 10),
                      workspace_id=2)
        self.assertEqual(self._decisions(), [])

    # Sessions that changed

    def _session(self, app_name, session_id, updated):
        session = self._db()
        session.execute(text("INSERT INTO sessions VALUES (:a, :u, :s, '{}', NULL, :t)"),
                        {"a": app_name, "u": MEMBER, "s": session_id, "t": updated})
        session.commit()
        session.close()

    def test_sessions_after_since(self):
        self._session(AGENT, "s-old", "2026-12-05 08:00:00")
        self.assertEqual([s["id"] for s in self._get(SINCE).json()["sessions"]], [SESSION_ID])
        self.assertEqual([s["id"] for s in self._get("2026-12-05T10:00:01Z").json()["sessions"]], [])

    def test_sessions_with_agents_they_may_not_chat_with(self):
        session = self._db()
        session.add(AgentConfig(name="hr_bot", type="llm", model_name="m", project_id=1, disabled=False,
                                allowed_for_roles='["hr"]'))
        session.commit()
        session.close()
        self._session("hr_bot", "s-hr", "2026-12-05 10:00:00")
        self.assertEqual([s["id"] for s in self._get(SINCE).json()["sessions"]], [SESSION_ID])


class _Request:
    """A request whose client goes away after `after` checks."""

    def __init__(self, after=None):
        self.after, self.checks = after, 0

    async def is_disconnected(self):
        self.checks += 1
        return self.after is not None and self.checks > self.after


def _answer(approvals=(), decisions=(), sessions=(), handoffs=()):
    return {"next_since": "2026-12-05T10:00:00+00:00", "approvals": [{"id": i} for i in approvals],
            "decisions": [{"id": i} for i in decisions],
            "sessions": [{"id": i, "updated_at": u} for i, u in sessions],
            "handoffs": [{"id": i, "status": st, "new_messages": n} for i, st, n in handoffs]}


class TestTheStream(unittest.TestCase):
    """GET /api/client/notifications/stream (#587, 4): what stream() sends of the answers
    it reads."""

    def _events(self, answers, request=None, **limits):
        import asyncio
        from unittest.mock import patch
        from server import client_notifications as cn
        answers = list(answers)
        reads = iter(answers)
        settings = {"CHECK_SECONDS": 0, "KEEPALIVE_SECONDS": 1000, "STREAM_SECONDS": 1000, **limits}

        async def collect():
            out = []
            async for chunk in cn.stream(request or _Request(after=len(answers)), None, None, None):
                out.append(chunk)
            return out

        with patch.multiple(cn, notifications=lambda *a: next(reads, answers[-1]), **settings):
            return asyncio.run(collect())

    def _names(self, chunks):
        return [c.split("\n")[0] for c in chunks]

    def test_the_first_answer_at_once_and_then_only_news(self):
        chunks = self._events([_answer(approvals=[1]), _answer(approvals=[1]), _answer(approvals=[1, 2])])
        self.assertEqual(self._names(chunks), ["event: notifications", "event: notifications"])

    def test_a_hand_over_with_a_new_message_is_news(self):
        chunks = self._events([_answer(handoffs=[(5, "waiting", 0)]), _answer(handoffs=[(5, "waiting", 0)]),
                               _answer(handoffs=[(5, "taken", 0)]), _answer(handoffs=[(5, "taken", 1)])])
        self.assertEqual(len(chunks), 3)

    def test_a_decision_or_a_session_is_sent_once(self):
        import json
        chunks = self._events([_answer(), _answer(decisions=[9], sessions=[("s", "t1")]),
                               _answer(decisions=[9], sessions=[("s", "t1")]),
                               _answer(decisions=[9], sessions=[("s", "t2")])])
        self.assertEqual(len(chunks), 3)
        last = json.loads(chunks[-1].split("\n")[1][len("data: "):])
        self.assertEqual((last["decisions"], last["sessions"]), ([], [{"id": "s", "updated_at": "t2"}]))

    def test_it_ends_with_next_since(self):
        chunks = self._events([_answer()], request=_Request(), STREAM_SECONDS=0.05)
        self.assertEqual(self._names(chunks)[0], "event: notifications")
        self.assertEqual(chunks[-1], 'event: end\ndata: {"next_since": "2026-12-05T10:00:00+00:00"}\n\n')

    def test_a_comment_keeps_it_alive(self):
        chunks = self._events([_answer(), _answer(), _answer()], KEEPALIVE_SECONDS=0)
        self.assertEqual(chunks[1:], [": alive\n\n", ": alive\n\n"])



class TestStreamsPerPerson(unittest.TestCase):
    """claim_stream: at most MAX_STREAMS open per person; a key given back frees its
    place, and one never given back stops counting once its stream would have ended."""

    def setUp(self):
        from server import client_notifications as cn
        self.cn = cn
        self.addCleanup(cn._streams.clear)

    def test_a_person_holds_at_most_max_streams(self):
        keys = [self.cn.claim_stream("ann") for _ in range(self.cn.MAX_STREAMS)]
        self.assertNotIn(None, keys)
        self.assertIsNone(self.cn.claim_stream("ann"))
        # Someone else is counted apart
        self.assertIsNotNone(self.cn.claim_stream("bob"))
        self.cn.release_stream("ann", keys[0])
        self.assertIsNotNone(self.cn.claim_stream("ann"))

    def test_a_key_never_given_back_stops_counting(self):
        from unittest.mock import patch
        for _ in range(self.cn.MAX_STREAMS):
            self.cn.claim_stream("ann")
        later = self.cn.time.monotonic() + self.cn.STREAM_SECONDS + 61
        with patch.object(self.cn.time, "monotonic", return_value=later):
            self.assertIsNotNone(self.cn.claim_stream("ann"))


if __name__ == "__main__":
    unittest.main()
