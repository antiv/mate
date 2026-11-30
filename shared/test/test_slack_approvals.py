#!/usr/bin/env python3
"""
Approve and Reject in Slack (shared/utils/slack_approvals.py): the message goes out
through the workspace's Slack app with its buttons, and a click decides only a request
of that app's workspace, only for an owner or admin there found by their Slack email,
through the inbox's own path, once.
"""

import asyncio
import hashlib
import hmac
import json
import os
import time
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch
from urllib.parse import urlencode

from fastapi.testclient import TestClient

from shared.test.test_cross_workspace import A_ROOT, ALICE, B, B_ROOT, BOB, _TwoWorkspaces
from shared.utils import approval_notify, approval_service, slack_approvals
from shared.utils.models import ApprovalRequest, AuditLog, ChannelIntegration

HOOK = "https://hooks.slack.com/actions/T_B/1/abc"
SECRET = "slack-signing-secret"


class _Slack(_TwoWorkspaces):

    def setUp(self) -> None:
        super().setUp()
        session = self.Session()
        integration = session.query(ChannelIntegration).filter_by(team_id="T_B").one()
        integration.bot_token, integration.signing_secret = "xoxb-b", SECRET
        self.integration = {"project_id": integration.project_id, "bot_token": "xoxb-b", "team_id": "T_B"}
        session.commit()
        session.close()
        self.b_request = self._request(B_ROOT, B, "sb")
        self.a_request = self._request(A_ROOT, 1, "sa")
        self.answers: List[Dict[str, Any]] = []

        async def respond(url: str, body: Dict[str, Any]) -> None:
            self.answers.append(body)
        for patcher in (patch.object(slack_approvals, "_respond", side_effect=respond),
                        patch("shared.utils.approval_resume.resume_in_background")):
            self.resumed = patcher.start()
            self.addCleanup(patcher.stop)

    def _request(self, agent: str, workspace_id: int, session_id: str) -> int:
        session = self.Session()
        row = ApprovalRequest(agent_name=agent, app_name=agent, user_id="trigger_runner", session_id=session_id,
                              confirmation_call_id=f"adk-{session_id}", tool_name="issue_refund",
                              tool_args=json.dumps({"amount": 5}), source="trigger", workspace_id=workspace_id)
        session.add(row)
        session.commit()
        row_id = row.id
        session.close()
        return row_id

    def _row(self, row_id: int) -> ApprovalRequest:
        session = self.Session()
        try:
            row = session.get(ApprovalRequest, row_id)
            session.expunge(row)
            return row
        finally:
            session.close()

    def _click(self, row_id: int, action: str = slack_approvals.ACTION_APPROVE, email: Any = BOB) -> None:
        payload = {"type": "block_actions", "user": {"id": "U_BOB"}, "team": {"id": "T_B"},
                   "response_url": HOOK, "actions": [{"action_id": action, "value": str(row_id), "action_ts": "1"}]}

        async def lookup(token: str, user: str):
            self.asked = (token, user)
            return (email, None) if email else (None, "Slack has no email for your account")
        with patch.object(slack_approvals, "slack_email", side_effect=lookup):
            asyncio.run(slack_approvals.decide(self.integration, payload))


class TestDecide(_Slack):

    def test_an_owner_found_by_email_decides_once_through_the_inbox_path(self) -> None:
        self._click(self.b_request)
        row = self._row(self.b_request)
        self.assertEqual((row.status, row.decided_by, row.decided_via), ("approved", BOB, "slack"))
        self.assertEqual(self.asked, ("xoxb-b", "U_BOB"))
        self.resumed.assert_called_once()
        self.assertTrue(self.resumed.call_args.kwargs["confirmed"])
        self.assertTrue(self.answers[-1]["replace_original"])
        # The channel sees Slack's mention of the clicker, not the MATE user id
        self.assertEqual(self.answers[-1]["text"], "Approved in Slack by <@U_BOB>")
        self.assertNotIn(BOB, json.dumps(self.answers))
        self.assertNotIn("actions", [b["type"] for b in self.answers[-1]["blocks"]])
        session = self.Session()
        entry = session.query(AuditLog).filter_by(action="approval.approved", resource_id=str(self.b_request)).one()
        session.close()
        self.assertEqual((entry.actor, json.loads(entry.details)["slack_user"]), (BOB, "U_BOB"))
        # A second click finds it decided, and only says so
        self._click(self.b_request, slack_approvals.ACTION_REJECT)
        self.assertEqual(self._row(self.b_request).status, "approved")
        self.resumed.assert_called_once()

    def test_another_workspace_s_request_is_not_this_app_s(self) -> None:
        self._click(self.a_request)
        self.assertEqual(self._row(self.a_request).status, "pending")
        self.assertEqual(self.answers[-1]["response_type"], "ephemeral")
        self.assertNotIn(A_ROOT, json.dumps(self.answers))

    def test_someone_who_may_not_decide_is_told_and_nothing_happens(self) -> None:
        for email in (ALICE, "stranger@example.com", None):
            self._click(self.b_request, email=email)
            self.assertEqual(self._row(self.b_request).status, "pending", email)
            self.assertEqual(self.answers[-1]["response_type"], "ephemeral")
            self.assertIn("Nothing was decided", self.answers[-1]["text"])
        self.resumed.assert_not_called()

    def test_a_hardcoded_agent_s_request_is_the_default_workspace_s(self) -> None:
        from shared.utils.models import User
        session = self.Session()
        session.add(User(user_id="root@a.example", email="root@a.example", roles='["admin"]'))
        session.commit()
        session.close()
        hardcoded = self._request("hardcoded_agent", None, "sh")
        self.integration = {"project_id": self.ids["project_a"], "bot_token": "xoxb-a", "team_id": "T_A"}
        self._click(hardcoded, email="root@a.example")
        self.assertEqual(self._row(hardcoded).status, "approved")
        self.assertEqual(self.answers[-1]["text"], "Approved in Slack by <@U_BOB>")

    def test_who_decides(self) -> None:
        session = self.Session()
        try:
            self.assertEqual(slack_approvals.decider(session, " BOB@b.example ", B), BOB)
            self.assertIsNone(slack_approvals.decider(session, BOB, 1))
            self.assertIsNone(slack_approvals.decider(session, ALICE, 1))
            self.assertIsNone(slack_approvals.decider(session, "", B))
        finally:
            session.close()

    def test_only_slack_s_own_host_is_answered(self) -> None:
        self.assertTrue(slack_approvals._slack_hook(HOOK))
        for url in ("http://hooks.slack.com/x", "https://127.0.0.1/x", "https://hooks.slack.com.evil.example/x", None):
            self.assertFalse(slack_approvals._slack_hook(url), url)


class TestMessage(_Slack):

    def test_posted_by_the_workspace_s_app_with_its_buttons(self) -> None:
        posted = []

        def post(client: Any, url: str, headers: Dict[str, str], json: Dict[str, Any]) -> Any:
            posted.append((url, headers, json))
            return MagicMock(json=lambda: {"ok": True})
        request = {"id": self.b_request, "agent_name": B_ROOT, "tool_name": "issue_refund", "source": "trigger",
                   "workspace_id": B, "arg_names": ["amount"], "expires_at": None}
        with patch("httpx.Client.post", new=post), patch.dict(os.environ, {"MATE_PUBLIC_URL": "https://mate.example"}):
            self.assertEqual(approval_notify.send(request, {"type": "slack", "channel": "#approvals"}),
                             (True, "posted"))
        url, headers, body = posted[0]
        self.assertEqual((url, headers["Authorization"], body["channel"]),
                         ("https://slack.com/api/chat.postMessage", "Bearer xoxb-b", "#approvals"))
        actions = next(b for b in body["blocks"] if b["type"] == "actions")["elements"]
        self.assertEqual([(a["action_id"], a.get("value")) for a in actions],
                         [(slack_approvals.ACTION_APPROVE, str(self.b_request)),
                          (slack_approvals.ACTION_REJECT, str(self.b_request)), ("mate_approval_open", None)])
        self.assertNotIn("5", json.dumps(body["blocks"][1]))  # the argument's name, never its value
        # Slack's refusal is said; a workspace without an app has none
        with patch("httpx.Client.post", return_value=MagicMock(json=lambda: {"ok": False, "error": "not_in_channel"})):
            self.assertEqual(slack_approvals.post_request(request, "#x"), (False, "Slack: not_in_channel"))
        self.assertFalse(slack_approvals.post_request({**request, "workspace_id": 1, "agent_name": "none"}, "#x")[0])

    def test_the_server_s_default_may_name_a_channel(self) -> None:
        with patch.dict(os.environ, {"APPROVALS_NOTIFY_TYPE": "slack", "APPROVALS_NOTIFY_URL": "",
                                     "APPROVALS_NOTIFY_CHANNEL": "#ops"}):
            self.assertEqual(approval_notify.default_destination(None), {"type": "slack", "channel": "#ops"})
            self.assertIsNone(approval_notify.default_destination(B))


class TestRoute(_Slack):

    def _post(self, payload: Dict[str, Any], secret: str = SECRET) -> int:
        body = urlencode({"payload": json.dumps(payload)}).encode()
        timestamp = str(int(time.time()))
        signature = "v0=" + hmac.new(secret.encode(), f"v0:{timestamp}:{body.decode()}".encode(),
                                     hashlib.sha256).hexdigest()
        import auth_server
        response = TestClient(auth_server.app).post(
            "/integrations/slack/interactions", content=body,
            headers={"Content-Type": "application/x-www-form-urlencoded", "X-Slack-Signature": signature,
                     "X-Slack-Request-Timestamp": timestamp})
        return response.status_code

    def test_a_signed_click_is_decided_off_the_request(self) -> None:
        payload = {"type": "block_actions", "team": {"id": "T_B"}, "user": {"id": "U_BOB"},
                   "actions": [{"action_id": slack_approvals.ACTION_APPROVE, "value": str(self.b_request),
                                "action_ts": "42.1"}]}
        with patch("server.slack_routes.decide_in_slack") as decide:
            self.assertEqual(self._post(payload, secret="wrong"), 401)
            decide.assert_not_called()
            self.assertEqual(self._post(payload), 200)
            self.assertEqual(self._post(payload), 200)  # Slack's retry
        decide.assert_called_once()
        integration, passed = decide.call_args.args
        self.assertEqual((integration["team_id"], passed["actions"][0]["value"]), ("T_B", str(self.b_request)))
        self.assertEqual(self._row(self.b_request).status, approval_service.PENDING)


if __name__ == "__main__":
    import unittest
    unittest.main()
