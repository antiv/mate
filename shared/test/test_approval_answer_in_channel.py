"""
The agent's answer after an approval reaches the person's channel (#649, 4): posted to
the conversation the request came from, after a decision and after an expiry, on Slack,
Telegram and WhatsApp; what the platform refused is on the request. The platforms' APIs
are an httpx.MockTransport here.
"""

import hashlib
import hmac
import json
import unittest
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import httpx

from shared.test.test_cross_workspace import A, A_ROOT, B, B_ROOT, _platform_admin, _TwoWorkspaces
from shared.utils import approval_resume, approval_service, channels
from shared.utils.channels import whatsapp
from shared.utils.models import ApprovalRequest, ChannelIntegration

NUMBER = "106540352242922"
SECRET = "meta-app-secret"
# platform -> (team id, user id, session id)
CONVERSATIONS = {
    "slack": ("T1", "slack_T1_U1", "slack_T1_C1_1700000000.000100"),
    "telegram": ("777", "telegram_777_42", "telegram_777_-100_9"),
    "whatsapp": (NUMBER, f"whatsapp_{NUMBER}_38160111", f"whatsapp_{NUMBER}_38160111"),
}
OK = {"ok": True, "messages": [{"id": "wamid.1"}]}
CARD = 'Done [[CARD]]{"title": "Refund", "actions": [{"kind": "message", "label": "Next", "value": "next"}]}'


class _Channels(_TwoWorkspaces):

    def setUp(self) -> None:
        super().setUp()
        self.asked: List[httpx.Request] = []
        self.answer: Dict[str, Any] = dict(OK)

        def platform(request: httpx.Request) -> httpx.Response:
            self.asked.append(request)
            return httpx.Response(200, json=self.answer)

        real = httpx.AsyncClient
        patch.object(httpx, "AsyncClient",
                     lambda *a, **k: real(transport=httpx.MockTransport(platform), **k)).start()
        self.reply = patch("shared.utils.trigger_runner.collect_reply", return_value="Refund issued").start()
        self.addCleanup(patch.stopall)

    def _add(self, row: Any) -> int:
        session = self.Session()
        session.add(row)
        session.commit()
        row_id = row.id
        session.close()
        return row_id

    def _integration(self, platform: str, workspace: int = A, **values: Any) -> int:
        return self._add(ChannelIntegration(**{
            "platform": platform, "project_id": self.ids["project_a" if workspace == A else "project_b"],
            "agent_name": A_ROOT if workspace == A else B_ROOT, "team_id": CONVERSATIONS[platform][0],
            "team_name": "Acme", "bot_token": "777:token", "signing_secret": SECRET, **values}))

    def _request(self, platform: str, **values: Any) -> int:
        _, user_id, session_id = CONVERSATIONS[platform]
        return self._add(ApprovalRequest(**{
            "status": "pending", "agent_name": A_ROOT, "app_name": A_ROOT, "workspace_id": A,
            "project_id": self.ids["project_a"], "user_id": user_id, "session_id": session_id,
            "confirmation_call_id": f"call-{platform}", "tool_name": "refund", "source": platform, **values}))

    def _decide(self, request_id: int, decision: str = "approve") -> Dict[str, Any]:
        status, outcome = approval_service.claim_decision(request_id, decision=decision, decided_by="ana", note=None)
        self.assertEqual(status, 200, outcome)
        return approval_resume.resume(outcome, confirmed=outcome["confirmed"])

    def _row(self, request_id: int) -> ApprovalRequest:
        session = self.Session()
        try:
            return session.get(ApprovalRequest, request_id)
        finally:
            session.close()

    def _sent(self) -> List[Dict[str, Any]]:
        return [json.loads(r.content) for r in self.asked]


class TestPosted(_Channels):

    def test_slack_gets_it_in_the_thread(self) -> None:
        self._integration("slack")
        request_id = self._request("slack")
        self._decide(request_id)
        body, = self._sent()
        self.assertEqual((body["channel"], body["thread_ts"], body["text"]),
                         ("C1", "1700000000.000100", "Refund issued"))
        self.assertEqual(self.asked[0].headers["Authorization"], "Bearer 777:token")
        row = self._row(request_id)
        self.assertEqual((row.resume_status, row.resume_result, row.delivery_error), ("ok", "Refund issued", None))

    def test_a_slack_direct_message_and_an_integration_without_a_team(self) -> None:
        self._integration("slack", team_id=None)
        self._decide(self._request("slack", user_id="slack_t_U1", session_id="slack_t_D1"))
        body, = self._sent()
        self.assertEqual(body["channel"], "D1")
        self.assertNotIn("thread_ts", body)

    def test_telegram_gets_it_in_the_topic_with_its_cards(self) -> None:
        self._integration("telegram")
        self.reply.return_value = CARD
        self._decide(self._request("telegram"))
        body, = self._sent()
        self.assertEqual((body["chat_id"], body["message_thread_id"], body["text"]), ("-100", 9, "Done\n\nRefund"))
        self.assertEqual(body["reply_markup"]["inline_keyboard"][0][0]["callback_data"], "m:next")

    def test_whatsapp_gets_it_with_the_request_s_ref(self) -> None:
        self._integration("whatsapp")
        request_id = self._request("whatsapp")
        self._decide(request_id)
        body, = self._sent()
        self.assertEqual((body["to"], body["text"]["body"]), ("38160111", "Refund issued"))
        self.assertEqual(body["biz_opaque_callback_data"], channels.approval_ref(request_id))

    def test_a_rejection_and_an_expiry_are_answered_too(self) -> None:
        self._integration("telegram")
        self.reply.return_value = "I may not do that"
        self._decide(self._request("telegram"), "reject")
        self.assertEqual(self._sent()[-1]["text"], "I may not do that")

        expired = self._request("telegram", confirmation_call_id="late",
                                expires_at=datetime.now(timezone.utc) - timedelta(minutes=1))
        self.reply.return_value = "Nobody approved it in time"
        with patch.object(approval_resume, "resume_in_background", approval_resume.resume):
            self.assertEqual(approval_resume.expire_and_resume(), [expired])
        self.assertEqual(self._sent()[-1]["text"], "Nobody approved it in time")
        self.assertEqual(self._row(expired).status, "expired")

    def test_each_request_of_a_conversation_is_answered(self) -> None:
        self._integration("telegram")
        first, second = self._request("telegram"), self._request("telegram", confirmation_call_id="c2")
        self.reply.side_effect = ["one done", "both done"]
        self._decide(first)
        self._decide(second)
        self.assertEqual([b["text"] for b in self._sent()], ["one done", "both done"])


class TestNotPosted(_Channels):

    def test_nothing_without_an_answer_or_after_a_failed_run(self) -> None:
        self._integration("telegram")
        self.reply.return_value = ""
        self._decide(self._request("telegram"))
        self.reply.side_effect = RuntimeError("HTTP 500")
        failed = self._request("telegram", confirmation_call_id="c2")
        self._decide(failed)
        self.assertEqual(self.asked, [])
        self.assertEqual((self._row(failed).resume_status, self._row(failed).delivery_error), ("error", None))

    def test_a_run_of_no_channel_s_user(self) -> None:
        """A session id is the caller's to choose, on the API as well: alone it names no chat."""
        self._integration("telegram")
        for source in ("telegram", "api", "a2a", "eval"):
            request_id = self._request("telegram", user_id="mallory", source=source, confirmation_call_id=source)
            self._decide(request_id)
            self.assertIsNone(self._row(request_id).delivery_error)
        self.assertEqual(self.asked, [])

    def _refused(self, platform: str, answer: Dict[str, Any]) -> Optional[str]:
        self._integration(platform)
        self.answer = answer
        request_id = self._request(platform)
        self._decide(request_id)
        row = self._row(request_id)
        self.assertEqual((row.resume_status, row.resume_result), ("ok", "Refund issued"))
        return row.delivery_error

    def test_what_the_platform_refused_is_on_the_request(self) -> None:
        self.assertEqual(self._refused("slack", {"ok": False, "error": "not_in_channel"}), "Slack: not_in_channel")
        self.assertEqual(self._refused("telegram", {"ok": False, "description": "bot was blocked"}),
                         "Telegram: bot was blocked")
        self.assertEqual(self._refused("whatsapp", {"error": {"code": whatsapp.WINDOW_ERROR}}),
                         whatsapp.OUTSIDE_WINDOW)
        listed = self.client.get("/dashboard/api/approvals?source=whatsapp", headers=_platform_admin(A)).json()
        self.assertEqual(listed["requests"][0]["delivery_error"], whatsapp.OUTSIDE_WINDOW)

    def test_a_platform_that_can_t_be_reached(self) -> None:
        self._integration("slack")
        request_id = self._request("slack")
        with patch("server.slack_routes._post_reply", side_effect=httpx.ConnectError("down")):
            self.assertEqual(self._decide(request_id)["status"], "ok")
        self.assertEqual(self._row(request_id).delivery_error, "ConnectError")

    def test_no_integration_or_another_workspace_s(self) -> None:
        request_id = self._request("telegram")
        self._decide(request_id)
        self.assertIn("no active telegram integration", self._row(request_id).delivery_error)
        self._integration("telegram", workspace=B)
        other = self._request("telegram", confirmation_call_id="c2")
        self._decide(other)
        self.assertIn("no active telegram integration", self._row(other).delivery_error)
        self.assertEqual(self.asked, [])


class TestWhatsAppStatus(_Channels):
    """Meta may take a message and refuse it only in its status."""

    def setUp(self) -> None:
        super().setUp()
        self._integration("whatsapp")
        self.request_id = self._request("whatsapp")
        self._decide(self.request_id)

    def _status(self, status: str = "failed", ref: Any = None, code: int = whatsapp.WINDOW_ERROR,
                secret: str = SECRET) -> int:
        raw = json.dumps({"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "messages", "value": {
            "metadata": {"phone_number_id": NUMBER},
            "statuses": [{"id": "wamid.1", "status": status, "recipient_id": "38160111",
                          "biz_opaque_callback_data": ref or channels.approval_ref(self.request_id),
                          "errors": [{"code": code, "message": "Undeliverable"}]}]}}]}]}).encode()
        signature = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        return self.client.post("/integrations/whatsapp", content=raw,
                                headers={whatsapp.SIGNATURE_HEADER: signature}).status_code

    def test_a_failed_status_is_noted(self) -> None:
        self.assertEqual(self._status(), 200)
        self.assertEqual(self._row(self.request_id).delivery_error, whatsapp.OUTSIDE_WINDOW)
        self.assertEqual(self._status(code=131026), 200)
        self.assertEqual(self._row(self.request_id).delivery_error, "WhatsApp: Undeliverable")

    def test_any_other_status_is_not(self) -> None:
        self.assertEqual(self._status("delivered"), 200)
        self.assertEqual(self._status(ref="someone else's"), 200)
        self.assertEqual(self._status(secret="wrong"), 401)
        self.assertIsNone(self._row(self.request_id).delivery_error)

    def test_a_number_notes_only_its_own_conversations(self) -> None:
        other = self._request("whatsapp", session_id="whatsapp_999_38160111", confirmation_call_id="c2")
        telegram = self._request("telegram")
        for request_id in (other, telegram):
            self.assertEqual(self._status(ref=channels.approval_ref(request_id)), 200)
            self.assertIsNone(self._row(request_id).delivery_error)


if __name__ == "__main__":
    unittest.main()
