"""
Telegram as a channel (#587, 2.2): the webhook and its secret token, who a Telegram user
is, cards as inline buttons, the operator's answers, and connecting a bot from the
dashboard. Telegram is an httpx.MockTransport here.
"""

import asyncio
import json
import logging
import unittest
from typing import Any, Dict, List
from unittest.mock import AsyncMock, patch

import httpx

from server import telegram_routes
from shared.test.test_cross_workspace import A, A_ROOT, B, B_ROOT, _platform_admin, _TwoWorkspaces
from shared.utils import channels, handoff
from shared.utils.channels import telegram
from shared.utils.models import ChannelIntegration

API = "/dashboard/api/channel-integrations"
TOKEN = "123456:ABC-def_ghi"
SECRET = "s3cret"
CARD = ('Pick one [[CARD]]{"title": "Room", "lines": ["2 beds"], "actions": ['
        '{"kind": "message", "label": "Book", "value": "book room 1"}, '
        '{"kind": "link", "label": "Site", "value": "https://example.com"}]}')


class _Telegram(_TwoWorkspaces):
    """The auth server, with Telegram answering every Bot API call with ok."""

    def setUp(self):
        super().setUp()
        self.asked: List[httpx.Request] = []
        self.answers: Dict[str, Any] = {"getMe": {"ok": True, "result": {"id": 123456, "username": "MateBot"}}}

        def bot_api(request: httpx.Request) -> httpx.Response:
            self.asked.append(request)
            method = request.url.path.rsplit("/", 1)[-1]
            return httpx.Response(200, json=self.answers.get(method, {"ok": True, "result": True}))

        real_async, real_sync = httpx.AsyncClient, httpx.Client
        patch.object(httpx, "AsyncClient",
                     lambda *a, **k: real_async(transport=httpx.MockTransport(bot_api), **k)).start()
        patch.object(httpx, "Client",
                     lambda *a, **k: real_sync(transport=httpx.MockTransport(bot_api), **k)).start()
        self.addCleanup(patch.stopall)
        telegram_routes._seen.clear()

    def _calls(self, method: str) -> List[Dict[str, Any]]:
        return [json.loads(r.content or b"{}") for r in self.asked if r.url.path.endswith(f"/{method}")]

    def _integration(self, workspace: int = A, **values: Any) -> int:
        session = self.Session()
        row = ChannelIntegration(**{
            "platform": "telegram", "project_id": self.ids["project_a" if workspace == A else "project_b"],
            "agent_name": A_ROOT if workspace == A else B_ROOT, "team_id": "123456",
            "team_name": "MateBot", "bot_token": TOKEN, "signing_secret": SECRET, **values})
        session.add(row)
        session.commit()
        row_id = row.id
        session.close()
        return row_id


class TestWebhook(_Telegram):

    def setUp(self):
        super().setUp()
        self._integration()
        self.run = AsyncMock(return_value="Hello")
        patch("shared.utils.agent_invoke.run_agent_message", self.run).start()

    def _update(self, update: Dict[str, Any], secret: str = SECRET, bot: str = "123456"):
        return self.client.post(f"/integrations/telegram/{bot}", json=update,
                                headers={telegram.SECRET_HEADER: secret} if secret else {})

    def _message(self, text: str, chat_type: str = "private", update_id: int = 1, **more: Any):
        chat = {"id": 42 if chat_type == "private" else -100777, "type": chat_type}
        return {"update_id": update_id, "message": {"message_id": 5, "from": {"id": 42, "is_bot": False},
                                                    "chat": chat, "text": text, **more}}

    def test_the_secret_token_is_required(self):
        self.assertEqual(self._update(self._message("hi"), secret="").status_code, 401)
        self.assertEqual(self._update(self._message("hi"), secret="wrong").status_code, 401)
        self.assertEqual(self._update(self._message("hi"), bot="999").status_code, 404)
        self.assertEqual(self._update(self._message("hi"), bot="abc").status_code, 404)
        self.run.assert_not_called()

    def test_a_private_message_reaches_the_agent(self):
        self.assertEqual(self._update(self._message("hi")).status_code, 200)
        kwargs = self.run.call_args.kwargs
        self.assertEqual((kwargs["agent_name"], kwargs["user_id"], kwargs["session_id"], kwargs["text"]),
                         (A_ROOT, "telegram_123456_42", "telegram_123456_42", "hi"))
        sent, = self._calls("sendMessage")
        self.assertEqual((sent["chat_id"], sent["text"]), ("42", "Hello"))

    def test_an_update_is_handled_once(self):
        self._update(self._message("hi"))
        self._update(self._message("hi"))
        self.assertEqual(self.run.call_count, 1)

    def test_in_a_group_only_what_names_or_answers_the_bot(self):
        self._update(self._message("hello all", "supergroup", 1))
        self.run.assert_not_called()
        self._update(self._message("@matebot what time is it", "supergroup", 2))
        self.assertEqual(self.run.call_args.kwargs["text"], "what time is it")
        self.assertEqual(self.run.call_args.kwargs["session_id"], "telegram_123456_-100777")
        self._update(self._message("and now?", "supergroup", 3,
                                   reply_to_message={"from": {"id": 123456, "is_bot": True}}))
        self.assertEqual(self.run.call_args.kwargs["text"], "and now?")

    def test_a_forum_topic_is_its_own_conversation(self):
        self._update(self._message("@MateBot hi", "supergroup", 1, is_topic_message=True, message_thread_id=9))
        self.assertEqual(self.run.call_args.kwargs["session_id"], "telegram_123456_-100777_9")
        self.assertEqual(self._calls("sendMessage")[0]["message_thread_id"], 9)

    def test_a_bot_s_message_is_ignored(self):
        update = self._message("hi")
        update["message"]["from"]["is_bot"] = True
        self._update(update)
        self.run.assert_not_called()

    def test_memories_is_listed_only_in_private(self):
        with patch("server.channel_commands.answer", return_value="You told me: x") as answer:
            self._update(self._message("/memories", update_id=1))
            self._update(self._message("/memories@MateBot", "group", 2))
        answer.assert_called_once()
        texts = [c["text"] for c in self._calls("sendMessage")]
        self.assertEqual(texts, ["You told me: x", telegram.TelegramAdapter.in_a_group])
        self.run.assert_not_called()

    def test_cards_become_inline_buttons_and_a_click_is_the_person_s_message(self):
        self.run.return_value = CARD
        self._update(self._message("rooms?"))
        sent, = self._calls("sendMessage")
        self.assertEqual(sent["text"], "Pick one\n\nRoom\n2 beds")
        self.assertEqual(sent["reply_markup"]["inline_keyboard"], [
            [{"text": "Book", "callback_data": "m:book room 1"}],
            [{"text": "Site", "url": "https://example.com"}]])
        self.run.return_value = "Booked"
        self._update({"update_id": 2, "callback_query": {
            "id": "q1", "from": {"id": 42}, "data": "m:book room 1",
            "message": {"chat": {"id": 42, "type": "private"}}}})
        self.assertEqual(self.run.call_args.kwargs["text"], "book room 1")
        self.assertEqual(self._calls("answerCallbackQuery"), [{"callback_query_id": "q1"}])

    def test_an_expired_button_is_answered(self):
        self._update({"update_id": 3, "callback_query": {
            "id": "q2", "from": {"id": 42}, "data": "k:gone",
            "message": {"chat": {"id": 42, "type": "private"}}}})
        self.run.assert_not_called()
        self.assertEqual(self._calls("answerCallbackQuery"),
                         [{"callback_query_id": "q2", "text": telegram_routes.EXPIRED}])

    def test_another_workspace_s_users_are_its_own(self):
        adapter = channels.adapter_for("telegram")
        with patch.object(telegram, "workspace_of_agent", return_value=B):
            self.assertEqual(adapter.user_id({"agent_name": B_ROOT, "team_id": "1"}, "42"), f"telegram_w{B}_1_42")
        self.assertIs(channels.adapter_of_user("telegram_1_42"), adapter)


class TestOperator(_Telegram):

    def _found(self, session_id: str = "telegram_123456_-100777_9", workspace_id: int = A):
        return {"id": 1, "user_id": "telegram_123456_42", "session_id": session_id,
                "workspace_id": workspace_id, "agent_name": A_ROOT}

    def test_an_operator_s_answer_is_posted_to_the_chat(self):
        self._integration()
        self.assertEqual(handoff.channel_of("telegram_123456_42", "telegram_123456_42"),
                         ("telegram", "telegram_123456_42"))
        event = handoff.operator_event("We'll fix it", "Support team")
        self.assertEqual(channels.post_event(self._found(), event), (True, "posted"))
        sent, = self._calls("sendMessage")
        self.assertEqual(sent, {"chat_id": "-100777", "message_thread_id": 9,
                                "text": "Support team (a person from the team): We'll fix it"})

    def test_not_with_another_workspace_s_bot(self):
        self._integration(workspace=B)
        posted, why = channels.post_event(self._found(), handoff.operator_event("Hi", "x"))
        self.assertFalse(posted)
        self.assertIn("no active Telegram integration", why)
        self.assertEqual(self._calls("sendMessage"), [])

    def test_nothing_for_another_event_or_session(self):
        self._integration()
        self.assertEqual(channels.post_event(self._found("other"), handoff.operator_event("Hi", "x")),
                         (False, None))


class TestConnecting(_Telegram):

    def _create(self, workspace: int = A, **body: Any) -> httpx.Response:
        agent, project = (A_ROOT, "project_a") if workspace == A else (B_ROOT, "project_b")
        return self.client.post(API, headers=_platform_admin(workspace), json={
            "platform": "telegram", "project_id": self.ids[project], "agent_name": agent,
            "bot_token": TOKEN, **body})

    def test_the_bot_is_read_from_its_token_and_the_webhook_set(self):
        with patch.dict("os.environ", {"MATE_PUBLIC_URL": "https://mate.example/"}):
            response = self._create(team_id="999")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual((body["integration"]["team_id"], body["integration"]["team_name"]),
                         ("123456", "MateBot"))
        self.assertEqual(body["webhook"], "set")
        self.assertNotIn(TOKEN, response.text)
        hook, = self._calls("setWebhook")
        self.assertEqual(hook["url"], "https://mate.example/integrations/telegram/123456")
        session = self.Session()
        secret = session.get(ChannelIntegration, body["integration"]["id"]).signing_secret
        session.close()
        self.assertEqual(hook["secret_token"], secret)
        self.assertGreaterEqual(len(secret), 32)

    def test_without_a_public_address_the_webhook_is_not_set(self):
        with patch.dict("os.environ", {"MATE_PUBLIC_URL": ""}):
            response = self._create()
        self.assertIn("not set", response.json()["webhook"])
        self.assertEqual(self._calls("setWebhook"), [])

    def test_a_bad_token_or_secret_is_refused(self):
        self.assertEqual(self._create(bot_token="nope").status_code, 400)
        self.answers["getMe"] = {"ok": False, "description": "Unauthorized"}
        self.assertEqual(self._create().status_code, 400)
        self.answers["getMe"] = {"ok": True, "result": {"id": 123456, "username": "MateBot"}}
        self.assertEqual(self._create(signing_secret="has spaces").status_code, 400)

    def test_a_bot_is_connected_once(self):
        self._integration(workspace=B)
        response = self._create()
        self.assertEqual(response.status_code, 409)
        self.assertIn("Telegram bot", response.json()["detail"])

    def test_deleting_removes_the_webhook(self):
        row_id = self._integration()
        response = self.client.delete(f"{API}/{row_id}", headers=_platform_admin(A))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self._calls("deleteWebhook")), 1)


class TestSetup(_Telegram):

    def test_setup_shows_where_telegram_sends_and_reconnects(self):
        row_id = self._integration()
        self.answers["getWebhookInfo"] = {"ok": True, "result": {
            "url": "https://old.example/x", "pending_update_count": 2, "last_error_message": "Not Found"}}
        with patch.dict("os.environ", {"MATE_PUBLIC_URL": "https://mate.example"}):
            setup = self.client.get(f"{API}/{row_id}/setup", headers=_platform_admin(A)).json()
            self.assertEqual(setup["expected_url"], "https://mate.example/integrations/telegram/123456")
            self.assertEqual(setup["webhook"], {"url": "https://old.example/x", "pending": 2,
                                                "last_error": "Not Found"})
            self.assertNotIn(TOKEN, json.dumps(setup))
            self.assertNotIn(SECRET, json.dumps(setup))
            again = self.client.post(f"{API}/{row_id}/webhook", headers=_platform_admin(A))
        self.assertEqual(again.json(), {"webhook": "set"})
        hook, = self._calls("setWebhook")
        self.assertEqual((hook["url"], hook["secret_token"]),
                         ("https://mate.example/integrations/telegram/123456", SECRET))

    def test_another_workspace_s_integration_is_not_found(self):
        row_id = self._integration(workspace=B)
        self.assertEqual(self.client.get(f"{API}/{row_id}/setup", headers=_platform_admin(A)).status_code, 404)
        self.assertEqual(self.client.post(f"{API}/{row_id}/webhook", headers=_platform_admin(A)).status_code, 404)
        self.assertEqual(self._calls("setWebhook"), [])


class TestPieces(unittest.TestCase):

    def test_a_long_button_text_waits_under_a_key(self):
        data = telegram.callback_data("x" * 100)
        self.assertTrue(data.startswith("k:"))
        self.assertLessEqual(len(data.encode()), telegram.MAX_CALLBACK)
        self.assertEqual(telegram.value_of(data), "x" * 100)
        self.assertIsNone(telegram.value_of("other"))

    def test_long_text_is_split(self):
        text = ("line\n" * 1200).strip()
        pieces = telegram.chunks(text)
        self.assertGreater(len(pieces), 1)
        self.assertTrue(all(len(p) <= telegram.MAX_TEXT for p in pieces))

    def test_the_token_is_hidden_in_httpx_s_log(self):
        with self.assertLogs("httpx", level="INFO") as logs:
            logging.getLogger("httpx").info('HTTP Request: %s %s "%s"', "POST",
                                            f"https://api.telegram.org/bot{TOKEN}/sendMessage", "200")
        self.assertNotIn(TOKEN, "\n".join(logs.output))
        self.assertIn("/bot<token>/sendMessage", "\n".join(logs.output))

    def test_the_bot_id_of_a_token(self):
        self.assertEqual(telegram.bot_id_of(TOKEN), "123456")
        self.assertIsNone(telegram.bot_id_of("abc:def"))
        self.assertIsNone(telegram.bot_id_of("123"))


if __name__ == "__main__":
    unittest.main()
