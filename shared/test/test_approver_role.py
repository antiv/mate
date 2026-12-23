#!/usr/bin/env python3
"""
The approver role (#424, Approvals 3): an agent's approval settings name an agent role
of the workspace, and its members, who are no admins, see and decide that agent's
requests, on the Approvals page and with Slack's buttons, never one of their own run,
and no other admin page. Only while the settings name the role; only the requests the
inbox answers; a Slack run's only with Slack's buttons, where MATE knows who clicked.
"""

import asyncio
import json
from typing import Any, Dict, List

from fastapi.testclient import TestClient

from shared.test.test_cross_workspace import A, A_ROOT, ALICE, B, B_ROOT, BOB, _signed_in, _TwoWorkspaces
from shared.utils import slack_approvals
from shared.utils.approval_config import parse, validate
from shared.utils.approval_service import decider_filters, decides_by_role
from shared.utils.models import AgentConfig, ApprovalRequest


class TestConfig(_TwoWorkspaces):

    def test_the_role_is_an_agent_role(self) -> None:
        config = {"require_confirmation": {"tools": ["a"], "approver_role": " developer "}}
        self.assertEqual(parse(config).approver_role, "developer")
        self.assertEqual(validate(config), [])
        for bad in ("admin", "widget", "", "x" * 101, 3):
            entry = {"require_confirmation": {"tools": ["a"], "approver_role": bad}}
            self.assertIsNone(parse(entry).approver_role, bad)
            self.assertTrue(validate(entry), bad)


class _Requests(_TwoWorkspaces):

    def setUp(self) -> None:
        super().setUp()
        self.ids_by_name = {
            "for_developers": self._request(A_ROOT, A, "someone", "developer"),
            "own_run": self._request(A_ROOT, A, ALICE, "developer"),
            "for_finance": self._request(A_ROOT, A, "someone", "finance"),
            "admins_only": self._request(A_ROOT, A, "someone", None),
            "of_b": self._request(B_ROOT, B, "someone", "developer"),
        }
        self._name_role("developer")
        self.alice = TestClient(__import__("auth_server").app, cookies=_signed_in(ALICE))

    def _request(self, agent: str, workspace_id: int, user_id: str, role: Any, source: str = "trigger",
                 approver: str = "chat") -> int:
        session = self.Session()
        row = ApprovalRequest(agent_name=agent, app_name=agent, user_id=user_id, session_id=f"s-{agent}-{user_id}-{role}",
                              confirmation_call_id=f"adk-{source}", tool_name="issue_refund", source=source,
                              approver=approver, workspace_id=workspace_id, approver_role=role,
                              resume_result="the refund's receipt")
        session.add(row)
        session.commit()
        row_id = row.id
        session.close()
        return row_id

    def _name_role(self, role: Any) -> None:
        session = self.Session()
        agent = session.query(AgentConfig).filter_by(name=A_ROOT).one()
        settings = {"tools": ["issue_refund"], **({"approver_role": role} if role else {})}
        agent.tool_config = json.dumps({"require_confirmation": settings})
        session.commit()
        session.close()

    def _status(self, name: str) -> str:
        session = self.Session()
        try:
            return session.get(ApprovalRequest, self.ids_by_name[name]).status
        finally:
            session.close()


class TestWhoDecides(_Requests):

    def _visible(self, user_id: str, workspace_id: int, is_admin: bool) -> List[int]:
        session = self.Session()
        try:
            filters = decider_filters(session, workspace_id, user_id, is_admin)
            if filters is None:
                return []
            return sorted(r.id for r in session.query(ApprovalRequest).filter(*filters))
        finally:
            session.close()

    def test_a_member_decides_what_their_role_does_and_never_their_own_run(self) -> None:
        self.assertEqual(self._visible(ALICE, A, False), [self.ids_by_name["for_developers"]])
        # An admin sees all the workspace's: the fixture's request of B, and this one
        self.assertIn(self.ids_by_name["of_b"], self._visible(BOB, B, True))
        self.assertEqual(len(self._visible(BOB, B, True)), 2)
        self.assertEqual(self._visible("nobody@a.example", A, False), [])

    def test_a_role_taken_out_of_the_settings_decides_nothing_more(self) -> None:
        # A sub-agent the database knows has settings of its own, without the role now
        sub = self._request("ws_a_sub", A, "someone", "developer")
        session = self.Session()
        session.query(ApprovalRequest).filter_by(id=sub).update({"app_name": A_ROOT})
        session.commit()
        session.close()
        self.assertEqual(self._visible(ALICE, A, False), [self.ids_by_name["for_developers"]])
        for role in ("finance", None):
            self._name_role(role)
            self.assertEqual(self._visible(ALICE, A, False), [], role)
        # Back in the settings, the request recorded with it is the role's again
        self._name_role("developer")
        self.assertEqual(self._visible(ALICE, A, False), [self.ids_by_name["for_developers"]])

    def test_only_what_the_inbox_answers(self) -> None:
        in_chat = self._request(A_ROOT, A, "someone", "developer", source="chat")
        in_inbox = self._request(A_ROOT, A, "other", "developer", source="chat", approver="inbox")
        visible = self._visible(ALICE, A, False)
        self.assertNotIn(in_chat, visible)
        self.assertIn(in_inbox, visible)

    def test_a_slack_run_s_request_is_decided_in_slack_by_someone_else(self) -> None:
        slack_run = self._request(A_ROOT, A, "slack_T_A_U_ALICE", "developer", source="slack")
        self.assertNotIn(slack_run, self._visible(ALICE, A, False))
        session = self.Session()
        try:
            # With Slack's buttons MATE knows the clicker: not alice's own Slack run, another's
            self.assertIsNone(slack_approvals.decider(session, ALICE, A, slack_run,
                                                      own_runs=slack_approvals.slack_runs("T_A", "U_ALICE", A)))
            self.assertEqual(slack_approvals.decider(session, ALICE, A, slack_run,
                                                     own_runs=slack_approvals.slack_runs("T_A", "U_OTHER", A)), ALICE)
        finally:
            session.close()

    def test_nor_a_telegram_or_whatsapp_run_s_in_the_inbox(self) -> None:
        for platform in ("telegram", "whatsapp"):
            with self.subTest(platform=platform):
                run = self._request(A_ROOT, A, f"{platform}_1_2", "developer", source=platform)
                self.assertNotIn(run, self._visible(ALICE, A, False))
                self.assertIn(run, self._visible(ALICE, A, True))

    def test_the_page_is_for_a_member_whose_role_decides(self) -> None:
        self._name_role(None)
        session = self.Session()
        try:
            # A role the requests were recorded with, but no agent's settings name now
            self.assertFalse(decides_by_role(session, A, ALICE))
        finally:
            session.close()
        # Then an agent's settings name it
        self.assertEqual(self.alice.get("/dashboard/approvals", follow_redirects=False).status_code, 302)
        self.assertNotIn('id="approvalsMemberNav"', self.alice.get("/dashboard/workroom").text)
        self._name_role("developer")
        response = self.alice.get("/dashboard/approvals", follow_redirects=False)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('href="/dashboard/members"', response.text)  # no admin page in the sidebar
        # The Work Room's sidebar and the palette offer it now
        workroom = self.alice.get("/dashboard/workroom").text
        self.assertIn('id="approvalsMemberNav"', workroom)
        self.assertIn('"/dashboard/approvals"', workroom[workroom.index('id="commandPalette"') - 20000:])


    def test_a_page_asks_once(self) -> None:
        from unittest.mock import patch

        from server import workspace_routes
        with patch.object(workspace_routes, "_decides_approvals", return_value=True) as asked:
            page = self.alice.get("/dashboard/workroom").text
        self.assertIn('id="approvalsMemberNav"', page)
        self.assertEqual(asked.call_count, 1)


class TestRoutes(_Requests):

    def test_the_list_holds_what_the_member_decides(self) -> None:
        listed = self.alice.get("/dashboard/api/approvals").json()
        self.assertEqual(([r["id"] for r in listed["requests"]], listed["can_decide"]),
                         ([self.ids_by_name["for_developers"]], True))
        # The call to decide, not the run's session or its output
        self.assertNotIn("session_id", listed["requests"][0])
        self.assertNotIn("resume_result", listed["requests"][0])
        self.assertIn("tool_args", listed["requests"][0])
        self.assertEqual(self.alice.get("/dashboard/api/approvals",
                                        params={"id": self.ids_by_name["own_run"]}).json()["total"], 0)

    def test_the_member_decides_once_and_nothing_else(self) -> None:
        decide = lambda name: self.alice.post(f"/dashboard/api/approvals/{self.ids_by_name[name]}/decide",
                                               json={"decision": "approve"})
        from unittest.mock import patch
        with patch("shared.utils.approval_resume.resume_in_background") as resumed:
            for name in ("own_run", "for_finance", "admins_only", "of_b"):
                self.assertEqual(decide(name).status_code, 404, name)
                self.assertEqual(self._status(name), "pending")
            self.assertEqual(decide("for_developers").status_code, 200)
            self.assertEqual(decide("for_developers").status_code, 409)
        resumed.assert_called_once()
        self.assertEqual(self._status("for_developers"), "approved")

    def test_no_other_admin_page(self) -> None:
        for path in ("/dashboard/api/audit-logs", "/dashboard/api/members", "/dashboard/api/approvals/1/x"):
            self.assertIn(self.alice.get(path).status_code, (403, 404, 405), path)
        self.assertEqual(self.alice.get("/dashboard/members", follow_redirects=False).status_code, 302)

    def test_a_member_without_the_role_gets_nothing(self) -> None:
        self._name_role("finance")
        self.assertEqual(self.alice.get("/dashboard/api/approvals").json(),
                         {"requests": [], "total": 0, "can_decide": False})


class TestSlack(_Requests):

    def test_a_role_holder_decides_in_slack_but_not_their_own_run(self) -> None:
        session = self.Session()
        try:
            for name, decides in (("for_developers", ALICE), ("own_run", None), ("for_finance", None),
                                  ("admins_only", None), ("of_b", None)):
                self.assertEqual(slack_approvals.decider(session, ALICE, A, self.ids_by_name[name]), decides, name)
            self.assertIsNone(slack_approvals.decider(session, ALICE, A))
        finally:
            session.close()

    def test_an_email_two_users_have_decides_nothing(self) -> None:
        from shared.utils.models import User
        session = self.Session()
        try:
            session.add(User(user_id="alice-other", email=ALICE.upper(), roles='["admin"]'))
            session.commit()
            self.assertIsNone(slack_approvals.decider(session, ALICE, A, self.ids_by_name["for_developers"]))
        finally:
            session.close()


if __name__ == "__main__":
    import unittest
    unittest.main()
