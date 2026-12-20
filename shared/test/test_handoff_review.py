#!/usr/bin/env python3
"""
The security review of the operator handoff (#587, step 5):

- an operator's answer passes the agent's output guardrails (handoff.check_answer);
- the audit log names the operator who took, answered or handed back;
- the agent server's route that writes an operator's answer is not reachable through
  the auth server's proxy, for admins either (server/proxy_routes.py).

Who may operate which conversation, across workspaces, is test_handoff_inbox.py's and
test_cross_workspace.py's; the widget visitor's and the Slack user's reach are
test_handoff_widget.py's and test_handoff_slack.py's.
"""

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi.testclient import TestClient

from shared.test.test_cross_workspace import _platform_admin
from shared.test.test_handoff_inbox import API, _Inbox
from shared.utils.models import AgentConfig, AuditLog, GuardrailLog
from shared.test.test_cross_workspace import A, A_ROOT, ALICE

PII_REDACT = {"guardrails": [{"type": "pii_detection", "enabled": True, "action": "redact",
                              "config": {"detect_email": True}}]}
PII_BLOCK = {"guardrails": [{"type": "pii_detection", "enabled": True, "action": "block",
                             "config": {"detect_email": True}}]}


class _Answering(_Inbox):

    def setUp(self) -> None:
        super().setUp()
        self.alice.post(f"{API}/{self.ids['of_a']}/take")

    def _guardrails(self, config: Any) -> None:
        session = self.Session()
        session.query(AgentConfig).filter_by(name=A_ROOT).update({"guardrail_config": json.dumps(config)})
        session.commit()
        session.close()

    def _answer(self, text: str) -> Any:
        posted = MagicMock(status_code=200)
        posted.raise_for_status = MagicMock()
        with patch.object(httpx.AsyncClient, "post", AsyncMock(return_value=posted)) as post:
            response = self.alice.post(f"{API}/{self.ids['of_a']}/answer", json={"text": text})
        return response, post

    def _audit(self, action: str) -> AuditLog:
        session = self.Session()
        try:
            return session.query(AuditLog).filter_by(action=action).one()
        finally:
            session.close()


class TestOutputGuardrails(_Answering):

    def test_an_answer_without_guardrails_goes_as_written(self) -> None:
        response, post = self._answer("Write to me at ana@corp.com")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(post.call_args.kwargs["json"]["event"]["content"]["parts"][0]["text"],
                         "Write to me at ana@corp.com")

    def test_a_redacting_guardrail_redacts_the_answer(self) -> None:
        self._guardrails(PII_REDACT)
        response, post = self._answer("Write to me at ana@corp.com")
        self.assertEqual(response.status_code, 200, response.text)
        sent = post.call_args.kwargs["json"]["event"]["content"]["parts"][0]["text"]
        self.assertNotIn("ana@corp.com", sent)
        self.assertEqual(response.json()["event"]["content"]["parts"][0]["text"], sent)
        # On the guardrail log, as the agent's own answers are, and named on the audit
        session = self.Session()
        try:
            (logged,) = session.query(GuardrailLog).filter_by(session_id=f"s-{A_ROOT}-someone").all()
        finally:
            session.close()
        self.assertEqual((logged.phase, logged.action_taken, logged.agent_name), ("output", "redact", A_ROOT))
        self.assertEqual(json.loads(self._audit("handoff.answer").details)["guardrails"], ["pii_detection"])

    def test_a_blocking_guardrail_keeps_the_answer_from_the_person(self) -> None:
        self._guardrails(PII_BLOCK)
        response, post = self._answer("Write to me at ana@corp.com")
        self.assertEqual(response.status_code, 422, response.text)
        self.assertTrue(response.json()["detail"].startswith("The answer was not sent"))
        post.assert_not_called()
        entry = self._audit("handoff.answer_blocked")
        self.assertEqual(entry.actor, ALICE)
        self.assertNotIn("ana@corp.com", entry.details or "")
        # A clean answer still goes
        response, post = self._answer("I'll check your order")
        self.assertEqual(response.status_code, 200, response.text)

    def test_a_check_of_a_model_s_answer_is_not_run(self) -> None:
        self._guardrails({"guardrails": [{"type": "hallucination_check", "enabled": True, "action": "block",
                                          "config": {"model": "openai/gpt-test", "threshold": 0.99}}]})
        with patch("shared.utils.provider_keys.completion") as completion:
            response, _ = self._answer("Your order left today")
        self.assertEqual(response.status_code, 200, response.text)
        completion.assert_not_called()


class TestAuditNamesTheOperator(_Answering):

    def test_take_answer_and_hand_back_are_by_the_operator(self) -> None:
        self._answer("Hello")
        with patch("shared.utils.handoff.write_event", return_value=True):
            self.alice.post(f"{API}/{self.ids['of_a']}/hand-back")
        for action in ("handoff.take", "handoff.answer", "handoff.close"):
            entry = self._audit(action)
            self.assertEqual(entry.actor, ALICE, action)
            self.assertEqual(json.loads(entry.details)["operator"], ALICE, action)


class TestProxy(_Inbox):
    """POST /api/operator-event on the agent server writes into any session: only the
    auth server's answer route, after its checks, may call it."""

    def test_not_through_the_proxy_for_admins_either(self) -> None:
        admin = TestClient(__import__("auth_server").app, headers=_platform_admin(A))
        event = {"event": {"author": "operator", "content": {"parts": [{"text": "hi"}]}}}
        with patch.object(httpx.AsyncClient, "send", AsyncMock()) as send:
            for path in (f"/api/operator-event/{A_ROOT}/someone/s-1",
                         f"/api//operator-event/{A_ROOT}/someone/s-1",
                         f"/apps/../api/operator-event/{A_ROOT}/someone/s-1",
                         f"/x/%2e%2e/api/operator-event/{A_ROOT}/someone/s-1",
                         f"/api/operator%2Devent/{A_ROOT}/someone/s-1"):
                self.assertEqual(admin.post(path, json=event).status_code, 404, path)
            send.assert_not_called()

    def test_is_internal(self) -> None:
        from server.proxy_routes import _is_internal
        self.assertTrue(_is_internal("api/operator-event/a/u/s"))
        self.assertTrue(_is_internal("api/operator-event"))
        self.assertFalse(_is_internal("api/operator-events-of-mine"))
        self.assertFalse(_is_internal("apps/a/users/u/sessions"))
