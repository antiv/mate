#!/usr/bin/env python3
"""
The approver role (#424, Approvals 3): an agent's approval settings name an agent role
of the workspace, and its members, who are no admins, see and decide that agent's
requests, on the Approvals page and with Slack's buttons, never one of their own run,
and no other admin page.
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
        self.alice = TestClient(__import__("auth_server").app, cookies=_signed_in(ALICE))

    def _request(self, agent: str, workspace_id: int, user_id: str, role: Any) -> int:
        session = self.Session()
        row = ApprovalRequest(agent_name=agent, app_name=agent, user_id=user_id, session_id=f"s-{agent}-{user_id}-{role}",
                              confirmation_call_id="adk-1", tool_name="issue_refund", source="trigger",
                              workspace_id=workspace_id, approver_role=role)
        session.add(row)
        session.commit()
        row_id = row.id
        session.close()
        return row_id

    def _name_role(self, role: str) -> None:
        session = self.Session()
        agent = session.query(AgentConfig).filter_by(name=A_ROOT).one()
        agent.tool_config = json.dumps({"require_confirmation": {"tools": ["issue_refund"], "approver_role": role}})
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

    def test_the_page_is_for_a_member_whose_role_decides(self) -> None:
        session = self.Session()
        try:
            # The requests name developer already
            self.assertTrue(decides_by_role(session, A, ALICE))
            session.query(ApprovalRequest).update({"approver_role": None})
            session.commit()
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


class TestRoutes(_Requests):

    def test_the_list_holds_what_the_member_decides(self) -> None:
        listed = self.alice.get("/dashboard/api/approvals").json()
        self.assertEqual(([r["id"] for r in listed["requests"]], listed["can_decide"]),
                         ([self.ids_by_name["for_developers"]], True))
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
        session = self.Session()
        session.query(ApprovalRequest).update({"approver_role": "finance"})
        session.commit()
        session.close()
        self.assertEqual(self.alice.get("/dashboard/api/approvals").json(),
                         {"requests": [], "total": 0, "can_decide": False})


class TestSlack(_Requests):

    def test_a_role_holder_decides_in_slack_but_not_their_own_run(self) -> None:
        session = self.Session()
        try:
            self.assertEqual(slack_approvals.decider(session, ALICE, A, "developer", "someone"), ALICE)
            self.assertIsNone(slack_approvals.decider(session, ALICE, A, "developer", ALICE))
            self.assertIsNone(slack_approvals.decider(session, ALICE, A, "finance", "someone"))
            self.assertIsNone(slack_approvals.decider(session, ALICE, A, None, "someone"))
        finally:
            session.close()


if __name__ == "__main__":
    import unittest
    unittest.main()
