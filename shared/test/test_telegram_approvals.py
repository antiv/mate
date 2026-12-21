"""
Approve and Reject in Telegram (#587, 2.2): a Telegram account linked to a MATE user by
a one-time code (shared/utils/channel_links.py), the request posted with inline buttons
(shared/utils/telegram_approvals.py), and a click that decides only for a linked user who
may decide, only a request of the bot's workspace, once.
"""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

import auth_server
from server import telegram_routes
from shared.test.test_cross_workspace import A, A_ROOT, ALICE, B, B_ROOT, BOB, _signed_in, _TwoWorkspaces
from shared.utils import approval_config, approval_notify, channel_links, telegram_approvals
from shared.utils.channels import telegram
from shared.utils.models import ApprovalRequest, AuditLog, ChannelIntegration, ChannelLink

TOKEN = "777:bot-of-b"
SECRET = "tg-secret"


class _Telegram(_TwoWorkspaces):

    def setUp(self) -> None:
        super().setUp()
        self.asked: List[httpx.Request] = []

        def bot_api(request: httpx.Request) -> httpx.Response:
            self.asked.append(request)
            return httpx.Response(200, json={"ok": True, "result": True})

        real_async, real_sync = httpx.AsyncClient, httpx.Client
        patch.object(httpx, "AsyncClient",
                     lambda *a, **k: real_async(transport=httpx.MockTransport(bot_api), **k)).start()
        patch.object(httpx, "Client",
                     lambda *a, **k: real_sync(transport=httpx.MockTransport(bot_api), **k)).start()
        self.resumed = patch("shared.utils.approval_resume.resume_in_background").start()
        self.addCleanup(patch.stopall)
        telegram_routes._seen.clear()
        telegram_routes._tries.clear()
        session = self.Session()
        row = ChannelIntegration(platform="telegram", project_id=self.ids["project_b"], agent_name=B_ROOT,
                                 team_id="777", team_name="BBot", bot_token=TOKEN, signing_secret=SECRET)
        session.add(row)
        session.commit()
        session.close()
        self.integration = {"project_id": self.ids["project_b"], "bot_token": TOKEN, "team_id": "777",
                            "agent_name": B_ROOT}
        self.b_request = self._request(B_ROOT, B, "sb")
        self.a_request = self._request(A_ROOT, 1, "sa")

    def _calls(self, method: str) -> List[Dict[str, Any]]:
        return [json.loads(r.content or b"{}") for r in self.asked if r.url.path.endswith(f"/{method}")]

    def _request(self, agent: str, workspace_id: int, session_id: str, user_id: str = "trigger_runner") -> int:
        session = self.Session()
        row = ApprovalRequest(agent_name=agent, app_name=agent, user_id=user_id, session_id=session_id,
                              confirmation_call_id=f"adk-{session_id}", tool_name="issue_refund",
                              tool_args=json.dumps({"amount": 5}), source="trigger", workspace_id=workspace_id)
        session.add(row)
        session.commit()
        row_id = row.id
        session.close()
        return row_id

    def _status(self, row_id: int) -> tuple:
        session = self.Session()
        row = session.get(ApprovalRequest, row_id)
        session.close()
        return row.status, row.decided_by, row.decided_via

    def _link(self, user_id: str, telegram_user: str) -> None:
        code, _ = channel_links.new_code(user_id, "telegram")
        self.assertEqual(channel_links.redeem("telegram", telegram_user, code, B), user_id)

    def _click(self, row_id: int, kind: str = "approve", telegram_user: str = "5001") -> None:
        query = {"id": "q", "from": {"id": int(telegram_user)}, "data": f"a:{kind}:{row_id}",
                 "message": {"message_id": 9, "chat": {"id": -100, "type": "group"}}}
        asyncio.run(telegram_approvals.decide(self.integration, query))

    def _update(self, update: Dict[str, Any]) -> httpx.Response:
        return self.client.post("/integrations/telegram/777", json=update,
                                headers={telegram.SECRET_HEADER: SECRET})


class TestLinking(_Telegram):

    def test_a_code_links_once_and_is_stored_hashed(self) -> None:
        code, expires = channel_links.new_code(BOB, "telegram")
        self.assertEqual(len(code), channel_links.CODE_LENGTH)
        session = self.Session()
        self.assertNotIn(code, json.dumps([r.code_hash for r in session.query(ChannelLink).all()]))
        session.close()
        self.assertEqual(channel_links.redeem("telegram", "5001", code.lower(), B), BOB)
        self.assertIsNone(channel_links.redeem("telegram", "5002", code, B))
        self.assertEqual(channel_links.user_of("telegram", "5001", B), BOB)
        # bob's other account (9999) is _TwoWorkspaces' own row
        self.assertIn("5001", [link["external_id"] for link in channel_links.links_of(BOB)])

    def test_an_expired_or_replaced_code_does_not_link(self) -> None:
        old, _ = channel_links.new_code(BOB, "telegram")
        new, _ = channel_links.new_code(BOB, "telegram")
        self.assertIsNone(channel_links.redeem("telegram", "5001", old, B))
        session = self.Session()
        session.query(ChannelLink).update({"code_expires_at": datetime.now(timezone.utc).replace(tzinfo=None)
                                           - timedelta(minutes=1)})
        session.commit()
        session.close()
        self.assertIsNone(channel_links.redeem("telegram", "5001", new, B))
        self.assertIsNone(channel_links.user_of("telegram", "5001", B))

    def test_an_account_is_linked_to_the_last_user_it_sent_a_code_of(self) -> None:
        self._link(ALICE, "5001")
        self._link(BOB, "5001")
        self.assertEqual(channel_links.user_of("telegram", "5001", B), BOB)
        self.assertEqual(channel_links.links_of(ALICE), [])

    def test_link_and_unlink_in_a_private_chat(self) -> None:
        code, _ = channel_links.new_code(BOB, "telegram")

        def message(text: str, update_id: int, chat_type: str = "private") -> Dict[str, Any]:
            return {"update_id": update_id, "message": {"from": {"id": 5001}, "text": text,
                                                         "chat": {"id": 5001 if chat_type == "private" else -1,
                                                                  "type": chat_type}}}
        self._update(message(f"/link@BBot {code}", 1, "group"))
        self.assertIsNone(channel_links.user_of("telegram", "5001", B))
        self._update(message(f"/link {code}", 2))
        self.assertEqual(channel_links.user_of("telegram", "5001", B), BOB)
        self._update(message("/unlink", 3))
        self.assertIsNone(channel_links.user_of("telegram", "5001", B))
        texts = [c["text"] for c in self._calls("sendMessage")]
        self.assertEqual(texts, [telegram_routes.LINK_IN_PRIVATE, telegram_routes.LINKED.format(user=BOB),
                                 telegram_routes.UNLINKED])

    def test_wrong_codes_are_limited(self) -> None:
        code, _ = channel_links.new_code(BOB, "telegram")
        for i in range(telegram_routes._MAX_TRIES):
            self._update({"update_id": i, "message": {"from": {"id": 5001}, "text": "/link WRONGCODE",
                                                      "chat": {"id": 5001, "type": "private"}}})
        self._update({"update_id": 99, "message": {"from": {"id": 5001}, "text": f"/link {code}",
                                                   "chat": {"id": 5001, "type": "private"}}})
        self.assertIsNone(channel_links.user_of("telegram", "5001", B))
        self.assertEqual(self._calls("sendMessage")[-1]["text"], telegram_routes.TOO_MANY)

    def test_the_account_menu_routes_keep_to_the_caller(self) -> None:
        bob = TestClient(auth_server.app, cookies=_signed_in(BOB))
        alice = TestClient(auth_server.app, cookies=_signed_in(ALICE))
        response = bob.post("/dashboard/api/channel-links/code")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(channel_links.redeem("telegram", "5001", response.json()["code"], B), BOB)
        link_id, = [link["id"] for link in bob.get("/dashboard/api/channel-links").json()["links"]
                    if link["external_id"] == "5001"]
        self.assertEqual(alice.get("/dashboard/api/channel-links").json()["links"], [])
        self.assertEqual(alice.delete(f"/dashboard/api/channel-links/{link_id}").status_code, 404)
        self.assertEqual(bob.delete(f"/dashboard/api/channel-links/{link_id}").status_code, 200)
        self.assertIsNone(channel_links.user_of("telegram", "5001", B))


class TestDecide(_Telegram):

    def test_a_linked_owner_decides_once(self) -> None:
        self._link(BOB, "5001")
        self._click(self.b_request)
        self.assertEqual(self._status(self.b_request), ("approved", BOB, "telegram"))
        self.resumed.assert_called_once()
        edited, = self._calls("editMessageText")
        self.assertTrue(edited["text"].endswith("Approved in Telegram"))
        self.assertNotIn("reply_markup", edited)
        self.assertNotIn(BOB, edited["text"])
        session = self.Session()
        entry = session.query(AuditLog).filter_by(action="approval.approved", resource_id=str(self.b_request)).one()
        session.close()
        self.assertEqual((entry.actor, json.loads(entry.details)["telegram_user"]), (BOB, "5001"))
        self._click(self.b_request, "reject")
        self.assertEqual(self._status(self.b_request)[0], "approved")
        self.resumed.assert_called_once()

    def test_without_a_link_nothing_happens(self) -> None:
        self._click(self.b_request)
        self.assertEqual(self._status(self.b_request)[0], "pending")
        answer = self._calls("answerCallbackQuery")[-1]
        self.assertTrue(answer["show_alert"])
        self.assertEqual(answer["text"], telegram_approvals.NOT_LINKED[:200])

    def test_a_linked_user_who_may_not_decide_is_told(self) -> None:
        self._link(ALICE, "5001")
        self._click(self.b_request)
        self.assertEqual(self._status(self.b_request)[0], "pending")
        self.assertIn("Nothing was decided", self._calls("answerCallbackQuery")[-1]["text"])

    def test_another_workspace_s_request_is_not_this_bot_s(self) -> None:
        self._link(BOB, "5001")
        self._click(self.a_request)
        self.assertEqual(self._status(self.a_request)[0], "pending")
        self.assertNotIn(A_ROOT, json.dumps(self._calls("answerCallbackQuery")))

    def test_the_webhook_sends_a_click_to_decide(self) -> None:
        self._link(BOB, "5001")
        self._update({"update_id": 1, "callback_query": {
            "id": "q", "from": {"id": 5001}, "data": f"a:approve:{self.b_request}",
            "message": {"message_id": 9, "chat": {"id": -100, "type": "group"}}}})
        self.assertEqual(self._status(self.b_request)[0], "approved")


class TestPosting(_Telegram):

    def test_the_request_is_posted_with_its_buttons(self) -> None:
        session = self.Session()
        request = approval_service_notice(session, self.b_request)
        session.close()
        self.assertEqual(approval_notify.send(request, {"type": "telegram", "channel": "-100"}), (True, "posted"))
        sent, = self._calls("sendMessage")
        self.assertEqual(sent["chat_id"], "-100")
        self.assertIn("issue_refund", sent["text"])
        self.assertIn("arguments: amount", sent["text"])
        self.assertEqual(sent["reply_markup"]["inline_keyboard"][0], [
            {"text": "Approve", "callback_data": f"a:approve:{self.b_request}"},
            {"text": "Reject", "callback_data": f"a:reject:{self.b_request}"}])
        self.assertTrue(TOKEN in str(self.asked[0].url))

    def test_another_workspace_has_no_bot(self) -> None:
        session = self.Session()
        request = approval_service_notice(session, self.a_request)
        session.close()
        posted, why = approval_notify.send(request, {"type": "telegram", "channel": "-100"})
        self.assertFalse(posted)
        self.assertIn("no active Telegram integration", why)

    def test_the_config_needs_a_chat(self) -> None:
        def errors(notify: Dict[str, Any]) -> List[str]:
            return approval_config.validate({"require_confirmation": {"tools": ["t"], "notify": notify}})
        self.assertTrue(any("telegram" in e for e in errors({"type": "telegram"})))
        self.assertEqual(errors({"type": "telegram", "channel": "-100"}), [])

def approval_service_notice(session: Any, row_id: int) -> Dict[str, Any]:
    from shared.utils import approval_service
    return approval_service.notice(session.get(ApprovalRequest, row_id))



class TestAnotherWorkspacesBot(_Telegram):
    """A bot's updates are only as true as its secret token, which its workspace's admins
    hold: a /link, /unlink or click sent through workspace A's bot, whoever it names,
    reaches only A's links (#587, 2.5)."""

    def setUp(self) -> None:
        super().setUp()
        session = self.Session()
        session.add(ChannelIntegration(platform="telegram", project_id=self.ids["project_a"], agent_name=A_ROOT,
                                       team_id="888", team_name="ABot", bot_token="888:bot-of-a",
                                       signing_secret="a-secret"))
        session.commit()
        session.close()
        self._link(BOB, "5001")

    def _forged(self, text: str, update_id: int) -> None:
        response = self.client.post("/integrations/telegram/888", headers={telegram.SECRET_HEADER: "a-secret"},
                                    json={"update_id": update_id, "message": {
                                        "from": {"id": 5001}, "text": text, "chat": {"id": 5001, "type": "private"}}})
        self.assertEqual(response.status_code, 200, response.text)

    def test_an_unlink_through_another_workspace_s_bot_leaves_the_link(self) -> None:
        self._forged("/unlink", 1)
        self.assertEqual(channel_links.user_of("telegram", "5001", B), BOB)
        self.assertEqual(self._calls("sendMessage")[-1]["text"], telegram_routes.NOTHING_LINKED)

    def test_a_link_through_another_workspace_s_bot_holds_there_only(self) -> None:
        code, _ = channel_links.new_code(ALICE, "telegram")
        self._forged(f"/link {code}", 2)
        self.assertEqual(channel_links.user_of("telegram", "5001", A), ALICE)
        self.assertEqual(channel_links.user_of("telegram", "5001", B), BOB)
        # and it decides nothing in B
        session = self.Session()
        session.query(ChannelLink).filter_by(workspace_id=B).delete()
        session.commit()
        session.close()
        self._click(self.b_request)
        self.assertEqual(self._status(self.b_request)[0], "pending")
        self.assertEqual(self._calls("answerCallbackQuery")[-1]["text"], telegram_approvals.NOT_LINKED)


if __name__ == "__main__":
    import unittest
    unittest.main()
